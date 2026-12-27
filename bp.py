"""Group A: Monitoring Blueprint checks that plain rules can do with what we already read (Todoist, WhatsApp, Telegram,
Upwork, and the monitor itself). Read only. Each check carries the blueprint's checklist number: check_no = 1000 + number.
Whose miss uses the blueprint's roles; the settings page maps each role to a person (rule 43)."""
import json, re, sqlite3
from datetime import datetime, timedelta, timezone
from common import MONITOR_START
from rules import t, iso, hrs, is_team, no_reply_needed, AGENT_DB, IST

BP = 1000
CHECKS = {   # blueprint checklist number: (area, the miss, role whose miss)
    395: ("Todoist tasks", "An open card was deleted before it was done", "pm"),
    402: ("Todoist tasks", "A card has waited for input for over 2 days", "founder"),
    401: ("Todoist tasks", "A person has more cards due today than they can finish", "pm"),
    400: ("Todoist tasks", "A card's due date is after its deadline", "pm"),
    346: ("CRM", "An active client in the CRM has no project board in Todoist", "pm"),
    34: ("Client chats", "A client asked for a meeting and no link was sent within 2 days", "owner"),
    371: ("Team", "A team member was silent all working day with no leave notice", "pm"),
    44: ("Hiring", "An applicant's question in a hiring group got no answer", "hiring"),
    139: ("Hiring", "An Upwork applicant's message got no reply", "hiring"),
    111: ("Upwork", "A client asked to move off Upwork or pay outside it", "founder"),
    114: ("Upwork", "Our message named another app, an email or a phone number", "founder"),
    439: ("Monitor", "A place was read only partly", "tech"),
    440: ("Monitor", "A new chat or group is in use but not sorted for a week", "tech"),
    448: ("Monitor", "Misses open for over 2 days with no action", "pm"),
    449: ("Monitor", "A check setting was changed with no name or reason", "founder"),
}
ROLE_SETTINGS = {
    "role_founder": ("Anmol", "Who acts as Founder in blueprint checks"),
    "role_pm": ("Temi", "Who acts as PM in blueprint checks"),
    "role_hiring": ("Temi", "Who acts as hiring owner in blueprint checks"),
    "role_tech": ("Ajinkya", "Who acts as tech owner in blueprint checks"),
    "team_watch": ("Temi, Mohanapriya, Sambhavi, Chirag, Ajinkya", "Team members checked for a silent working day (comma separated)"),
    "max_cards_today": ("8", "Most cards one person can finish in a day (blueprint 401)"),
    "wait_days": ("2", "Days a card may wait for input (402)"),
}
LABEL = lambda no: f"BP {no - BP}"
LINKY = re.compile(r"https?://|\[link:|\.(pdf|xlsx|csv|docx|png|jpg|zip)\b|\]\(|attached|loom\.com|github\.com|drive\.google", re.I)
MEETING_ASK = re.compile(r"\b(call|meeting|meet|zoom|catch ?up|connect|discuss (this|it) (live|on a call)|a quick chat)\b", re.I)
MEETING_LINK = re.compile(r"zoom\.us|meet\.google|calendly|teams\.microsoft|\[link: (us\d+web\.)?zoom|whereby|cal\.com", re.I)
OFF_PLATFORM = re.compile(r"\b(whats ?app|telegram|skype|signal|discord|my (e-?mail|email id|number|phone)|e-?mail me|call me (on|at)|"
                          r"pay (you )?(directly|outside)|outside (of )?upwork|off upwork|paypal|wise\.com|bank transfer|direct payment)\b", re.I)
OURS_OFF = re.compile(r"\b(whats ?app|telegram|skype|discord|\+\d[\d ]{7,}|[\w.]+@[\w-]+\.\w+|\[email\]|\[phone\])", re.I)
LEAVE = re.compile(r"\b(on leave|leave today|day off|off today|sick|unwell|not (available|well)|holiday|half day|out today)\b", re.I)

def link(i): return f"https://app.todoist.com/app/task/{i}"
def fmt(d): return d.astimezone(IST).strftime("%d %b %H:%M")

def run(con, c, M, out, counted, names):
    S = c.S
    role = {k[5:]: S.get(k) or v for k, (v, _) in ROLE_SETTINGS.items() if k.startswith("role_")}
    role["owner"] = None
    wait_days = float(S.get("wait_days") or 2)
    pids = list(c.boards.values()); pname = {v: k for k, v in c.boards.items()}
    ph = ",".join("?" * len(pids))
    import v1
    items = v1.load_items(con, f"project_id IN ({ph})", pids)
    sections = {r[0]: (r[1] or "") for r in con.execute(f"SELECT id, name FROM td_sections WHERE project_id IN ({ph})", pids)}
    acts = [dict(r) for r in con.execute(f"SELECT * FROM td_activity WHERE project_id IN ({ph}) AND event_date>=? ORDER BY event_date",
                                         pids + [MONITOR_START])]
    who = lambda uid: c.users.get(str(uid)) or str(uid)
    crm = c.boards.get("CRM Workflow")

    def add(no, plat, place, key, title, detail, owner_role=None, owner=None, since=None, link_=None, evidence="", kind="miss"):
        if owner:
            o = owner if getattr(owner, "why", None) else v1.Own(owner, "Named by the source (the card's assignee or the person who did it)")
        else:
            rk = owner_role or CHECKS[no][2]
            o = (v1.Own(role[rk], f"Role “{rk}” in the V1 settings is {role[rk]}") if role.get(rk) else
                 v1.Own(v1.NO_OWNER, "The source names no one, so no one is named"))
        out.append(M(BP + no, plat, place, key, title, detail, o, since or MONITOR_START + "T00:00:00Z", link_, evidence, kind))
    # events (ticks, deletions, date moves) are judged from switch-on; earlier ones are history, not misses
    since_on = (datetime.fromisoformat(c.switch_on).replace(tzinfo=IST)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")

    done = [a for a in acts if a["event_type"] == "completed"]
    completed_at = {(a["item_id"], a["event_date"][:16]) for a in done}
    # 397 and 402: waiting in a finished / waiting-for-input section
    def entered(it):
        mv = [r[0] for r in con.execute("SELECT event_date, extra FROM td_activity WHERE item_id=? AND event_type='moved' ORDER BY event_date DESC",
                                        (it["id"],)) if json.loads(r[1] or "{}").get("section_id") == it["section_id"]]
        return (t(mv[0]), True) if mv else (t(it["updated_at"] or it["added_at"]), False)
    n402 = 0
    for it in items.values():
        if it["checked"] or it["is_deleted"]: continue
        sname = sections.get(it["section_id"], "").lower()
        no = 402 if re.search(r"waiting for input", sname) else None
        if not no or it["project_id"] == crm: continue
        n402 += 1
        since, exact = entered(it)
        if not since or hrs(c.now, since) < wait_days * 24: continue
        old = since.astimezone(IST).strftime("%Y-%m-%d") < c.switch_on
        add(no, "todoist", pname.get(it["project_id"], ""), (it["id"], it["section_id"]),
            f"{'Waiting for input'} for {int(hrs(c.now, since) // 24)} days: {it['content']}",
            f"In “{sections.get(it['section_id'])}” since {fmt(since)} IST" + ("" if exact else " (at least)"),
            owner=v1.Own(who(it["responsible_uid"]), "Assignee of the Todoist card") if it["responsible_uid"] else None, since=iso(since), link_=link(it["id"]),
            kind="cleanup" if old else "miss")
    counted[BP + 402] = (n402, f"{n402} open cards in a Waiting for input section")
    # 395: open card deleted with no tick
    dels = [a for a in acts if a["event_type"] == "deleted" and a["event_date"] >= since_on]
    for a in dels:
        x = json.loads(a["extra"] or "{}")
        if (a["item_id"], a["event_date"][:16]) in completed_at or any(d["item_id"] == a["item_id"] for d in done): continue
        when = t(a["event_date"])
        add(395, "todoist", pname.get(a["project_id"], ""), (a["id"],), f"Card deleted before it was done: {x.get('content') or '?'}",
            f"Deleted by {who(a['initiator'])} on {fmt(when)} IST with no tick", owner=v1.Own(who(a["initiator"]), "Deleted the card (Todoist activity log)"), since=iso(when))
        out[-1]["item"] = a["item_id"]                 # the deleted card itself, so every line has its own ID
    counted[BP + 395] = (len(dels), f"{len(dels)} cards deleted since switch-on on the checked boards")
    # 401: too many cards due today for one person
    today = c.today; per = {}
    for it in items.values():
        if it["checked"] or it["is_deleted"] or not it["responsible_uid"] or (it["due_date"] or "")[:10] != today: continue
        per.setdefault(who(it["responsible_uid"]), []).append(it)
    try: cap = int(float(S.get("max_cards_today") or 8))
    except ValueError: cap = 8                                  # a typo in the setting must not stop every check
    for person, its in per.items():
        if len(its) <= cap: continue
        add(401, "todoist", "All checked boards", (person, today), f"{person} has {len(its)} cards due today (limit {cap})",
            "Spread them, or move some with a reason: " + "; ".join((i["content"] or "")[:40] for i in its[:6]), since=today + "T00:00:00+05:30")
    counted[BP + 401] = (len(per), f"{len(per)} people with cards due today")
    # 400: due date later than the card's own deadline
    both = [it for it in items.values() if not it["checked"] and not it["is_deleted"] and it["due_date"] and it.get("deadline")]
    for it in both:
        if it["due_date"][:10] <= it["deadline"][:10]: continue
        add(400, "todoist", pname.get(it["project_id"], ""), (it["id"], it["due_date"], it["deadline"]),
            f"Due {it['due_date'][:10]}, after its deadline {it['deadline'][:10]}: {it['content']}", "The card is dated after the client's deadline",
            owner=v1.Own(who(it["responsible_uid"]), "Assignee of the Todoist card") if it["responsible_uid"] else None, since=it["deadline"][:10] + "T00:00:00+05:30", link_=link(it["id"]))
    counted[BP + 400] = (len(both), f"{len(both)} open cards with both a due date and a deadline")
    # 346: active client in the CRM with no project board
    active = [r for r in c.cards if r["stage"] == "active"]
    for r in active:
        if r["key"] in c.client_boards_lower: continue
        add(346, "crm", r["content"], (r["id"],), "Active client has no project board in Todoist",
            f"CRM stage {r['section']}; no client board linked to “{r['key']}”", since=r["added_at"], link_=link(r["id"]))
    counted[BP + 346] = (len(active), f"{len(active)} CRM cards in Active delivery")
    # 34: meeting asked for by the client, no meeting link from us within 2 days
    chats = c.project_and_sales
    for plat, key, name, msgs in chats:
        for i, m in enumerate(msgs):
            if is_team(m[1], names, m[3], m[4]) or not MEETING_ASK.search(m[2] or "") or "?" not in (m[2] or "") and not re.search(r"\b(can|could|shall|let'?s)\b", m[2] or "", re.I):
                continue
            if hrs(c.now, m[0]) < 48: continue
            later = [x for x in msgs[i + 1:] if is_team(x[1], names, x[3], x[4]) and (x[0] - m[0]).total_seconds() <= 48 * 3600]
            if any(MEETING_LINK.search(x[2] or "") for x in later): continue
            if any(MEETING_LINK.search(x[2] or "") for x in msgs[i + 1:]): continue     # booked, just late: not a miss now
            c.plog(plat, key, name, BP + 34, {"title": "Meeting asked for, no link in 2 days", "detail": f"asked {fmt(m[0])} IST"}, "")
            add(34, plat, name, (key, iso(m[0])), "Meeting asked for, no link sent in 2 days", f"{m[1] or 'Client'} asked on {fmt(m[0])} IST",
                owner=c.owner_of(name, key), since=iso(m[0]), evidence=m[2])
            break
    flagged34 = {o["place"] for o in out if o["check_no"] == BP + 34}
    for plat, key, name, msgs in chats:
        if name not in flagged34: c.plog(plat, key, name, BP + 34, None, "No meeting request left without a link")
    counted[BP + 34] = (len(chats), f"{len(chats)} client chats read for meeting requests")
    # 371: team member silent all working day (Mon to Fri), no leave notice
    watch = [w.strip() for w in (S.get("team_watch") or "").split(",") if w.strip()]
    days = []
    d = c.now.astimezone(IST)
    for back in range(0, 3):
        day = (d - timedelta(days=back)).date()
        if day.weekday() >= 5 or str(day) < c.switch_on: continue
        if back == 0 and d.hour < 16: continue
        days.append(day)
    for day in days:
        lo = datetime(day.year, day.month, day.day, tzinfo=IST); hi = lo + timedelta(days=1)
        lo_s, hi_s = lo.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"), hi.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        wa = [((r[0] or "").lower(), r[1] or "") for r in con.execute("SELECT author, text FROM wa_messages WHERE time>=? AND time<? AND author IS NOT NULL", (lo_s, hi_s))]
        tg = [((r[0] or "").lower(), r[1] or "") for r in con.execute("SELECT from_name, text FROM tg_messages WHERE time>=? AND time<?", (lo_s, hi_s))]
        td = [who(r[0]).lower() for r in con.execute("SELECT initiator FROM td_activity WHERE event_date>=? AND event_date<?", (lo_s, hi_s))]
        for p in watch:
            k = p.lower()
            said = [txt for a, txt in wa + tg if k in a]
            if said or any(k in x for x in td):
                continue
            if any(LEAVE.search(txt) and k in a for a, txt in wa + tg): continue
            add(371, "team", p, (p, str(day)), f"{p} silent all working day on {day.strftime('%d %b')}",
                "No WhatsApp or Telegram message and no Todoist change found, and no leave notice", since=lo.isoformat())
    counted[BP + 371] = (len(watch) * len(days), f"{len(watch)} team members x {len(days)} working day(s) checked")
    # 44: applicant question in a hiring group with no answer in 24 h (working days)
    hg = c.hiring_chats
    for key, name, msgs in hg:
        waiting = None
        for m in msgs:
            if is_team(m[1], names, m[3], m[4]): waiting = None
            elif "?" in (m[2] or "") and waiting is None: waiting = m
        if waiting and hrs(c.now, waiting[0]) >= 24:
            add(44, "whatsapp", name, (key, iso(waiting[0])), f"Applicant question unanswered for {int(hrs(c.now, waiting[0]) // 24) or 1} day(s)",
                f"{waiting[1] or 'Applicant'} asked on {fmt(waiting[0])} IST", since=iso(waiting[0]), evidence=waiting[2])
    counted[BP + 44] = (len(hg), f"{len(hg)} hiring and hackathon chats")
    # 139, 111, 114: Upwork applicants and off-platform talk
    try:
        a = sqlite3.connect(f"file:{AGENT_DB}?mode=ro", uri=True, timeout=30)
        rooms = {r[0]: (r[1] or r[2] or r[0], r[3] or "") for r in a.execute("SELECT room_id, contact, name, stage FROM rooms")}
        by = {}
        for room, ts, sender, text, me in a.execute("SELECT room_id, created_at, sender, text, is_own FROM messages WHERE created_at>=? ORDER BY created_at",
                                                    (MONITOR_START,)):
            by.setdefault(room, []).append((t(ts), sender, text, bool(me), False))
    except Exception:
        rooms, by = {}, {}
    n_app = 0
    for room, msgs in by.items():
        name, stage = rooms.get(room, (room, ""))
        url = f"https://www.upwork.com/ab/messages/rooms/{room}"
        hiring = room in c.hiring_rooms
        if hiring:
            n_app += 1
            last_us = max([m[0] for m in msgs if m[3]], default=None)
            wait = [m for m in msgs if not m[3] and (last_us is None or m[0] > last_us)]
            if wait and hrs(c.now, wait[0][0]) >= 24 and not all(no_reply_needed(m[2]) for m in wait):
                add(139, "upwork", name, (room, iso(wait[0][0])), f"Applicant not answered for {int(hrs(c.now, wait[0][0]) // 24) or 1} day(s)",
                    f"{len(wait)} message(s) since {fmt(wait[0][0])} IST", since=iso(wait[0][0]), link_=url, evidence=wait[-1][2])
            continue
        if stage == "Active work": continue                         # a contract is running: Upwork's own rules apply from here
        for m in msgs:
            if not m[3] and OFF_PLATFORM.search(m[2] or ""):
                add(111, "upwork", name, (room, iso(m[0])), "Client asked to talk or pay outside Upwork", f"Written {fmt(m[0])} IST; reply only on Upwork",
                    since=iso(m[0]), link_=url, evidence=m[2]); break
        for m in msgs:
            if m[3] and OURS_OFF.search(m[2] or ""):
                add(114, "upwork", name, (room, iso(m[0])), "Our message named another app, email or number before a contract",
                    f"Sent {fmt(m[0])} IST by {m[1] or 'IFA'}", since=iso(m[0]), link_=url, evidence=m[2]); break
    counted[BP + 139] = (n_app, f"{n_app} Upwork applicant rooms with messages since 1 Dec")
    counted[BP + 111] = counted[BP + 114] = (len(by) - n_app, f"{len(by) - n_app} Upwork client rooms read (rooms with a running contract left out)")
    # 439: a place read only partly
    part = []
    try:
        ag = len(rooms); ours = con.execute("SELECT count(*) FROM places WHERE platform='upwork'").fetchone()[0]
        if ag and ours < ag: part.append(("Upwork", f"{ours} of {ag} rooms in the Upwork agent were read"))
    except Exception:
        pass
    r = con.execute("SELECT detail FROM runs WHERE source='whatsapp'").fetchone()
    m_ = re.search(r"(\d+) unreadable", (r[0] if r else "") or "")
    if m_ and int(m_.group(1)) > 0: part.append(("WhatsApp", f"{m_.group(1)} chats could not be read"))
    for place, why in part:
        add(439, "monitor", place, (place, c.today), f"{place} read only partly", why, since=c.today + "T00:00:00+05:30")
    counted[BP + 439] = (2, "Upwork rooms against the agent; WhatsApp chats against the chat list")
    # 440: new chat in use, still unsorted a week after first seen
    n440 = 0
    for key, name, fs in con.execute("SELECT key, name, first_seen FROM places WHERE platform IN ('whatsapp','telegram') AND COALESCE(category,'Unsorted')='Unsorted' "
                                     "AND kind IS NULL AND first_seen>=?", (c.switch_on,)).fetchall():
        n440 += 1
        if hrs(c.now, t(fs)) < 7 * 24: continue
        add(440, "monitor", name, (key,), "New chat not sorted for a week", f"First seen {fmt(t(fs))} IST. Sort it on the What we read page.", since=fs)
    counted[BP + 440] = (n440, f"{n440} chats first seen since switch-on and still unsorted")
    # 448: misses open over 2 days with no action, one line per person
    stale = {}
    for owner, n in con.execute("SELECT owner, count(*) FROM v1_misses WHERE closed_at IS NULL AND COALESCE(kind,'miss')='miss' AND dup_of IS NULL "
                                "AND check_no NOT IN (23, ?) AND first_seen<=?", (BP + 448, (c.now - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ"))):
        stale[owner or "?"] = n
    for owner, n in stale.items():
        add(448, "monitor", owner, (owner,), f"{owner}: {n} misses open over 2 days with no action", "Act on them or close them with a reason",
            owner=owner, since=(c.now - timedelta(days=2)).isoformat())
    counted[BP + 448] = (len(stale), f"{len(stale)} people with open misses")
    # 449: a setting changed with no name or reason
    n449 = 0
    for at, user, detail in con.execute("SELECT at, username, detail FROM audit WHERE action='v1 settings' AND at>=?", (c.switch_on,)):
        n449 += 1
        d_ = json.loads(detail or "{}") if (detail or "").startswith("{") else {}
        if (user and user != "open access") and (d_.get("reason") or "").strip(): continue
        add(449, "monitor", "Settings", (at,), "A check setting changed with no name or reason",
            f"Changed {at} by {user or 'unknown'}" + ("" if (d_.get('reason') or '').strip() else "; no reason given"), since=at.replace(" ", "T") + "Z")
    counted[BP + 449] = (n449, f"{n449} settings changes since switch-on")
