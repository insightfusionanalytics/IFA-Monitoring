"""Phase 2: rule checks. Exact rules only, no AI. Every run rebuilds the list of what is not done;
items that no longer qualify are closed automatically, with the reason."""
import hashlib, json, os, re, sqlite3
from datetime import datetime, timedelta, timezone
from common import db, run, now_iso, MONITOR_START

IST = timezone(timedelta(hours=5, minutes=30))
AGENT_DB = os.environ.get("UPWORK_AGENT_DB", "/opt/upwork-agent/data/agent.db")
REPLY_HOURS = {"client": 24, "hiring": 24, "unsorted": 24}     # reply within (checklist: 24 h clients, 1 working day hiring)
AT_RISK_HOURS = 18                                            # checklist: client message 18 to 24 h old with no reply
TEMPLATE = re.compile(r"\b(template|blueprint|demo|test)\b", re.I)
# 23 Dec audit (core-02, core-03): a client message needs no reply only when the WHOLE message is an acknowledgement
# (a few thank-you / ok words) or has no letters at all (emoji, sticker). Anything else, even with "thanks" in it, needs a reply.
ACK_WORDS = set("""ok okay k kk sure thanks thank thankyou thx ty you u a lot so much very great perfect noted got it cool fine alright
no worries problem np welcome youre you're done awesome nice good super haha hahaha lol will do sounds appreciate appreciated
understood yes yeah yep ya much again bro sir dear man all the best wonderful amazing excellent guys it's its been pleasure
working with take care cheers luck have nice day weekend see soon talk later happy new year merry christmas wishes""".split())
ACK = re.compile(r"^\W*(ok(ay)?|sure|thanks?|thank you|noted|got it|great|perfect|cool|👍|🙏|👌)\W*$", re.I)   # kept for old callers
def no_reply_needed(text):
    t = (text or "").strip()
    if not re.search(r"[^\W_]", t, re.UNICODE) or re.fullmatch(r"\[(sticker|reaction|gif)\]", t, re.I):
        return True                                          # emoji only, sticker, reaction
    if "?" in t: return False
    words = re.findall(r"[a-z']+", t.lower())
    return 0 < len(words) <= 12 and all(w in ACK_WORDS for w in words)
SEED_TEAM = ["Anmol Pathak", "Chirag Pandya", "Ajinkya Dhumal", "Temi", "mohanapriyabal", "Mohanapriya",
             "Sambhavi", "Pradeep Dey", "Insight Fusion Analytics", "IFA (this phone)", "Anmol P.", "Chirag P."]
PRIORITY = {4: "Critical", 3: "High", 2: "Medium", 1: "Low"}    # Todoist API: 4 = P1

def t(s):
    if not s: return None
    s = str(s).replace(" ", "T")
    d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=IST)          # Todoist floating dates are IFA local time

def iso(d): return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
def hrs(a, b): return (a - b).total_seconds() / 3600
def mid(*parts): return hashlib.sha1("|".join(str(p) for p in parts).encode()).hexdigest()[:16]
def age(h): return f"{int(h)} h" if h < 48 else f"{int(h // 24)} days"

def team_names(con):
    names = [r[0] for r in con.execute("SELECT name FROM team")]
    if not names:
        for n in SEED_TEAM: con.execute("INSERT OR IGNORE INTO team(name,added_by) VALUES(?, 'seed')", (n,))
        names = SEED_TEAM
    return [n.lower() for n in names]

_TEAM_RX = {}
def is_team(author, names, from_me=False, is_bot=False):
    """Team = sent from our phone, marked team by the WhatsApp extension (is_bot carries who='team'), or a team name as WHOLE words
    in the author (23 Dec audit aicats-10: 'Temi' must not match 'Artemis')."""
    if from_me or is_bot: return True
    a = (author or "").lower()
    if not a: return False
    key = tuple(names)
    rx = _TEAM_RX.get(key)
    if rx is None:
        rx = _TEAM_RX[key] = re.compile(r"(?<![a-z0-9])(" + "|".join(re.escape(n) for n in sorted(set(names), key=len, reverse=True) if n) + r")(?![a-z0-9])") if names else None
    return bool(rx and rx.search(a))

def place_kinds(con):
    return {(r[0], r[1]): (r[2] or r[3], r[4]) for r in con.execute("SELECT platform, key, kind, auto_kind, name FROM places")}

def unanswered(msgs, names, now, kind):
    """msgs: [(time, author, text, from_me, is_bot)] oldest first. Returns the first message nobody from IFA answered."""
    last_team = None
    for m in msgs:
        if is_team(m[1], names, m[3], m[4]): last_team = m[0]
    waiting = [m for m in msgs if (last_team is None or m[0] > last_team) and not is_team(m[1], names, m[3], m[4])]
    if not waiting: return None
    first, last = waiting[0], waiting[-1]
    h = hrs(now, first[0])
    limit = REPLY_HOURS.get(kind, 24)
    review = all(no_reply_needed(m[2]) for m in waiting)
    if h >= limit:
        state = "review" if review else "missed"
    elif kind == "client" and h >= AT_RISK_HOURS and not review:
        state = "at_risk"
    else:
        return None
    return {"first": first, "last": last, "n": len(waiting), "hours": h, "state": state, "limit": limit}

LOG = []   # every check this run made, with its result: the "Checks" page

def log(platform, key, name, check, result, detail):
    LOG.append((platform, str(key), name, check, result, detail[:400]))

def fmt(d): return d.astimezone(IST).strftime("%d %b %H:%M")

def chat_rule(out, platform, key, name, kind, msgs, names, now, who_label):
    u = unanswered(msgs, names, now, kind)
    check = f"Reply within {REPLY_HOURS.get(kind, 24)} h ({kind})"
    if not u:
        outside = [m for m in msgs if not is_team(m[1], names, m[3], m[4])]
        team = [m for m in msgs if is_team(m[1], names, m[3], m[4])]
        if not outside:
            log(platform, key, name, check, "ok", f"{len(msgs)} messages since 1 Dec, all from IFA; nobody waiting")
        elif team and team[-1][0] > outside[-1][0]:
            log(platform, key, name, check, "ok", f"Last outside message {fmt(outside[-1][0])} ({outside[-1][1] or who_label}); "
                                                  f"answered by {team[-1][1] or 'IFA'} at {fmt(team[-1][0])}")
        else:
            log(platform, key, name, check, "ok", f"Last outside message {fmt(outside[-1][0])} is under 24 h old; not due yet")
        return
    log(platform, key, name, check, {"missed": "not_done", "review": "review", "at_risk": "at_risk"}[u["state"]],
        f"Waiting since {fmt(u['first'][0])} ({age(u['hours'])}); last: “{(u['last'][2] or '')[:150]}”")
    what = {"client": "Client", "hiring": "Applicant", "unsorted": "Message"}[kind]
    sev = {"client": "Critical", "hiring": "High", "unsorted": "Medium"}[kind]
    if u["state"] == "at_risk":
        title, sev = f"{what} waiting {age(u['hours'])}: reply before {u['limit']} h", "Medium"
    elif u["state"] == "review":
        title = f"{what}'s last message may not need a reply ({age(u['hours'])} ago)"
    else:
        title = f"{what} not answered for {age(u['hours'])}"
    out.append({"id": mid("reply", platform, key, iso(u["first"][0])), "platform": platform, "place_key": key, "place_name": name,
                "rule": f"reply_{kind}", "severity": sev, "title": title,
                "detail": f"{u['n']} message{'s' if u['n'] > 1 else ''} from {u['first'][1] or who_label} with no reply from IFA since "
                          f"{u['first'][0].astimezone(IST).strftime('%d %b %H:%M')} IST. Reply within {u['limit']} h.",
                "evidence": (u["last"][2] or "")[:400], "since": iso(u["first"][0]), "assignee": None,
                "status": "unsorted" if kind == "unsorted" and u["state"] == "missed" else
                          {"missed": "open", "review": "review", "at_risk": "at_risk"}[u["state"]], "backlog": 0, "link": None})

def check_whatsapp(con, out, names, now, kinds):
    rows = con.execute("SELECT chat_id, time, author, text, from_me, who FROM wa_messages WHERE chat_id IS NOT NULL AND time>=? "
                       "AND mtype NOT IN ('revoked','call_log','e2e_notification') ORDER BY chat_id, time", (MONITOR_START,)).fetchall()
    by = {}
    for r in rows:
        by.setdefault(r[0], []).append((t(r[1]), r[2], r[3], bool(r[4]), r[5] == "team" and not r[2]))
    for chat, msgs in by.items():
        kind, name = kinds.get(("whatsapp", chat), (None, chat))
        k = {"client": "client", "hiring": "hiring", "direct": "unsorted", "other": "unsorted", None: "unsorted"}.get(kind)
        if not k:                              # internal and not_ifa: no reply rule
            log("whatsapp", chat, name, "Reply within 24 h", "skipped", "Internal team group: no reply rule (AI checks cover requests)"
                if kind == "internal" else "Marked not IFA work")
            continue
        chat_rule(out, "whatsapp", chat, name, k, msgs, names, now, "them")

def check_telegram(con, out, names, now, kinds):
    for (chat,) in con.execute("SELECT DISTINCT chat_id FROM tg_messages WHERE time>=?", (MONITOR_START,)).fetchall():
        kind, name = kinds.get(("telegram", str(chat)), (None, str(chat)))
        if kind != "client":
            log("telegram", chat, name, "Reply within 24 h", "skipped", "Internal team group: no reply rule (AI checks cover requests)")
            continue
        msgs = [(t(r[0]), r[1], r[2], False, bool(r[3])) for r in con.execute(
            "SELECT time, from_name, text, is_bot FROM tg_messages WHERE chat_id=? ORDER BY time", (chat,))]
        chat_rule(out, "telegram", str(chat), name, "client", msgs, names, now, "the client")

def check_upwork(con, out, names, now, kinds):
    try:
        a = sqlite3.connect(f"file:{AGENT_DB}?mode=ro", uri=True, timeout=30)
    except Exception:
        return
    by = {}
    for room, ts, sender, text, own in a.execute("SELECT room_id, created_at, sender, text, is_own FROM messages WHERE created_at>=? ORDER BY room_id, created_at", (MONITOR_START,)):
        by.setdefault(room, []).append((t(ts), sender, text, bool(own), False))
    for room, msgs in by.items():
        kind, name = kinds.get(("upwork", room), ("clients", room))
        if kind == "not_ifa":
            log("upwork", room, name, "Reply within 24 h", "skipped", "Marked not IFA work"); continue
        k = "hiring" if kind == "hiring" else "client"
        before = len(out)
        chat_rule(out, "upwork", room, name, k, msgs, names, now, "the client" if k == "client" else "the applicant")
        for x in out[before:]:
            x["link"] = f"https://www.upwork.com/ab/messages/rooms/{room}"

def check_todoist(con, out, now, kinds):
    users = dict(con.execute("SELECT id, name FROM td_users").fetchall())
    start = t(MONITOR_START + "T00:00:00")
    for r in con.execute("SELECT i.*, p.name pname FROM td_items i JOIN td_projects p ON p.id=i.project_id "
                         "WHERE i.checked=0 AND i.is_deleted=0 AND i.due_date IS NOT NULL AND p.is_archived=0 AND p.is_deleted=0"):
        r = dict(r)
        kind, _ = kinds.get(("todoist", r["project_id"]), ("project", None))
        tname = f"{r['pname']} › {(r['content'] or '')[:90]}"
        if kind in ("not_ifa", "archived", "template"):
            log("todoist", r["id"], tname, "Done by due date", "skipped", f"Project left out ({kind})"); continue
        due = t(r["due_date"])
        if len(r["due_date"]) == 10: due = due + timedelta(days=1)     # a date without a time is due by the end of that day
        if due > now:
            log("todoist", r["id"], tname, "Done by due date", "ok", f"Not due yet (due {r['due_date'][:16]})"); continue
        log("todoist", r["id"], tname, "Done by due date", "not_done",
            f"{'Repeating task' if r['is_recurring'] else 'Task'} due {r['due_date'][:16]} still open"
            + (" (before 1 Dec: old backlog)" if due < start else "") + f"; assigned to {users.get(r['responsible_uid']) or 'nobody'}")
        late = hrs(now, due)
        who = users.get(r["responsible_uid"]) if r["responsible_uid"] else None
        rec = bool(r["is_recurring"])
        out.append({"id": mid("todo", r["id"], r["due_date"]), "platform": "todoist", "place_key": r["project_id"], "place_name": r["pname"],
                    "rule": "recurring_missed" if rec else "overdue", "severity": PRIORITY.get(r["priority"], "Low"),
                    "title": (f"Repeating task not done: {r['content']}" if rec else f"Overdue {age(late)}: {r['content']}")[:300],
                    "detail": f"Due {due.astimezone(IST).strftime('%d %b %Y %H:%M') if len(r['due_date']) > 10 else r['due_date']}"
                              + (f" ({r['due_string']})" if rec and r["due_string"] else "") + f". Assigned to {who or 'nobody'}.",
                    "evidence": "", "since": iso(due), "assignee": who, "status": "open",
                    "backlog": int(due < start), "link": f"https://app.todoist.com/app/task/{r['id']}"})

def main():
    con = db()
    now = datetime.now(timezone.utc)
    try:
        # templates and demos are left out unless the admin says otherwise
        for key, name in con.execute("SELECT key, name FROM places WHERE platform='todoist' AND kind IS NULL AND auto_kind='project'").fetchall():
            if TEMPLATE.search(name or ""):
                con.execute("UPDATE places SET auto_kind='template' WHERE platform='todoist' AND key=?", (key,))
        import categorize
        categorize.run(con)                       # step 1: every chat, room and project gets a category and a project
        names = team_names(con)
        kinds = place_kinds(con)
        out = []
        LOG.clear()
        check_whatsapp(con, out, names, now, kinds)
        check_telegram(con, out, names, now, kinds)
        check_upwork(con, out, names, now, kinds)
        check_todoist(con, out, now, kinds)
        n = now_iso()
        verdicts = {v[0]: v[1] for v in con.execute("SELECT miss_id, why FROM ai_verdicts WHERE needs_reply=0 AND confidence>=0.85")}
        out = [x for x in out if x["id"] not in verdicts]
        ids = {x["id"] for x in out}
        for x in out:
            con.execute("INSERT INTO misses(id,platform,place_key,place_name,rule,severity,title,detail,evidence,since,assignee,link,status,backlog,first_seen,last_seen) "
                        "VALUES(:id,:platform,:place_key,:place_name,:rule,:severity,:title,:detail,:evidence,:since,:assignee,:link,:status,:backlog,:n,:n) "
                        "ON CONFLICT(id) DO UPDATE SET place_name=excluded.place_name, severity=excluded.severity, title=excluded.title, detail=excluded.detail, "
                        "evidence=excluded.evidence, assignee=excluded.assignee, status=excluded.status, backlog=excluded.backlog, last_seen=excluded.last_seen, "
                        "closed_at=NULL, close_reason=NULL", {**x, "n": n})
        closed = 0
        for (i, rule) in con.execute("SELECT id, rule FROM misses WHERE closed_at IS NULL AND rule NOT LIKE 'ai_%'").fetchall():
            if i not in ids:
                reason = ("Task done, rescheduled or removed" if rule in ("overdue", "recurring_missed") else
                          f"No reply needed (AI): {verdicts[i]}" if i in verdicts else "Replied, or no longer waiting")
                con.execute("UPDATE misses SET closed_at=?, close_reason=? WHERE id=?", (n, reason, i)); closed += 1
        # completed tasks are checks that passed: log those done since 1 Dec
        for r in con.execute("SELECT c.task_id, c.content, c.completed_at, p.name FROM td_completed c LEFT JOIN td_projects p ON p.id=c.project_id"):
            log("todoist", r[0], f"{r[3] or '?'} › {(r[1] or '')[:90]}", "Done by due date", "done", f"Completed {r[2][:16].replace('T', ' ')} UTC")
        con.execute("DELETE FROM check_log")
        con.executemany("INSERT INTO check_log(platform,place_key,place_name,check_name,result,detail,at) VALUES(?,?,?,?,?,?,?)",
                        [l + (n,) for l in LOG])
        # AI items also appear on the Checks page with their result
        for r in con.execute("SELECT platform, place_key, place_name, type, status, quote, done_quote, confidence FROM ai_items"):
            res = {"done": "done", "not_done": "not_done", "review": "review", "pending": "ok"}.get(r[4], r[4])
            con.execute("INSERT INTO check_log(platform,place_key,place_name,check_name,result,detail,at) VALUES(?,?,?,?,?,?,?)",
                        (r[0], r[1], r[2], f"AI: {r[3]} kept", res, (f"“{(r[5] or '')[:150]}”" + (f" → done: “{(r[6] or '')[:100]}”" if r[6] else "")
                         + (" (not due yet)" if r[4] == "pending" else ""))[:400], n))
        c = {s: sum(x["status"] == s for x in out) for s in ("open", "review", "at_risk", "unsorted")}
        run(con, "rules", True, f"{c['open']} not done, {c['at_risk']} at risk, {c['review']} to review, "
                                f"{c['unsorted']} waiting in unsorted chats, {closed} closed this run")
    except Exception as e:
        run(con, "rules", False, e); con.commit(); raise
    con.commit(); con.close()

if __name__ == "__main__":
    main()
