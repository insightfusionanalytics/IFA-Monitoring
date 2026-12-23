"""Group B: the AI checks of V1 stage 2 (checks 1, 2, 6, 7, 8) and the blueprint checks that need reading (365, 41, 369).
Follows Anmol's 'Use little AI' rules: once a day; only confirmed client chats (WhatsApp, Telegram, Upwork client rooms);
only messages new since the last run; code first drops emoji, ok, thanks, media and system messages and masks phone numbers and
emails; one call for all checks: each client's new messages plus that client's open card titles; the answer is a short list of
agreed things with no card. Every item must quote a message that exists, or it is dropped.
Mode (settings page, 'ai_mode'): off = never runs; preview = runs and shows its items on the AI tab, not counted;
on = items are counted like the other checks. Read only: nothing is changed anywhere."""
import hashlib, json, os, re, sqlite3, time, urllib.request, urllib.error
from datetime import datetime, timedelta, timezone
from common import db, run, now_iso, mask, MONITOR_START
from rules import t, iso, hrs, is_team, team_names, AGENT_DB, IST
import v1

KEY = os.environ.get("GROQ_API_KEY", "")
MODEL = os.environ.get("AI_MODEL", "openai/gpt-oss-20b")
URL = "https://api.groq.com/openai/v1/chat/completions"
BATCH_CHARS = 14000            # about 4,000 tokens a call: the free plan allows 8,000 tokens a minute
TYPES = {   # type: (check number, what the miss is, role whose miss)
    "demo": (1, "A demo was scheduled and is not in Todoist", "owner"),
    "proposal": (2, "A proposal or quote was asked for or promised and is not in Todoist", "owner"),
    "file": (6, "A file or report we promised is not in Todoist", "owner"),
    "agreed": (7, "Something agreed or asked for is not in Todoist", "owner"),
    "complaint": (8, "A complaint or refund request is not in Todoist for Anmol", "founder"),
    "delivery_date": (1365, "We promised a delivery date and it passed with no delivery or warning", "owner"),
    "nothing_more": (1041, "The client says there is nothing more to do or pauses the work", "founder"),
    "team_promise": (1369, "A team member promised a date, price or extra work without approval", "founder"),
}
SYSTEM = """You read the new client messages of Insight Fusion Analytics (IFA), a small trading-analytics company.
Messages from IFA people are marked (IFA). For each chat you also get the titles of that client's open Todoist cards.
List only things that must be tracked in Todoist and have NO matching card yet:
- demo: a demo or call with the client is fixed for a date.
- proposal: the client asks for a quote, price or proposal, or IFA promises one.
- file: IFA promises to send a file, report, code, link or access.
- agreed: anything else IFA agrees or the client asks IFA to do.
- complaint: a complaint, frustration, refund, dispute or cancel request from the client.
- delivery_date: IFA promised a delivery by a date (give the date).
- nothing_more: the client says there is nothing more to do, pauses or ends the work.
- team_promise: an IFA person promises a date, a price, a discount or extra work.
Skip greetings, thanks, status reports, and anything a card title already covers. Skip a message that itself delivers the thing
(a file, a link, "attached", "here is"): that is done, not open.
Copy the quote exactly from one message. Keep the list short. JSON only:
{"items":[{"chat":"C1","type":"demo|proposal|file|agreed|complaint|delivery_date|nothing_more|team_promise",
"quote":"exact words, at most 160 characters","due":"YYYY-MM-DD or null","card":"the matching card title, or null"}]}"""
DROP = re.compile(r"^\W*(ok(ay)?|k|kk|thanks?( you)?( so much)?|thank u|ty|noted|sure|great|perfect|done|yes|no|cool|got it|👍|🙏|👌|😊|🙂)?\W*$", re.I)
PHONE = re.compile(r"\+?\d[\d \-()]{7,}\d")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
# a message that IS the delivery (here is, attached, sent, the link itself) is done, not an open item
DELIVERED = re.compile(r"\b(here is|here are|here'?s|attached|please find|i'?ve (just )?(sent|shared|added|uploaded)|have (sent|shared)|"
                       r"is ready|are ready|sent you|shared (it|the))\b|\[link:|\.(pdf|xlsx|csv|docx|zip|png)\b", re.I)
STOPW = {"the", "a", "an", "to", "for", "and", "of", "on", "in", "with", "by", "is", "be", "we", "i", "you", "it", "this", "that", "will", "please"}

def clean(text):
    return EMAIL.sub("[email]", PHONE.sub("[phone]", mask(text or "")))[:500]

def words(s):
    return {w for w in re.findall(r"[a-z0-9]{3,}", (s or "").lower()) if w not in STOPW}

def call(prompt, log):
    body = json.dumps({"model": MODEL, "temperature": 0, "reasoning_effort": "low", "max_tokens": 2000,
                       "response_format": {"type": "json_object"},
                       "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}]}).encode()
    for attempt in range(5):
        req = urllib.request.Request(URL, data=body, headers={"Authorization": f"Bearer {KEY}", "Content-Type": "application/json",
                                                              "User-Agent": "ifa-collector"})
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                d = json.load(r)
            u = d.get("usage", {})
            log["in"] += u.get("prompt_tokens", 0); log["out"] += u.get("completion_tokens", 0); log["calls"] += 1
            return json.loads(d["choices"][0]["message"]["content"] or "{}")
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 4:
                wait = float(e.headers.get("retry-after") or 30)
                if wait > 300: raise RuntimeError("AI daily limit reached")
                time.sleep(wait + 2); continue
            if e.code == 400 and attempt < 2: continue
            raise
        except (ValueError, KeyError):
            if attempt < 2: continue
            return {}
    return {}

def gather(con, c, since):
    """Confirmed client chats with new messages since the last run: [(platform, key, name, client, new_lines, cards)]."""
    names = team_names(con)
    chats = []
    for plat, key, name, msgs in c.project_and_sales:
        chats.append((plat, key, name, msgs))
    try:
        a = sqlite3.connect(f"file:{AGENT_DB}?mode=ro", uri=True, timeout=30)
        rooms = {r[0]: r[1] or r[2] for r in a.execute("SELECT room_id, contact, name FROM rooms")}
        by = {}
        for room, ts, sender, text, me in a.execute("SELECT room_id, created_at, sender, text, is_own FROM messages WHERE created_at>=? ORDER BY created_at", (since,)):
            if room in c.hiring_rooms: continue
            by.setdefault(room, []).append((t(ts), sender, text, bool(me), False))
        for room, msgs in by.items():
            chats.append(("upwork", room, rooms.get(room, room), msgs))
    except Exception:
        pass
    since_d = t(since)
    out = []
    for plat, key, name, msgs in chats:
        new = [m for m in msgs if m[0] > since_d and m[2] and not DROP.match(m[2]) and re.search(r"[A-Za-z0-9]", m[2])]
        if not new: continue
        lines = [(m[0], f"[{m[0].astimezone(IST).strftime('%d %b %H:%M')}] {(m[1] or ('IFA' if m[3] else 'Client'))[:30]}"
                        f"{' (IFA)' if is_team(m[1], names, m[3], m[4]) else ''}: {clean(m[2])}") for m in new[-40:]]
        client = v1.client_name(name)
        cards = c.cards_for_client(client)
        out.append((plat, key, name, client, lines, cards))
    return out

def run_ai(con, c):
    mode = (c.S.get("ai_mode") or "off").lower()                 # 23 Dec audit (aicats-02): off until Anmol approves the cost
    if mode not in ("preview", "on") or not KEY: return "off"
    last = con.execute("SELECT v FROM state WHERE k='ai_v1_last'").fetchone()
    if last and time.time() - float(last[0]) < 20 * 3600: return "not due"            # once a day
    since = (c.now - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    prev = con.execute("SELECT v FROM state WHERE k='ai_v1_since'").fetchone()
    if prev: since = prev[0]
    chats = gather(con, c, since)
    log = {"calls": 0, "in": 0, "out": 0, "chats": len(chats), "dropped": 0, "items": 0}
    batch, size, label = [], 0, {}
    def flush():
        nonlocal batch, size
        if not batch: return
        prompt = "\n\n".join(b[1] for b in batch)
        res = call(prompt, log)
        for it in res.get("items", []) if isinstance(res, dict) else []:
            if not isinstance(it, dict) or it.get("type") not in TYPES: continue
            ch = label.get(it.get("chat"))
            if not ch: continue
            plat, key, name, client, lines, cards = ch
            q = re.sub(r"\s+", " ", str(it.get("quote") or "")).strip().strip('"')
            hit = next((ln for ln in lines if q and q.lower()[:60] in re.sub(r"\s+", " ", ln[1]).lower()), None)
            if not hit:
                log["dropped"] += 1; continue                         # no such message: never trust an unquoted item
            if it["type"] not in ("complaint", "nothing_more") and DELIVERED.search(q + " " + hit[1]):
                log["dropped"] += 1; continue                         # the message itself is the delivery
            no, what, rl = TYPES[it["type"]]
            iid = hashlib.sha1(f"{plat}|{key}|{it['type']}|{q[:80]}".encode()).hexdigest()[:16]
            con.execute("INSERT OR IGNORE INTO v1_ai_items(id,check_no,type,platform,chat_key,chat,client,quote,quote_time,due,card,role,first_seen) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (iid, no, it["type"], plat, key, name, client, q[:300], iso(hit[0]), it.get("due"), it.get("card"), rl, now_iso()))
            log["items"] += 1
        batch, size = [], 0
        if log["calls"]: time.sleep(65)                             # stay under the free plan's 8,000 tokens a minute
    for i, ch in enumerate(chats, 1):
        plat, key, name, client, lines, cards = ch
        lab = f"C{i}"; label[lab] = ch
        block = f"=== {lab}: {name[:60]} ({plat})\nOpen cards: " + ("; ".join(cards[:25]) or "none") + "\n" + "\n".join(ln[1] for ln in lines)
        if size + len(block) > BATCH_CHARS: flush()
        batch.append((lab, block)); size += len(block)
    flush()
    con.execute("INSERT INTO v1_ai_log(at,mode,calls,tokens_in,tokens_out,chats,items,dropped) VALUES(?,?,?,?,?,?,?,?)",
                (now_iso(), mode, log["calls"], log["in"], log["out"], log["chats"], log["items"], log["dropped"]))
    con.execute("INSERT OR REPLACE INTO state(k,v) VALUES('ai_v1_last',?)", (str(time.time()),))
    con.execute("INSERT OR REPLACE INTO state(k,v) VALUES('ai_v1_since',?)", (now_iso(),))
    return f"{log['calls']} AI calls, {log['in'] + log['out']} tokens, {log['chats']} chats, {log['items']} items, {log['dropped']} dropped (no exact quote)"

def judge(con, c, M, out):
    """Every stored item: closed once a matching card exists (added after the message, or named by the AI); a miss after 24 h
    with no card, again every day (rule 6). Complaints need a card assigned to Anmol. Promised dates: a miss once the date passes."""
    mode = (c.S.get("ai_mode") or "off").lower()
    if mode not in ("preview", "on"): return                       # off: no AI row of any kind
    founder = (c.S.get("role_founder") or "Anmol").lower()
    for r in con.execute("SELECT * FROM v1_ai_items WHERE closed_at IS NULL").fetchall():
        r = dict(r); qt = t(r["quote_time"])
        cards = c.card_rows_for_client(r["client"])
        want = words(r["quote"])
        match = None
        for cd in cards:
            same = r["card"] and (cd["content"] or "").strip().lower() == (r["card"] or "").strip().lower()
            overlap = len(want & words(cd["content"])) / max(1, min(len(want), 6))
            if same or overlap >= 0.5:
                match = cd; break
        if r["type"] == "complaint" and match and founder not in (c.users.get(str(match.get("responsible_uid"))) or "").lower():
            match = None                                                  # must be assigned to Anmol
        if match and r["type"] != "delivery_date":
            con.execute("UPDATE v1_ai_items SET closed_at=?, close_reason=? WHERE id=?", (now_iso(), f"Card: {match['content'][:80]}", r["id"]))
            continue
        if r["type"] == "delivery_date":
            due = (r["due"] or "")[:10]
            if not due or due >= c.today: continue
            since = due + "T23:59:00+05:30"
        else:
            if hrs(c.now, qt) < 24: continue
            since = iso(qt + timedelta(hours=24))
        no, what, rl = TYPES[r["type"]]
        owner = c.S.get("role_founder") if rl == "founder" else c.owner_of(r["chat"], r["chat_key"])
        m = M(no, r["platform"], r["chat"], ("ai", r["id"]), f"{what}", f"Said on {qt.astimezone(IST).strftime('%d %b %H:%M')} IST"
              + (f"; promised for {r['due']}" if r["due"] else "") + ". AI found it; the quote is exact.", owner or c.default_owner, since,
              None, r["quote"], "miss" if mode == "on" else "ai_preview")
        out.append(m)
