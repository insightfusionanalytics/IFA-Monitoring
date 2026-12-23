"""Phase 3: AI checks. Reads new messages on every platform and finds work that should have been done:
promises, requests, meetings and files or links that were asked for or promised, and whether each was done.
Safety rules: every item must quote a message that really exists (else dropped); unsure items go to review;
an item closes only when a later message shows it done. Groq free plan: ~100 calls a day, 8,000 tokens a minute."""
import hashlib, json, os, re, sys, time, urllib.request, urllib.error
from datetime import datetime, timedelta, timezone
import sqlite3
from common import db, run, now_iso, MONITOR_START
import rules

KEY = os.environ.get("GROQ_API_KEY", "")
MODEL = os.environ.get("AI_MODEL", "openai/gpt-oss-20b")
URL = "https://api.groq.com/openai/v1/chat/completions"
IST = rules.IST
CONTEXT_DAYS = 2            # earlier messages shown for context with each chat
MAX_MSGS_PER_CHAT = 50
BATCH_CHARS = 9000          # about 2,500 tokens of messages per call
MAX_CALLS = int(os.environ.get("AI_MAX_CALLS", "12"))   # per run; the free plan allows about 100 a day
OPEN_CONF = 0.75            # below this a not-done item goes to review
NO_REPLY_CONF = 0.85
# a message that IS the delivery ("here is", "I've sent", "is ready", an invite) is not an open item
DELIVERED = re.compile(r"\b(here is|here are|here'?s|attached|i'?ve (just )?(sent|shared|added|created|uploaded)|have (sent|shared)|"
                       r"is ready|are ready|is inviting you|is live|sent you|shared (it|the)|please find)\b", re.I)
EXTERNAL = {"client", "clients", "hiring", "unsorted", "direct", "other"}
TYPES = {"promise": "Promise not kept", "request": "Request not done", "meeting": "Meeting not followed up",
         "deliverable": "File, link or update not sent"}

SYSTEM = """You check the chats of Insight Fusion Analytics (IFA), a small trading-analytics company, for work that should have been done but was not.
People from IFA are marked (IFA). Everyone else is a client, applicant or outside person.

For each chat, look at the messages marked NEW and list only items that IFA (or one IFA person) must act on:
- promise: someone from IFA commits to do something ("will send", "I'll check", "by tomorrow").
- request: someone asks IFA or an IFA person to do something (send, fix, check, reply, decide, join).
- meeting: a call or meeting is asked for, booked, moved or cancelled and needs a follow-up (time, invite, link).
- deliverable: a file, report, link, access or update is asked for or promised.
Do NOT list: greetings, thanks, FYI updates, status logs and reports, questions already answered, anything done in the same
message (a message that says it sent or shared something IS the delivery), polls, and things IFA asks clients, applicants or
other outside people to do (those are not IFA's work). owed_by_ifa must be true only when an IFA person has to act.

Then use ALL later messages in the same chat to decide the status:
- done: a later message shows it was done, sent, answered or no longer needed. Give that message as done_quote.
- not_done: it was due (stated deadline, or 24 hours for a reply) and nothing later shows it done.
- pending: not due yet.
If you are not sure, lower the confidence. Never guess a quote.

Also re-check the OPEN items listed for a chat and give their status now, by id.
For each WAITING line, say whether IFA needs to reply at all. needs_reply is false only if NONE of the listed messages needs a reply
(thanks, goodbyes, "ok", spam and broadcasts do not; any question or request does).

Answer with JSON only:
{"items":[{"chat":"C1","type":"promise|request|meeting|deliverable","quote":"exact words copied from one message, at most 200 characters",
"said_by":"name","owner":"who should act, or IFA","due":"YYYY-MM-DD HH:MM in IST or null","status":"done|not_done|pending",
"done_quote":"exact words or null","owed_by_ifa":true,"confidence":0.0,"why":"one short sentence"}],
"updates":[{"id":"...","status":"done|not_done|pending","done_quote":"exact words or null","confidence":0.0}],
"waiting":[{"id":"...","needs_reply":true,"confidence":0.0,"why":"short"}]}"""

def norm(s):
    return re.sub(r"\s+", " ", (s or "")).strip().lower().strip('"“”\'‘’')

class BadBatch(Exception):
    pass

def call_ai(prompt, log):
    body = json.dumps({"model": MODEL, "temperature": 0, "reasoning_effort": "low", "max_tokens": 3000,
                       "response_format": {"type": "json_object"},
                       "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}]}).encode()
    for attempt in range(6):
        req = urllib.request.Request(URL, data=body, headers={"Authorization": f"Bearer {KEY}", "Content-Type": "application/json",
                                                              "User-Agent": "ifa-collector"})
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                d = json.load(r)
                log["tokens"] += d.get("usage", {}).get("total_tokens", 0)
                return json.loads(d["choices"][0]["message"]["content"] or "{}")
        except urllib.error.HTTPError as e:
            if e.code == 400:
                msg = e.read().decode("utf-8", "replace")[:300]
                if "json_validate_failed" in msg and attempt < 2: continue      # the model wrote broken JSON: try again
                raise BadBatch(msg)
            if e.code == 429 and attempt < 5:
                wait = float(e.headers.get("retry-after") or 20)
                if wait > 300: raise RuntimeError("Groq daily limit reached")
                time.sleep(wait + 2); continue
            raise
        except (json.JSONDecodeError, KeyError):
            if attempt < 2: continue
            return {}

# ---------- gather conversations ----------
def conversations(con, since_all):
    """Returns chats with new messages since their last AI check: [{key, platform, place_key, name, kind, msgs:[(time, who, is_ifa, text)], new_from}]"""
    names = rules.team_names(con)
    kinds = rules.place_kinds(con)
    done_until = dict(con.execute("SELECT k, v FROM state WHERE k LIKE 'ai_until:%'").fetchall())
    out = []
    def add(platform, key, msgs, kind, name):
        if not msgs: return
        until = done_until.get(f"ai_until:{platform}:{key}", since_all)
        if msgs[-1][0] <= until: return
        start = (rules.t(until) - timedelta(days=CONTEXT_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
        msgs = [m for m in msgs if m[0] >= start][-MAX_MSGS_PER_CHAT:]
        out.append({"platform": platform, "place_key": key, "name": name, "kind": kind, "msgs": msgs, "new_from": until})
    rows = con.execute("SELECT chat_id, time, author, text, from_me, who FROM wa_messages WHERE chat_id IS NOT NULL AND time>=? "
                       "AND mtype NOT IN ('revoked','call_log') ORDER BY chat_id, time", (MONITOR_START,)).fetchall()
    by = {}
    for r in rows: by.setdefault(r[0], []).append(r)
    for chat, ms in by.items():
        kind, name = kinds.get(("whatsapp", chat), (None, chat))
        if kind == "not_ifa": continue
        add("whatsapp", chat, [(rules.iso(rules.t(m[1])), m[2] or ("IFA" if m[4] else "them"), rules.is_team(m[2], names, bool(m[4])) or (m[5] == "team" and not m[2]), m[3]) for m in ms],
            kind or "unsorted", name)
    by = {}
    for r in con.execute("SELECT chat_id, time, from_name, text, is_bot FROM tg_messages WHERE time>=? ORDER BY chat_id, time", (MONITOR_START,)):
        by.setdefault(str(r[0]), []).append(r)
    for chat, ms in by.items():
        kind, name = kinds.get(("telegram", chat), ("internal", chat))
        if kind == "not_ifa": continue
        add("telegram", chat, [(rules.iso(rules.t(m[1])), m[2], rules.is_team(m[2], names, False, bool(m[4])), m[3]) for m in ms], kind, name)
    try:
        a = sqlite3.connect(f"file:{rules.AGENT_DB}?mode=ro", uri=True, timeout=30)
        by = {}
        for r in a.execute("SELECT room_id, created_at, sender, text, is_own FROM messages WHERE created_at>=? ORDER BY room_id, created_at", (MONITOR_START,)):
            by.setdefault(r[0], []).append(r)
        for room, ms in by.items():
            kind, name = kinds.get(("upwork", room), ("clients", room))
            if kind == "not_ifa": continue
            add("upwork", room, [(rules.iso(rules.t(m[1])), m[2], bool(m[4]) or rules.is_team(m[2], names), m[3]) for m in ms], kind, name)
    except Exception:
        pass
    users = dict(con.execute("SELECT id, name FROM td_users").fetchall())
    by = {}
    for r in con.execute("SELECT n.item_id, n.posted_at, n.posted_uid, n.content, i.content, i.project_id, p.name FROM td_notes n "
                         "JOIN td_items i ON i.id=n.item_id JOIN td_projects p ON p.id=i.project_id "
                         "WHERE n.is_deleted=0 AND n.posted_at>=? ORDER BY n.item_id, n.posted_at", (MONITOR_START,)):
        by.setdefault(r[0], []).append(r)
    for item, ms in by.items():
        kind, _ = kinds.get(("todoist", ms[0][5]), ("project", None))
        if kind in ("not_ifa", "template", "archived"): continue
        add("todoist", item, [(rules.iso(rules.t(m[1])), users.get(m[2], "someone"), True, m[3]) for m in ms],
            "internal", f"{ms[0][6]} › {ms[0][4][:80]}")
    return out

def chat_text(c, open_items, waiting):
    lines = [f"| {c['platform']} | {c['name']} | {c['kind']}"]
    for t, who, ifa, text in c["msgs"]:
        d = rules.t(t).astimezone(IST).strftime("%m-%d %H:%M")
        mark = " NEW" if t > c["new_from"] else ""
        lines.append(f"[{d}{mark}] {who}{' (IFA)' if ifa else ''}: {re.sub(r'\\s+', ' ', text or '')[:500]}")
    for o in open_items:
        lines.append(f"OPEN {o['id']}: {o['type']} \"{o['quote'][:150]}\" (owner {o['owner']}, due {o['due']})")
    for w in waiting:
        waiting_msgs = [m for m in c["msgs"] if not m[2] and w.get("since") and m[0] >= w["since"]][-6:] or [(None, None, None, w["evidence"])]
        lines.append(f"WAITING {w['id']}: outside messages with no reply from IFA yet: " +
                     " | ".join(f"\"{(m[3] or '')[:160]}\"" for m in waiting_msgs))
    return "\n".join(lines)

def quote_ok(q, msgs):
    q = norm(q)[:120]
    return bool(q) and len(q) >= 6 and any(q in norm(m[3]) for m in msgs)

def quote_time(q, msgs):
    q = norm(q)[:120]
    for m in msgs:
        if q in norm(m[3]): return m[0]
    return None

def item_id(platform, key, quote):
    return hashlib.sha1(f"ai|{platform}|{key}|{norm(quote)[:120]}".encode()).hexdigest()[:16]

# ---------- main ----------
def main(dry=False):
    """Retired 23 Dec (audit aicats-01): the old phase-3 AI never runs again. The only AI stage is ai_v1, behind ai_mode."""
    if os.environ.get("IFA_OLD_AI_FORCE") != "yes":
        return "old AI retired: use ai_v1 (ai_mode setting); nothing run"
    con = db()
    now = datetime.now(timezone.utc)
    log = {"calls": 0, "tokens": 0, "dropped": 0}
    since_all = os.environ.get("AI_SINCE") or (now - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    chats = conversations(con, since_all)
    # biggest risk first: clients, then hiring, then internal
    order = {"client": 0, "clients": 0, "hiring": 1, "unsorted": 2, "direct": 2, "other": 2, "project": 3, "internal": 3}
    chats.sort(key=lambda c: (order.get(c["kind"], 4), c["msgs"][-1][0]), reverse=False)
    open_by = {}
    for o in con.execute("SELECT * FROM ai_items WHERE status IN ('not_done','pending','review')"):
        open_by.setdefault((o["platform"], o["place_key"]), []).append(dict(o))
    wait_by = {}
    for w in con.execute("SELECT id, platform, place_key, evidence, since FROM misses WHERE closed_at IS NULL AND status IN ('review','open','unsorted') "
                         "AND rule LIKE 'reply_%' AND id NOT IN (SELECT miss_id FROM ai_verdicts)"):
        wait_by.setdefault((w["platform"], w["place_key"]), []).append(dict(w))
    # pack chats into calls
    batches, cur, size = [], [], 0
    for c in chats:
        k = (c["platform"], c["place_key"])
        txt = chat_text(c, open_by.get(k, []), wait_by.get(k, []))
        if cur and size + len(txt) > BATCH_CHARS:
            batches.append(cur); cur, size = [], 0
        cur.append((c, txt)); size += len(txt)
    if cur: batches.append(cur)
    done_chats, left = 0, 0
    for b in batches:
        if log["calls"] >= MAX_CALLS:
            left += len(b); continue
        ids = {f"C{i + 1}": c for i, (c, _) in enumerate(b)}
        prompt = (f"Now: {now.astimezone(IST).strftime('%Y-%m-%d %H:%M')} IST.\n\n" +
                  "\n\n".join(f"### C{i + 1} {t}" for i, (_, t) in enumerate(b)))
        try:
            res = call_ai(prompt, log); log["calls"] += 1
        except BadBatch as e:
            log["calls"] += 1; log["bad_batches"] = log.get("bad_batches", 0) + 1; left += len(b)
            continue                     # skip only this batch; its chats are tried again next run
        except Exception as e:
            log["error"] = str(e)[:200]; left += len(b); break
        if not isinstance(res, dict): res = {}
        as_list = lambda k: [x for x in (res.get(k) or []) if isinstance(x, dict)] if isinstance(res.get(k), list) else []
        valid_open = {o["id"]: o for c in ids.values() for o in open_by.get((c["platform"], c["place_key"]), [])}
        valid_wait = {w["id"] for c in ids.values() for w in wait_by.get((c["platform"], c["place_key"]), [])}
        for it in as_list("items"):
            c = ids.get(str(it.get("chat")))
            if not c or it.get("type") not in TYPES or not isinstance(it.get("quote"), str) or not quote_ok(it.get("quote"), c["msgs"]):
                log["dropped"] += 1; continue
            if it.get("owed_by_ifa") is False or re.fullmatch(r"\W*\[[\w:. -]+\]\W*", it.get("quote") or ""):
                continue                    # outside person's job, or a poll / media placeholder
            said_ifa = any(norm(it["quote"])[:60] in norm(m[3]) and m[2] for m in c["msgs"])
            if it["type"] in ("request", "meeting") and said_ifa and c["kind"] in EXTERNAL:
                continue                    # IFA asking a client or applicant to do something: their job, not IFA's
            if it["type"] in ("promise", "deliverable", "meeting") and said_ifa and DELIVERED.search(it["quote"]):
                continue                    # the message itself is the delivery
            st = it.get("status")
            if st == "done" and not quote_ok(it.get("done_quote"), c["msgs"]): st = "review"   # done, but no proof found
            try: conf = float(it.get("confidence") or 0)
            except (TypeError, ValueError): conf = 0.0
            if st == "not_done" and conf < OPEN_CONF: st = "review"
            if st not in ("done", "not_done", "pending", "review"): st = "review"
            iid = item_id(c["platform"], c["place_key"], it["quote"])
            con.execute("INSERT INTO ai_items(id,platform,place_key,place_name,place_kind,type,quote,quote_time,said_by,owner,due,status,done_quote,confidence,why,first_seen,updated_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET status=excluded.status, done_quote=excluded.done_quote, "
                        "confidence=excluded.confidence, why=excluded.why, due=COALESCE(excluded.due, due), updated_at=excluded.updated_at",
                        (iid, c["platform"], c["place_key"], c["name"], c["kind"], it["type"], it["quote"][:300], quote_time(it["quote"], c["msgs"]),
                         it.get("said_by"), it.get("owner"), it.get("due"), st, it.get("done_quote"), conf, (it.get("why") or "")[:200], now_iso(), now_iso()))
        for u in as_list("updates"):
            o = valid_open.get(u.get("id"))
            if not o: continue
            c = next(x for x in ids.values() if (x["platform"], x["place_key"]) == (o["platform"], o["place_key"]))
            st = u.get("status")
            if st == "done" and not quote_ok(u.get("done_quote"), c["msgs"]): continue       # keep open without proof
            if st in ("done", "not_done", "pending"):
                con.execute("UPDATE ai_items SET status=?, done_quote=?, confidence=?, updated_at=? WHERE id=?",
                            (st, u.get("done_quote"), float(u.get("confidence") or 0), now_iso(), o["id"]))
        for w in as_list("waiting"):
            if w.get("id") in valid_wait:
                con.execute("INSERT OR REPLACE INTO ai_verdicts(miss_id,needs_reply,confidence,why,at) VALUES(?,?,?,?,?)",
                            (w["id"], int(bool(w.get("needs_reply", True))), float(w.get("confidence") or 0), (w.get("why") or "")[:200], now_iso()))
        for c in ids.values():
            con.execute("INSERT OR REPLACE INTO state(k,v) VALUES(?,?)", (f"ai_until:{c['platform']}:{c['place_key']}", c["msgs"][-1][0]))
            done_chats += 1
        con.commit()
    publish(con, now)
    detail = (f"{log['calls']} AI calls, {log['tokens']:,} tokens, {done_chats} chats checked, {left} left for next run, "
              f"{log['dropped']} answers dropped (quote not found)" + (f", {log['bad_batches']} batches skipped (bad AI answer)" if log.get("bad_batches") else "")
              + (f"; {log['error']}" if log.get("error") else ""))
    con.execute("INSERT INTO ai_log VALUES(?,?,?,?,?,?)", (now_iso(), log["calls"], log["tokens"], done_chats, log["dropped"], detail))
    run(con, "ai", "error" not in log, detail)
    con.commit(); con.close()
    return detail

def publish(con, now):
    """Turns AI items into dashboard items. Pending items become not done once their due time passes."""
    sev = {"client": "High", "clients": "High", "hiring": "Medium"}
    live = set()
    overdue_tasks = {r[0] for r in con.execute("SELECT DISTINCT substr(link, length('https://app.todoist.com/app/task/')+1) FROM misses "
                                               "WHERE closed_at IS NULL AND rule IN ('overdue','recurring_missed')")}
    waiting = {}
    for r in con.execute("SELECT platform, place_key, evidence FROM misses WHERE closed_at IS NULL AND rule LIKE 'reply_%'"):
        waiting.setdefault((r[0], r[1]), []).append(norm(r[2]))
    latest_per_task = {}
    for o in con.execute("SELECT id, place_key, quote_time FROM ai_items WHERE platform='todoist' AND status IN ('not_done','pending','review')"):
        if o[1] not in latest_per_task or (o[2] or "") > latest_per_task[o[1]][1]: latest_per_task[o[1]] = (o[0], o[2] or "")
    for o in con.execute("SELECT * FROM ai_items"):
        o = dict(o); st = o["status"]
        if o["platform"] == "todoist" and (o["place_key"] in overdue_tasks or latest_per_task.get(o["place_key"], (o["id"],))[0] != o["id"]):
            continue                                   # the task itself is already listed, or a newer comment covers it
        if any(norm(o["quote"])[:80] in w for w in waiting.get((o["platform"], o["place_key"]), [])):
            continue                                   # the same unanswered message is already listed by the reply rule
        due = None
        try: due = rules.t(o["due"].replace(" ", "T")) if o["due"] else None
        except Exception: due = None
        if st == "not_done" and due and due > now:
            st = "pending"                             # a stated due date still in the future cannot be missed yet
        if st == "pending":
            # past a stated due time = not done; no due time and 24 h passed = review (no proof it was missed)
            base = due or (rules.t(o["quote_time"]) + timedelta(hours=24) if o["quote_time"] else None)
            if base and base <= now: st = "not_done" if due else "review"
            elif base and due and (base - now).total_seconds() < 6 * 3600: st = "at_risk"
            else: continue
        if st not in ("not_done", "review", "at_risk"): continue
        mid = "ai" + o["id"]
        live.add(mid)
        s = sev.get(o["place_kind"], "Medium")
        if s == "High" and o["type"] in ("request", "deliverable", "meeting") and o["quote_time"] and (now - rules.t(o["quote_time"])).days >= 2:
            s = "Critical"
        when = f" (due {o['due']} IST)" if o["due"] else ""
        con.execute("INSERT INTO misses(id,platform,place_key,place_name,rule,severity,title,detail,evidence,since,assignee,link,status,backlog,first_seen,last_seen) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,0,?,?) ON CONFLICT(id) DO UPDATE SET severity=excluded.severity, title=excluded.title, detail=excluded.detail, "
                    "status=excluded.status, last_seen=excluded.last_seen, closed_at=NULL, close_reason=NULL",
                    (mid, o["platform"], o["place_key"], o["place_name"], "ai_" + o["type"], s, f"{TYPES[o['type']]}{when}",
                     f"{o['why'] or ''} Said by {o['said_by'] or '?'}; to do: {o['owner'] or 'IFA'}. AI confidence {int((o['confidence'] or 0) * 100)}%.",
                     o["quote"], o["quote_time"], o["owner"] if o["owner"] and o["owner"] != "IFA" else None,
                     "https://app.todoist.com/app/task/" + o["place_key"] if o["platform"] == "todoist" else None,
                     {"not_done": "open", "review": "review", "at_risk": "at_risk"}[st], now_iso(), now_iso()))
    for (mid, iid) in con.execute("SELECT id, substr(id,3) FROM misses WHERE rule LIKE 'ai_%' AND closed_at IS NULL").fetchall():
        if mid not in live:
            r = con.execute("SELECT done_quote FROM ai_items WHERE id=?", (iid,)).fetchone()
            con.execute("UPDATE misses SET closed_at=?, close_reason=? WHERE id=?",
                        (now_iso(), f"Done (AI): “{(r[0] or '')[:120]}”" if r and r[0] else "Done (AI)", mid))

if __name__ == "__main__":
    print(main(dry="--dry" in sys.argv))
