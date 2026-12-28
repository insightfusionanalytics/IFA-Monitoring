"""28 Dec: short commands to the monitoring bot, in one team group (Anmol: "so I can see what is happening") or in a private chat. Fixed words, no AI: the bot shows the card and the change, and nothing is
written before the same person taps Yes. Nothing is ever deleted, every change is logged (cmd_log) and "undo" puts it back.
Who can use it: the members of the connected group, and in a private chat only people with a personal link (cmd_people)."""
import hashlib, html, json, re, secrets, sys, urllib.request, uuid
from datetime import date, datetime, timedelta, timezone
from common import db, mask

IST = timezone(timedelta(hours=5, minutes=30))
E = lambda s: html.escape(str(s if s is not None else ""))
SITE = "https://monitoring.insightfusionanalytics.com"
SCHEMA = """CREATE TABLE IF NOT EXISTS cmd_people(tg_id TEXT PRIMARY KEY, name TEXT, at TEXT DEFAULT (datetime('now')));
CREATE TABLE IF NOT EXISTS cmd_invites(code_hash TEXT PRIMARY KEY, name TEXT, expires TEXT);
CREATE TABLE IF NOT EXISTS cmd_pending(token TEXT PRIMARY KEY, tg_id TEXT, action TEXT, at TEXT DEFAULT (datetime('now')));
CREATE TABLE IF NOT EXISTS cmd_log(id INTEGER PRIMARY KEY, at TEXT DEFAULT (datetime('now')), who TEXT, via TEXT, what TEXT, task_id TEXT, before TEXT, after TEXT, undone_at TEXT);
CREATE TABLE IF NOT EXISTS v1_wrong(miss_id TEXT PRIMARY KEY, sig TEXT, cid TEXT, place TEXT, title TEXT, reason TEXT, who TEXT, via TEXT, was TEXT, at TEXT DEFAULT (datetime('now')), undone_at TEXT);"""
HELP = """<b>What you can send</b> (use the number from your own list)
<code>list</code> your open tasks (<code>list 2</code> for the next ones)
<code>W000</code> show one task, client or group
<code>W000 date 5 Jan</code> set the date on the card
<code>T0000 deadline 5 Jan</code> set the deadline (separate from the date)
<code>T0000 assign Chirag</code> change who the card is assigned to
<code>T0000 done</code> complete the card
<code>W000 card Client Name</code> write this chat on that client's CRM card
<code>C000 line Telegram: none; GitHub: none</code> add lines to the card (write the link, or none if there is none)
<code>W000-SA-CR-01 wrong: reason</code> the flag is wrong
<code>undo</code> take back your last change

I always show the change first. Nothing happens before you tap <b>Yes</b>."""
MON = {m: i + 1 for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split())}
DAY = {d: i for i, d in enumerate("mon tue wed thu fri sat sun".split())}


class Say(Exception):
    """A plain answer that ends the command."""


def setup(con): con.executescript(SCHEMA)


# ---------------------------------------------------------------- people
def invite(name, days=7):
    con = db(); setup(con); code = secrets.token_urlsafe(18)
    con.execute("INSERT INTO cmd_invites VALUES(?,?,?)", (hashlib.sha256(code.encode()).hexdigest(), name, (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()))
    con.commit(); con.close(); return code


def join(con, tg_id, code):
    h = hashlib.sha256(code.encode()).hexdigest(); r = con.execute("SELECT name, expires FROM cmd_invites WHERE code_hash=?", (h,)).fetchone()
    if not r or r[1] < datetime.now(timezone.utc).isoformat(): raise Say("This link was already used or is too old. Ask Ajinkya for a new one.")
    me = con.execute("SELECT name FROM cmd_people WHERE tg_id=?", (str(tg_id),)).fetchone()
    if me and me[0] != r[0]: raise Say(f"This link is for {E(r[0])}. You are already connected as {E(me[0])}, so I did not use it. Please send the link to {E(r[0].split()[0])}.")
    con.execute("DELETE FROM cmd_invites WHERE code_hash=?", (h,))          # one person, one time
    con.execute("INSERT OR REPLACE INTO cmd_people(tg_id, name) VALUES(?,?)", (str(tg_id), r[0]))
    raise Say(f"Hello {E(r[0].split()[0])}, you are connected.\n\n" + HELP)


# ---------------------------------------------------------------- Todoist
def todo(path, commands=None):
    import todoist_push as T
    h = {"Authorization": "Bearer " + T.TOKEN}
    if commands is None: return T.call(urllib.request.Request("https://api.todoist.com/api/v1/" + path, headers=h))
    r = T.api([{"type": k, "uuid": str(uuid.uuid4()), "args": a} for k, a in commands])
    bad = [v for v in (r.get("sync_status") or {}).values() if v != "ok"]
    if bad: raise Say("Todoist refused this change: " + E((bad[0] or {}).get("error", bad[0]) if isinstance(bad[0], dict) else bad[0]) + ". Nothing was changed.")
    return r


def card(tid):
    try: t = todo("tasks/" + tid)
    except Exception: raise Say("I could not read this card in Todoist. It may be deleted. Nothing was changed.")
    if t.get("is_deleted"): raise Say("This card was deleted in Todoist.")
    return t


url = lambda tid: f"https://app.todoist.com/app/task/{tid}"
nice = lambda d: datetime.strptime(d[:10], "%Y-%m-%d").strftime("%a %-d %b %Y")


# ---------------------------------------------------------------- reading a command
def parse_date(s, today=None):
    today = today or datetime.now(IST).date(); s = re.sub(r"\s+", " ", s.lower().strip().rstrip("."))
    d = None
    if s in ("today", "tomorrow"): d = today + timedelta(days=s == "tomorrow")
    elif m := re.fullmatch(r"in (\d{1,3}) (day|week)s?", s): d = today + timedelta(days=int(m[1]) * (7 if m[2] == "week" else 1))
    elif m := re.fullmatch(r"(?:next )?(mon|tue|wed|thu|fri|sat|sun)[a-z]*", s): d = today + timedelta(days=(DAY[m[1]] - today.weekday() - 1) % 7 + 1)
    else:
        try:
            if m := re.fullmatch(r"(\d{4})-(\d\d?)-(\d\d?)", s): d = date(int(m[1]), int(m[2]), int(m[3]))
            elif m := re.fullmatch(r"(\d{1,2})(?:st|nd|rd|th)? ([a-z]{3})[a-z]*(?:,? (\d{4}))?", s) or re.fullmatch(r"([a-z]{3})[a-z]* (\d{1,2})(?:st|nd|rd|th)?(?:,? (\d{4}))?", s):
                a, b = (m[1], m[2]) if m[1].isdigit() else (m[2], m[1])
                d = date(int(m[3]) if m[3] else today.year, MON[b], int(a))
                if not m[3] and d < today: d = date(today.year + 1, d.month, d.day)
        except (ValueError, KeyError): d = None
    if not d: raise Say(f"I did not understand the date “{E(s)}”. Write it like <code>5 Jan</code>, <code>tomorrow</code> or <code>Friday</code>.")
    if d < today: raise Say(f"{d:%-d %b %Y} is already past. Nothing was changed.")
    return d.isoformat()


def find(con, num):
    m = re.fullmatch(r"([WGUCPTM])0*(\d{1,5})", num.upper())
    r = m and con.execute("SELECT * FROM numbers WHERE kind=? AND no=?", (m[1], int(m[2]))).fetchone()
    if not r: raise Say(f"There is no <b>{E(num.upper())}</b>. The number is on the card, in the Excel and on the dashboard.")
    r = dict(r); import numbering
    r["num"] = numbering.show(r["kind"], r["no"])
    r["task"] = r["key"] if r["kind"] == "T" else r.get("card_id") or (r["key"] if r["kind"] == "C" and not r["key"].startswith("name:") else None)
    return r


def flags(con, num):
    import app
    out = [dict(m) for m in con.execute("SELECT * FROM v1_misses WHERE closed_at IS NULL AND num=? AND COALESCE(kind,'miss') IN ('miss','cleanup') AND check_no!=23 ORDER BY check_no, nth", (num,))]
    for m in out: m["cid"] = app.cid(m)
    return out


def need_task(p):
    if not p["task"]: raise Say(f"<b>{p['num']}</b> {E(p['name'])} has no CRM card yet.\nIf the client has one, send <code>{p['num']} card Client Name</code>.")
    return card(p["task"])


def fix(m, num):
    """What to send for this kind of flag."""
    no, t = m["check_no"], (m["title"] or "").lower()
    if no in (4, 18, 22) or (no == 14 and "no crm card" in t): return f"{num} card Client Name"
    if no in (31, 1400) and "deadline" in t.split(":")[0]: return f"{num} deadline 5 Jan"
    if no in (14, 16, 31, 1400): return f"{num} date 5 Jan"
    if no == 15: return f"{num} line WhatsApp: none"
    if no == 17: return f"{num} line " + "; ".join(x.strip() + ": none" for x in re.sub(r"^.*?: ", "", m["title"]).split(","))
    if no == 32: return f"{num} assign Name"
    return None


def show(con, p):
    out = [f"<b>{p['num']}</b> {E(p['name'])}"]
    if p["task"]:
        t = card(p["task"]); who = con.execute("SELECT name FROM td_users WHERE id=?", (str(t.get("responsible_uid")),)).fetchone()
        out[0] = f"<b>{p['num']}</b> {E(p['name'] or t['content'])}"
        out.append(f"Card: <a href=\"{url(t['id'])}\">{E(t['content'])}</a>{' (completed)' if t.get('checked') else ''}\nDate: {nice(t['due']['date']) if t.get('due') else 'none'} · Assigned to: {E(who[0]) if who else 'nobody'}")
    elif p["kind"] != "T": out.append("Card: none found in the CRM")
    fl = flags(con, p["num"])
    out.append(f"\n<b>{len(fl)} open {'flag' if len(fl) == 1 else 'flags'}</b>" if fl else "\nNo open flags.")
    for m in fl[:8]:
        out.append(f"• <b>{m['cid']}</b> {E(m['title'])}" + (f"\n   to fix: <code>{E(fix(m, p['num']))}</code>" if fix(m, p["num"]) else ""))
    if fl: out.append(f"\nWrong flag? <code>{fl[0]['cid']} wrong: reason</code>")
    return "\n".join(out)


def my_list(con, name, page):
    import app
    d = app.v1_data(); rows, *_ = app.nd_numbers(d); app.set_persons(rows)
    first = name.split()[0].lower(); mine = {}
    for m in rows:
        if (m.get("person") or "").lower().split(" ")[0] == first: mine.setdefault(m.get("num") or m["id"], []).append(m)
    items = sorted(mine.items(), key=lambda kv: min(x["since"] or "" for x in kv[1])); n = 10; pages = max(1, -(-len(items) // n))
    if not items: return f"No open tasks for {E(name)}."
    page = max(1, min(page, pages)); out = [f"<b>{len(items)} open tasks for {E(name)}</b> (oldest first, page {page} of {pages})\n"]
    for num, ms in items[(page - 1) * n: page * n]:
        a = ms[0]; what, _, rest = a["title"].partition(": ")                 # a Todoist title is "Past its due date 2026-12-17: name of the card"
        on_card = a["platform"] == "todoist" and rest
        nm = re.sub(r"\*\*|__", "", rest if on_card else a["place"]); why = (what if on_card else a["title"]) if len(ms) == 1 else f"{len(ms)} misses"
        why = re.sub(r"\d{4}-\d\d-\d\d", lambda d: datetime.strptime(d[0], "%Y-%m-%d").strftime("%-d %b"), why)
        out.append(f"<b>{E(num)}</b> {E(nm if len(nm) <= 90 else nm[:89].rstrip() + '…')}\n   {E(why[:110])}")
    return "\n".join(out) + "\n\nSend a number to open it" + (f", or <code>list {page + 1}</code> for more." if page < pages else ".")


def crm_card(con, words):
    pid = con.execute("SELECT id FROM td_projects WHERE name='CRM Workflow' AND is_deleted=0").fetchone()[0]
    rows = con.execute("SELECT id, content FROM td_items WHERE project_id=? AND checked=0 AND is_deleted=0 AND parent_id IS NULL AND content NOT LIKE '*%'", (pid,)).fetchall()
    w = words.lower().split(); hit = [r for r in rows if r[1].strip().lower() == words.lower().strip()] or [r for r in rows if all(re.search(rf"\b{re.escape(x)}", r[1].lower()) for x in w)]
    if not hit: raise Say(f"No open CRM card has the name “{E(words)}”. Nothing was changed.")
    if len(hit) > 1: raise Say("More than one card fits. Write the full name:\n" + "\n".join("• " + E(r[1]) for r in hit[:8]))
    return hit[0][0]


def with_line(desc, line):
    """Add “Label: value”; a “Label — MISSING” line is replaced, anything else on the card stays as it is."""
    lab = line.split(":")[0].strip(); rows = (desc or "").split("\n")
    if any(re.sub(r"\s+", " ", x).strip().lower() == re.sub(r"\s+", " ", line).strip().lower() for x in rows): raise Say("This line is already on the card. Nothing was changed.")
    for i, x in enumerate(rows):
        if re.fullmatch(rf"\W*{re.escape(lab)}\s*[:\u2013\u2014-]*\s*missing\W*", x, re.I): rows[i] = line; return "\n".join(rows)
    at = max([i for i, x in enumerate(rows) if re.match(rf"\W*{re.escape(lab)}\s*:", x, re.I)], default=-1)
    if at < 0: return ((desc or "").rstrip("\n") + "\n" + line).lstrip("\n")
    rows.insert(at + 1, line); return "\n".join(rows).rstrip("\n")


def plan(con, name, text):
    """Read one command. Returns the action to confirm; answers that need no confirmation leave through Say."""
    s = re.sub(r"\s+", " ", re.sub(r"@\w+bot\b", "", text or "", flags=re.I)).strip().lstrip("/"); low = s.lower()
    if low in ("", "help", "start", "hi", "hello"): raise Say(HELP)
    if m := re.fullmatch(r"(?:my )?(?:list|tasks)(?: (\d+))?", low): raise Say(my_list(con, name, int(m[1] or 1)))
    if low == "undo":
        r = con.execute("SELECT * FROM cmd_log WHERE who=? AND undone_at IS NULL ORDER BY id DESC LIMIT 1", (name,)).fetchone()
        if not r: raise Say("There is nothing to undo.")
        return {"do": "undo", "log": r["id"], "text": f"Take back: {r['what']}"}
    m = re.match(r"([WGUCPTM]\d{1,5})((?:-[A-Z0-9]+)+(?:/\d+)?)?\b[\s:,]*(.*)$", s, re.I)
    if not m: raise Say("I did not understand that.\n\n" + HELP)
    p = find(con, m[1]); full = (p["num"] + m[2].upper()) if m[2] else None; rest = m[3].strip(); word = (rest.split(" ")[0] if rest else "").lower().rstrip(":"); arg = rest[len(rest.split(" ")[0]):].strip(" :") if rest else ""
    head = f"<b>{p['num']}</b> {E(p['name'])}"
    if not rest: raise Say(show(con, p))
    if word == "wrong":
        fl = flags(con, p["num"]); hit = [x for x in fl if x["cid"] == full] if full else fl
        if not fl: raise Say(f"{head} has no open flags.")
        if len(hit) != 1: raise Say(("That flag is not open. " if full else "Which flag is wrong? ") + "Send one of these:\n" + "\n".join(f"<code>{x['cid']} wrong: reason</code>\n   {E(x['title'])}" for x in fl[:8]))
        if len(arg) < 3: raise Say(f"Please add the reason: <code>{hit[0]['cid']} wrong: the card exists</code>")
        return {"do": "wrong", "miss": hit[0]["id"], "reason": arg[:300], "text": f"Mark as a wrong flag:\n<b>{hit[0]['cid']}</b> {E(hit[0]['title'])}\n{E(hit[0]['place'])}\nReason: {E(arg[:300])}"}
    if word in ("date", "due"):
        d = parse_date(arg); t = need_task(p); old = t.get("due")
        warn = ""
        if old and old["date"][:10] < datetime.now(IST).date().isoformat() and p["kind"] == "T": warn = "\n⚠️ This card is already late. Moving the date is itself flagged to Anmol (rule PM-TD-02)."
        if old and old["date"][:10] == d: raise Say("The card already has this date.")
        dl = (t.get("deadline") or {}).get("date")
        if dl and dl[:10] < d: warn += f"\n⚠️ The card also has a deadline, {nice(dl)}. If that moves too, send <code>{p['num']} deadline {datetime.strptime(d, '%Y-%m-%d'):%-d %b}</code> after this."
        due = {"date": d, **({"string": old["string"], "is_recurring": True, "lang": old.get("lang") or "en"} if old and old.get("is_recurring") else {})}
        return {"do": "set", "task": t["id"], "was": {"due": old}, "new": {"due": due}, "text": f"{head}\nCard: {E(t['content'])}\nDate: {nice(old['date']) if old else 'none'} → <b>{nice(d)}</b>{warn}"}
    if word == "deadline":
        d = parse_date(arg); t = need_task(p); old = t.get("deadline")
        if old and old["date"][:10] == d: raise Say("The card already has this deadline.")
        return {"do": "set", "task": t["id"], "was": {"deadline": old}, "new": {"deadline": {"date": d, "lang": "en"}}, "text": f"{head}\nCard: {E(t['content'])}\nDeadline: {nice(old['date']) if old else 'none'} → <b>{nice(d)}</b>"}
    if word == "assign":
        us = [r for r in con.execute("SELECT id, name FROM td_users") if arg and arg.lower().split()[0] in (r[1] or "").lower()]
        if len(us) != 1: raise Say(f"I found {'no one' if not us else 'more than one person'} called “{E(arg)}”" + (": " + ", ".join(E(u[1]) for u in us[:6]) if us else "") + ".")
        t = need_task(p); ok = {str(x["id"]) for x in todo(f"projects/{t['project_id']}/collaborators").get("results", [])}
        if ok and str(us[0][0]) not in ok: raise Say(f"{E(us[0][1])} is not a member of this Todoist project, so the card can not be assigned. Add the person to the project first.")
        old = t.get("responsible_uid"); was = con.execute("SELECT name FROM td_users WHERE id=?", (str(old),)).fetchone()
        return {"do": "set", "task": t["id"], "was": {"responsible_uid": old}, "new": {"responsible_uid": us[0][0]}, "text": f"{head}\nCard: {E(t['content'])}\nAssigned to: {E(was[0]) if was else 'nobody'} → <b>{E(us[0][1])}</b>"}
    if word in ("done", "complete"):
        t = need_task(p)
        if p["kind"] != "T": raise Say("This is a client. A client's CRM card is not completed from here; move it to the right column in Todoist.")
        if t.get("checked"): raise Say("This card is already completed.")
        return {"do": "done", "task": t["id"], "was": {"due": t.get("due")}, "text": f"{head}\nComplete this card: <b>{E(t['content'])}</b>" + ("\nIt repeats, so it moves to its next date." if (t.get("due") or {}).get("is_recurring") else "")}
    if word in ("line", "card"):
        if word == "card":
            if p["kind"] not in "WU": raise Say("“card” is for a WhatsApp chat (W) or an Upwork room (U).")
            if not arg: raise Say(f"Write the client's name: <code>{p['num']} card Client Name</code>")
            t = card(crm_card(con, arg)); line = f"WhatsApp: {p['name']}" if p["kind"] == "W" else f"Room: https://www.upwork.com/ab/messages/rooms/{p['key']}"
        else:
            if not all(re.match(r"[A-Za-z][A-Za-z ]{1,30}:\s*\S", x.strip()) for x in arg.split(";")): raise Say(f"Write it like <code>{p['num']} line Telegram: none</code>, with ; between two lines")
            t = need_task(p); line = "\n".join(x.strip() for x in arg[:500].split(";"))
        old = desc = t.get("description") or ""
        for x in line.split("\n"): desc = with_line(desc, x)
        return {"do": "set", "task": t["id"], "was": {"description": old}, "new": {"description": desc}, "num": p["num"] if word == "card" else None,
                "text": f"{head}\nWrite on the card <b>{E(t['content'])}</b>:\n<b>{E(line)}</b>"}
    raise Say(f"I do not know “{E(word)}”.\n\n" + HELP)


# ---------------------------------------------------------------- doing it
def local(con, tid, new):
    """The dashboard's copy of the card, so the next check run does not have to wait for the Todoist read."""
    if "due" in new: con.execute("UPDATE td_items SET due_date=? WHERE id=?", ((new["due"] or {}).get("date"), tid))
    if "deadline" in new: con.execute("UPDATE td_items SET deadline=? WHERE id=?", ((new["deadline"] or {}).get("date"), tid))
    if "responsible_uid" in new: con.execute("UPDATE td_items SET responsible_uid=? WHERE id=?", (new["responsible_uid"], tid))
    if "description" in new: con.execute("UPDATE td_items SET description=? WHERE id=?", (mask(new["description"]), tid))


def log(con, who, via, a, before, after):
    con.execute("INSERT INTO cmd_log(who, via, what, task_id, before, after) VALUES(?,?,?,?,?,?)", (who, via, a["text"], a.get("task") or a.get("miss"), json.dumps(before), json.dumps(after)))
    con.execute("INSERT INTO audit(username, action, detail) VALUES(?,?,?)", (who, f"{via} command", mask(re.sub(r"<[^>]+>", "", a["text"]))[:400]))


sig = lambda title: re.sub(r"\d+", "#", title or "")


def mark_wrong(con, miss_id, who, reason, via):
    import app
    setup(con); m = con.execute("SELECT * FROM v1_misses WHERE id=? AND closed_at IS NULL", (miss_id,)).fetchone()
    if not m or (m["kind"] or "miss") not in ("miss", "cleanup"): raise Say("This flag is not open any more.")
    m = dict(m); con.execute("INSERT OR REPLACE INTO v1_wrong(miss_id, sig, cid, place, title, reason, who, via, was) VALUES(?,?,?,?,?,?,?,?,?)", (m["id"], sig(m["title"]), app.cid(m), m["place"], m["title"], reason, who, via, m["kind"] or "miss"))
    con.execute("UPDATE v1_misses SET kind='wrong' WHERE id=?", (m["id"],)); con.execute("UPDATE v1_place_log SET result='wrong flag' WHERE miss_id=?", (m["id"],))
    return m


def unmark(con, miss_id):
    r = con.execute("SELECT was FROM v1_wrong WHERE miss_id=? AND undone_at IS NULL", (miss_id,)).fetchone()
    if not r: raise Say("This was already taken back.")
    con.execute("UPDATE v1_wrong SET undone_at=datetime('now') WHERE miss_id=?", (miss_id,)); con.execute("UPDATE v1_misses SET kind=? WHERE id=? AND kind='wrong'", (r[0], miss_id))
    con.execute("UPDATE v1_place_log SET result=? WHERE miss_id=? AND result='wrong flag'", ("old" if r[0] == "cleanup" else "not done", miss_id))


def apply_wrong(con, out, plog):
    """In every check run: a flag a person marked as wrong stays off, as long as it is the same finding. A different problem on the same place counts again."""
    setup(con); w = {r[0]: r[1] for r in con.execute("SELECT miss_id, sig FROM v1_wrong WHERE undone_at IS NULL")}
    off = {x["id"] for x in out if x["id"] in w and w[x["id"]] == sig(x["title"]) and x["kind"] in ("miss", "cleanup")}
    for x in out:
        if x["id"] in off: x["kind"] = "wrong"
    for p in plog:
        if p[7] in off: p[4] = "wrong flag"


def do(con, who, a):
    k = a["do"]
    if k == "wrong":
        mark_wrong(con, a["miss"], who, a["reason"], "telegram"); log(con, who, "telegram", a, {"wrong": False}, {"wrong": True})
        return "Marked as a wrong flag. It leaves the dashboard now and Todoist within 5 minutes."
    if k == "undo":
        r = con.execute("SELECT * FROM cmd_log WHERE id=? AND undone_at IS NULL", (a["log"],)).fetchone()
        if not r: raise Say("This was already taken back.")
        b, n = json.loads(r["before"]), json.loads(r["after"])
        if "wrong" in b: unmark(con, r["task_id"])
        else:
            t = card(r["task_id"])
            if "done" in n:
                if t.get("checked"): todo("", [("item_uncomplete", {"id": t["id"]})])
                if b.get("due"): todo("", [("item_update", {"id": t["id"], "due": b["due"]})])
            else:
                f = next(iter(n)); now_ = t.get(f)
                if (f in ("due", "deadline") and (now_ or {}).get("date") != n[f]["date"]) or (f not in ("due", "deadline") and (now_ or "") != (n[f] or "")): raise Say("Someone changed this card after you, so I did not touch it. Please correct it in Todoist.")
                todo("", [("item_update", {"id": t["id"], **b})]); local(con, t["id"], b)
        con.execute("UPDATE cmd_log SET undone_at=datetime('now') WHERE id=?", (a["log"],)); return "Taken back."
    if k == "done":
        todo("", [("item_close", {"id": a["task"]})]); log(con, who, "telegram", a, a["was"], {"done": True})
    else:
        f = next(iter(a["new"])); t = card(a["task"])
        if (t.get(f) or None) != (a["was"][f] or None): raise Say("The card changed in the meantime, so I did nothing. Please send the command again.")
        todo("", [("item_update", {"id": a["task"], **a["new"]})]); local(con, a["task"], a["new"]); log(con, who, "telegram", a, a["was"], a["new"])
        if a.get("num"): con.execute("UPDATE numbers SET card_id=? WHERE kind=? AND no=?", (a["task"], a["num"][0], int(a["num"][1:])))
    return f"Done. <a href=\"{url(a['task'])}\">Open the card</a>\nThe flag closes at the next check, within 30 minutes. Send <code>undo</code> to take it back."


# ---------------------------------------------------------------- the team group
WORDS = r"date|due|deadline|assign|done|complete|line|card|wrong"

def is_command(text):
    """In a group people also just talk: the bot answers only a message that is clearly a command."""
    s = re.sub(r"\s+", " ", re.sub(r"@\w+bot\b", "", text or "", flags=re.I)).strip().lstrip("/")
    return bool(re.fullmatch(r"(?:my )?(?:list|tasks)(?: \d+)?|undo|help|connect", s, re.I) or re.fullmatch(r"[WGUCPTM]\d{2,5}(?:(?:-[A-Z0-9]+)+(?:/\d+)?)?(?:[\s:,]+(?:" + WORDS + r")\b.*)?", s, re.I))


def group(con):
    r = con.execute("SELECT v FROM state WHERE k='cmd_group'").fetchone(); return r[0] if r else None


def team_name(con, user):
    """The name for the log and for "list": from the personal link, else the team member with this first name, else the Telegram name."""
    import app
    r = con.execute("SELECT name FROM cmd_people WHERE tg_id=?", (str(user["id"]),)).fetchone()
    if r: return r[0]
    full = " ".join(x for x in (user.get("first_name"), user.get("last_name")) if x) or user.get("username") or str(user["id"])
    hit = [n for n in app.TEAM_NAMES if n.split()[0].lower() == full.lower().split()[0]]
    return hit[0] if len(hit) == 1 else full


def connect(con, chat, user):
    """/connect in a group makes it the command group. Only Ajinkya or Anmol, known by their personal link, and never in a client group."""
    r = con.execute("SELECT name FROM cmd_people WHERE tg_id=?", (str(user["id"]),)).fetchone()
    if not r or r[0] not in ("Ajinkya Dhumal", "Anmol Pathak"): return "Only Ajinkya or Anmol can connect a group."
    if re.search(r"\bclient\b", chat.get("title") or "", re.I): return "This looks like a client group, so I did not connect it. Please use a group with only the IFA team."
    con.execute("INSERT OR REPLACE INTO state(k,v) VALUES('cmd_group',?)", (str(chat["id"]),))
    con.execute("INSERT INTO audit(username, action, detail) VALUES(?,?,?)", (r[0], "telegram command group", chat.get("title") or ""))
    return "✅ This group is connected. Everyone in this group can now send commands here, and everyone sees each change.\n\n" + HELP


def pending_for(tok):
    con = db(); setup(con); r = con.execute("SELECT tg_id FROM cmd_pending WHERE token=?", (tok,)).fetchone(); con.close(); return r[0] if r else None


def message(tg_id, text, name=None):
    """One message -> (answer, token for the Yes / No buttons or None). name: only for a member of the connected group."""
    con = db(); setup(con)
    try:
        if not name and (m := re.fullmatch(r"/start ([\w-]{20,})", (text or "").strip())): join(con, tg_id, m[1])
        p = con.execute("SELECT name FROM cmd_people WHERE tg_id=?", (str(tg_id),)).fetchone()
        if name: p = (name,)
        if not p: return "This bot is only for the IFA team. Ask Ajinkya for your personal link.", None
        a = plan(con, p[0], text); a["who"] = name; tok = secrets.token_urlsafe(12)
        con.execute("DELETE FROM cmd_pending WHERE tg_id=? OR at < datetime('now','-15 minutes')", (str(tg_id),))
        con.execute("INSERT INTO cmd_pending(token, tg_id, action) VALUES(?,?,?)", (tok, str(tg_id), json.dumps(a)))
        return a["text"] + "\n\nDo this?", tok
    except Say as s: return str(s), None
    finally: con.commit(); con.close()


def answer(tg_id, tok, yes):
    """The tap on Yes or No. A token works once, for the person who asked, for 15 minutes."""
    con = db(); setup(con)
    try:
        r = con.execute("SELECT action FROM cmd_pending WHERE token=? AND tg_id=? AND at >= datetime('now','-15 minutes')", (tok, str(tg_id))).fetchone()
        p = con.execute("SELECT name FROM cmd_people WHERE tg_id=?", (str(tg_id),)).fetchone()
        con.execute("DELETE FROM cmd_pending WHERE token=? AND tg_id=?", (tok, str(tg_id))); con.commit()
        a = json.loads(r[0]) if r else {}
        if a.get("who"): p = (a["who"],)
        if not r or not p: return "This question is no longer open. Please send the command again."
        if not yes: return "OK, nothing was changed."
        return a["text"] + "\n\n✅ " + do(con, p[0], a)
    except Say as s: return str(s)
    finally: con.commit(); con.close()


if __name__ == "__main__":
    if sys.argv[1:2] == ["invite"]:
        for n in sys.argv[2:]: print(f"{n}: https://t.me/ifa_monitoring_bot?start={invite(n)}")
    elif sys.argv[1:2] == ["remove"]:
        con = db(); setup(con); print("removed", con.execute("DELETE FROM cmd_people WHERE name=?", (" ".join(sys.argv[2:]),)).rowcount); con.commit()
