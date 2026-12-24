"""Copy of the dashboard's Not done page in Todoist, folder "Tasks Not Done" (24 Dec meeting with Anmol).

Agreed in the meeting: every not-done item from every category and every platform in one place in Todoist.
Layout (category first, platform inside, as in the meeting's example "Project Management 36 = 7 WhatsApp + 1 Telegram + 28 Todoist"):
  - "Overview (N)": one column per category, one card per platform with its count. All of it at one glance.
  - One board per category, named with its count like the dashboard's category chip: "Project Management (36)".
    Columns: Summary, then WhatsApp, Telegram, Todoist · <project> (one per project), Upwork, CRM · <check>.
    Every platform has a column on every board; a platform with nothing gets a "Nothing not done" card,
    so no section is ever missing.
    Cards: one per group, chat or room (WhatsApp, Telegram, Upwork), per Todoist card, per CRM client; each lists every miss on it.
  - "Old backlog (N)": a column per Todoist project, listed once for cleanup, not counted.
--test compares Todoist with the dashboard: board names against the dashboard's category counts, then miss by miss.
Runs after every check run. Nobody is assigned (no notifications). The checks never read these boards.
Usage: python3 todoist_push.py            (sync)
       python3 todoist_push.py --dry-run  (print the plan, write nothing)
       python3 todoist_push.py --test     (compare Todoist with the dashboard, write nothing)"""
import hashlib, json, os, re, sys, time, uuid, urllib.parse, urllib.request
from collections import defaultdict
from datetime import datetime, timezone, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import db, run

TOKEN = os.environ.get("TODOIST_API_TOKEN", "")
SYNC = "https://api.todoist.com/api/v1/sync"
SITE = os.environ.get("PUBLIC_URL", "https://monitoring.insightfusionanalytics.com")
IST = timezone(timedelta(hours=5, minutes=30))
FOLDER_NAME = "Tasks Not Done"
PLAT = {"whatsapp": "WhatsApp", "telegram": "Telegram", "todoist": "Todoist", "upwork": "Upwork", "crm": "CRM"}   # dashboard tab order
OVERVIEW, BACKLOG = "overview", "backlog"
SUMMARY = "Summary"
CRM_COL = {}


def categories():
    import categorize
    return list(categorize.CATEGORIES)


BY_PERSON = ("Project Management", "Sales")      # 24 Dec meeting: PM View B and Sales View A, one column per person
NO_OWNER = "Needs an owner"


def boards_list():
    out = [OVERVIEW]
    for c in categories():
        out.append("cat:" + c)
        if c in BY_PERSON: out.append("byp:" + c)
    return out + [BACKLOG]


def title(k):
    if k.startswith("byp:"): return f"{k[4:]} · by person"
    return {OVERVIEW: "Overview", BACKLOG: "Old backlog"}.get(k, k[4:])


def api(commands=None, **params):
    data = {"commands": json.dumps(commands)} if commands is not None else {"sync_token": "*", **params}
    req = urllib.request.Request(SYNC, data=urllib.parse.urlencode(data).encode(), headers={"Authorization": f"Bearer {TOKEN}"})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=90) as r: return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 3: time.sleep(15 * (attempt + 1)); continue
            raise


def send(cmds):
    ids = {}
    for i in range(0, len(cmds), 90):
        r = api(cmds[i:i + 90])
        bad = {k: v for k, v in (r.get("sync_status") or {}).items() if v != "ok"}
        if bad: raise RuntimeError(f"Todoist refused {len(bad)} commands: {list(bad.values())[:2]}")
        ids.update(r.get("temp_id_mapping") or {})
        time.sleep(1)
    return ids


def cmd(kind, args, temp=None):
    c = {"type": kind, "uuid": str(uuid.uuid4()), "args": args}
    if temp: c["temp_id"] = temp
    return c


def short(t, n=110):
    t = re.sub(r"\s+", " ", t or "").strip()
    return t if len(t) <= n else t[:n - 1] + "…"


def esc(t):   # keep Todoist from reading our text as links, labels or mentions
    return (t or "").replace("[", "(").replace("]", ")").replace("@", "＠")


def who_short(o):
    return "Shared login" if "shared login" in (o or "").lower() else (o or "").strip()


def lab(no):
    import v1
    return ("Check " if no < 100 else "") + v1.LABEL(no)


def check_name(no):
    import v1
    return short((v1.CHECKS.get(no) or getattr(v1, "BP_CHECKS", {}).get(no) or ("", ""))[1], 40)


def dashboard():
    """The dashboard's Not done page as data: the counted misses and the old backlog, each with its category."""
    import app
    d = app.v1_data()
    rows = app.not_done_rows(d)
    back = [m for m in d.rows if m.get("kind") == "cleanup"]
    con = db(); getcat = app.v1_category(con); con.close()
    for m in rows + back: m["category"] = getcat(m)
    # one column per person: a short name ("Temi") joins the one full Todoist name it starts ("Temi Oresanya")
    fulls = {who_short(m["owner"]) for m in rows if " " in who_short(m["owner"] or "")}
    def person(o):
        o = who_short(o) or NO_OWNER
        if o == "Insight Fusion Analytics": return "Shared login"       # the shared login's own name, without the "(shared login)" tag
        if o == NO_OWNER or " " in o: return o
        hit = [f for f in fulls if f.lower().startswith(o.lower() + " ")]
        return hit[0] if len(hit) == 1 else o
    for m in rows + back: m["person"] = person(m["owner"])
    # CRM: one card per client like the dashboard; the client's column is its first check (all its misses stay in its card)
    CRM_COL.clear()
    for m in sorted((m for m in rows if m["platform"] == "crm"), key=lambda m: m["check_no"]):
        CRM_COL.setdefault((m["category"], m["place"] or "Other"), f"CRM · {lab(m['check_no'])} {check_name(m['check_no'])}".strip())
    return rows, back


def placement(m, backlog=False):
    """Where a miss goes: (board, column, card key). Used by the sync and by the test."""
    p = m["platform"]
    tid = re.search(r"/task/([A-Za-z0-9]+)", m.get("link") or "")
    if backlog: return BACKLOG, m["place"] or "Other", ("t:" + tid.group(1)) if tid else f"m:{m['id']}"
    b = "cat:" + (m["category"] or "Unsorted")
    if p == "todoist": return b, f"Todoist · {m['place']}", "t:" + (tid.group(1) if tid else m["id"])
    if p == "crm": return b, CRM_COL.get((m["category"], m["place"] or "Other"), "CRM"), f"p:crm:{m['place'] or 'Other'}"
    return b, PLAT.get(p, p), f"p:{p}:{m['place'] or 'Other'}"


def card_key(m, backlog=False):
    b, c, k = placement(m, backlog)
    return f"{b}|{c}|{k}"


def person_place(m):
    """The by-person boards: the same card as on the category board, in the column of whose miss it is."""
    _, _, k = placement(m)
    return "byp:" + m["category"], m["person"], f"{k}|{m['person']}"


def person_key(m):
    b, c, k = person_place(m)
    return f"{b}|{c}|{k}"


def plat_of_col(col):
    for k, v in PLAT.items():
        if col == v or col.startswith(v + " · "): return k
    return ""


def desired():
    rows, back = dashboard()
    cats = categories()
    now = datetime.now(timezone.utc)
    cards = {}
    for m, bl in [(m, False) for m in rows] + [(m, True) for m in back]:
        b, col, _ = placement(m, bl)
        cards.setdefault(card_key(m, bl), {"board": b, "col": col, "misses": [], "plat": m["platform"], "place": m["place"],
                                           "cat": m["category"]})["misses"].append(m)
        if not bl and m["category"] in BY_PERSON:
            b, col, _ = person_place(m)
            cards.setdefault(person_key(m), {"board": b, "col": col, "misses": [], "plat": m["platform"], "place": m["place"],
                                             "cat": m["category"]})["misses"].append(m)
    out = {}
    for key, c in cards.items():
        ms = sorted(c["misses"], key=lambda m: (m["check_no"], m["since"] or ""))
        n = len(ms)
        counted = c["board"].startswith("cat:")
        live = counted or c["board"].startswith("byp:")
        owners = sorted({who_short(m["owner"]) for m in ms} - {""})
        first = min((m["since"] for m in ms if m["since"]), default=None)
        days = (now - datetime.fromisoformat(first.replace("Z", "+00:00"))).days if first else 0
        checks = ", ".join(sorted({lab(m["check_no"]).replace("Check ", "") for m in ms}, key=lambda x: (len(x), x)))
        name = (re.sub(r"^.*?:\s+(?=\S)", "", ms[0]["title"], count=1) if c["plat"] == "todoist" else c["place"] or "Other")
        ttl = f"{short(esc(name), 95)}  ·  {n}  ·  checks {checks}  ·  {', '.join(owners[:2]) or 'Needs an owner'}"
        if c["board"].startswith("byp:"):
            where = PLAT.get(c["plat"], c["plat"]) + (" · " + c["place"] if c["plat"] == "todoist" else "")
            ttl = f"{esc(short(where, 40))}  ·  {short(esc(name), 90)}  ·  {n}  ·  checks {checks}"
        tl = next((m["link"] for m in ms if m["platform"] == "todoist" and "/task/" in (m.get("link") or "")), None)
        dash = f"{SITE}/group?name={urllib.parse.quote(c['place'] or '')}"
        lines = [f"**{n} {'miss' if n == 1 else 'misses'}{'' if live else ' (old backlog, not counted)'}**  ·  "
                 f"**Whose miss:** {', '.join(owners) or 'Needs an owner'}  ·  **Category:** {c['cat']}  ·  **Platform:** {PLAT.get(c['plat'], c['plat'])}  ·  "
                 f"**Open since:** {days} days", f"[Open on the dashboard]({dash})" + (f"  ·  [Open in Todoist]({tl})" if tl else ""), ""]
        for m in ms:
            since = datetime.fromisoformat(m["since"].replace("Z", "+00:00")).astimezone(IST).strftime("%d %b %H:%M") if m["since"] else ""
            dup = " · counted once with the same client" if m.get("dup_of") else ""
            lines.append(f"- **{lab(m['check_no'])}** · {esc(short(m['title'], 150))}")
            lines.append(f"  whose miss: {esc(m['owner'] or '')} · since {since}{dup}")
            if m.get("detail"): lines.append(f"  {esc(short(m['detail'], 200))}")
            if m.get("owner_why"): lines.append(f"  why this owner: {esc(short(m['owner_why'], 220))}")
            lines.append(f"  [Why is this not done?]({SITE}/why?id={urllib.parse.quote(m['id'])})")
            if m.get("link") and m["platform"] == "crm": lines.append(f"  [CRM card]({m['link']})")
        desc = "\n".join(lines)
        if len(desc) > 15000: desc = desc[:14800] + f"\n\n(the list continues on the dashboard: {dash})"
        prio = 4 if live and days >= 3 else 3 if live else 1          # Todoist 4 = red flag
        out[key] = {"board": c["board"], "col": c["col"], "cat": c["cat"], "plat": c["plat"], "content": ttl, "description": desc,
                    "priority": prio, "n": n, "counted": counted, "sort": (-n, name.lower())}
    # every platform shows on every category board, even with nothing in it
    for c in cats:
        b = "cat:" + c
        have = {plat_of_col(v["col"]) for v in out.values() if v["board"] == b}
        for p, pn in PLAT.items():
            if p not in have:
                out[f"{b}|{pn}|empty"] = {"board": b, "col": pn, "cat": c, "plat": p, "priority": 1, "n": 0, "counted": False, "sort": (0, ""),
                                          "content": f"Nothing not done on {pn} for {c}", "description":
                                          f"The dashboard shows 0 not done for {c} on {pn}. This card is here so every platform is shown on every board."}
    col_n = defaultdict(int)
    for v in out.values(): col_n[(v["board"], v["col"])] += v["n"]
    porder = list(PLAT)
    def col_key(board, col):
        if board == BACKLOG: return (0, -col_n[(board, col)], col)
        if board.startswith("byp:"): return (1 if col == NO_OWNER else 0, -col_n[(board, col)], col)
        if board == OVERVIEW: return (cats.index(col) if col in cats else 99, 0, col)
        p = plat_of_col(col)
        return (porder.index(p) if p in porder else 9, -col_n[(board, col)], col)
    return out, rows, back, col_key


def counts(rows, back):
    n = defaultdict(int)
    for m in rows:
        n["cat:" + (m["category"] or "Unsorted")] += 1
        if (m["category"] or "Unsorted") in BY_PERSON: n["byp:" + m["category"]] += 1
    n[OVERVIEW] = len(rows)
    n[BACKLOG] = len(back)
    return n


def overview_cards(want, rows, now):
    """The Overview board: a column per category, a card per platform with its count and its places."""
    out = {}
    for c in categories():
        b = "cat:" + c
        tot = sum(1 for m in rows if (m["category"] or "Unsorted") == c)
        for p, pn in PLAT.items():
            ms = [m for m in rows if (m["category"] or "Unsorted") == c and m["platform"] == p]
            places = defaultdict(int)
            for m in ms: places[m["place"] or "Other"] += 1
            top = "\n".join(f"- {esc(short(k, 90))}: {v}" for k, v in sorted(places.items(), key=lambda x: -x[1])[:25])
            more = f"\n- and {len(places) - 25} more" if len(places) > 25 else ""
            out[f"{OVERVIEW}|{c}|{p}"] = {"board": OVERVIEW, "col": c, "cat": c, "plat": p, "n": 0, "counted": False,
                "priority": 4 if ms else 1, "sort": (-len(ms), str(porder_i(p))),
                "content": f"{pn}: {len(ms)} not done" if ms else f"{pn}: 0",
                "description": (f"**{c}: {tot} not done in all.** {pn}: {len(ms)}. Open the board **{c} ({tot})** for every item.\n\n" + (top + more if ms else "Nothing not done here.")
                                )}
    return out


def porder_i(p):
    return list(PLAT).index(p) if p in PLAT else 9


def main(dry=False):
    if not TOKEN: print("no TODOIST_API_TOKEN"); return
    con = db()
    con.executescript("""CREATE TABLE IF NOT EXISTS td_push (key TEXT PRIMARY KEY, task_id TEXT, project_id TEXT, section TEXT, hash TEXT, at TEXT);
                         CREATE TABLE IF NOT EXISTS td_push_board (cat TEXT PRIMARY KEY, project_id TEXT);""")
    want, rows, back, col_key = desired()
    BOARDS = boards_list()
    total = len(rows)
    cnt = counts(rows, back)
    now = datetime.now(IST).strftime("%d %b %Y, %H:%M IST")
    want.update(overview_cards(want, rows, now))
    st = api(resource_types=json.dumps(["projects", "sections", "folders", "items"]))
    folder = next((f for f in st.get("folders", []) if f["name"] == FOLDER_NAME and not f.get("is_deleted")), None)
    if not folder: raise RuntimeError(f"Todoist folder '{FOLDER_NAME}' not found")
    projects = {p["id"]: p for p in st["projects"] if not p.get("is_deleted") and not p.get("is_archived")}
    old = dict(con.execute("SELECT cat, project_id FROM td_push_board").fetchall())
    cmds, plan = [], []
    if set(old) != set(BOARDS):
        # a new layout: reuse the boards we made before (cards cleared), make the rest, archive what is left over
        reuse = [pid for pid in dict.fromkeys(old.values()) if pid in projects]
        tracked = [r[0] for r in con.execute("SELECT task_id FROM td_push")]
        live = {i["id"] for i in st["items"] if not i.get("checked") and not i.get("is_deleted")}
        cmds += [cmd("item_delete", {"id": t}) for t in tracked if t in live]
        keep = {k: old[k] for k in BOARDS if k in old and old[k] in projects}
        free = [pid for pid in reuse if pid not in keep.values()]
        boards = dict(keep)
        for k in BOARDS:
            if k not in boards and free: boards[k] = free.pop(0)
        for pid in free:
            cmds.append(cmd("project_archive", {"id": pid})); plan.append(f"archive left-over board {projects[pid]['name']}")
        plan.append(f"new layout: reuse {len(boards)} boards, clear {len([t for t in tracked if t in live])} old cards")
        if not dry:
            con.execute("DELETE FROM td_push"); con.execute("DELETE FROM td_push_board")
    else:
        boards = {k: v for k, v in old.items() if v in projects}
    new_tmp = []
    for k in BOARDS:
        name = f"{title(k)} ({cnt.get(k, 0)})"
        if k in boards:
            if projects[boards[k]]["name"] != name: cmds.append(cmd("project_update", {"id": boards[k], "name": name}))
            if projects[boards[k]].get("view_style") != "board": cmds.append(cmd("project_update", {"id": boards[k], "view_style": "board"}))
        else:
            t = str(uuid.uuid4()); new_tmp.append(t)
            cmds.append(cmd("project_add", {"name": name, "workspace_id": folder.get("workspace_id"), "folder_id": folder["id"],
                                            "view_style": "board"}, t))
            boards[k] = t; plan.append(f"new board {name}")
    if dry:
        print("\n".join(plan)); print(f"{len(want)} cards for {total} misses + {len(back)} old backlog")
        for k in BOARDS:
            cols = sorted({v["col"] for v in want.values() if v["board"] == k}, key=lambda c: col_key(k, c))
            print(f"  {title(k)} ({cnt.get(k, 0)}): " + " | ".join(f"{c} {sum(v['n'] for v in want.values() if v['board'] == k and v['col'] == c)}" for c in cols))
        con.close(); return
    if cmds:
        ids = send(cmds)
        boards = {k: ids.get(v, v) for k, v in boards.items()}
        share = [e.strip() for e in os.environ.get("TODOIST_PUSH_SHARE", "").split(",") if e.strip()]
        if share and new_tmp:
            send([cmd("share_project", {"project_id": ids.get(t, t), "email": e}) for t in new_tmp for e in share])
    con.execute("DELETE FROM td_push_board")
    for k, v in boards.items(): con.execute("INSERT INTO td_push_board(cat, project_id) VALUES(?,?)", (k, v))
    con.commit()
    mine = set(boards.values())
    st = api(resource_types=json.dumps(["projects", "sections", "items"]))
    items = st["items"]
    known = {r[0] for r in con.execute("SELECT task_id FROM td_push")}
    stray = [i for i in items if i.get("project_id") in mine and not i.get("checked") and not i.get("is_deleted") and i["id"] not in known]
    cmds = [cmd("item_delete", {"id": i["id"]}) for i in stray]
    sections = defaultdict(dict)
    for s in st.get("sections", []):
        if s.get("project_id") in mine and not s.get("is_deleted") and not s.get("is_archived"): sections[s["project_id"]][s["name"]] = s["id"]
    # a Summary card on each category board and on the backlog board
    for k in BOARDS:
        if k == OVERVIEW: continue
        bycol = defaultdict(int)
        for v in want.values():
            if v["board"] == k: bycol[v["col"]] += v["n"]
        byplat = defaultdict(int)
        for c_, n_ in bycol.items(): byplat[PLAT.get(plat_of_col(c_), c_)] += n_
        head = (f"Old backlog: {cnt[BACKLOG]} items, listed once for cleanup, not counted  ·  updated {now}" if k == BACKLOG else
                f"{title(k)}: {cnt.get(k, 0)} not done  ·  " + "  ·  ".join(f"{c_} {n_}" for c_, n_ in sorted(bycol.items(), key=lambda x: col_key(k, x[0])))
                + f"  ·  updated {now}" if k.startswith("byp:") else
                f"{title(k)}: {cnt.get(k, 0)} not done  ·  " + "  ·  ".join(f"{pn} {byplat.get(pn, 0)}" for pn in PLAT.values()) + f"  ·  updated {now}")
        cols = "\n".join(f"- {c}: {n}" for c, n in sorted(bycol.items(), key=lambda x: col_key(k, x[0])))
        want[f"{k}|{SUMMARY}|summary"] = {"board": k, "col": SUMMARY, "cat": "", "plat": "", "priority": 1, "n": 0, "counted": False,
            "sort": (-10**9, ""), "content": head,
            "description": (f"**By column:**\n{cols}\n\nSame numbers as the dashboard's Not done page"
                            + (f", category {k[4:]}: {SITE}/?tab=all&cat={urllib.parse.quote(k[4:])}" if k != BACKLOG else f": {SITE}/")
                            + "\nRed flag = open 3 days or more. Rewritten after every check run (every 30 min); do not edit.")}
    need = defaultdict(set)
    for v in want.values(): need[boards[v["board"]]].add(v["col"])
    tmpsec, colorder = {}, {}
    for k in BOARDS:
        pid = boards[k]
        cols = ([] if k == OVERVIEW else [SUMMARY]) + sorted(need[pid] - {SUMMARY}, key=lambda c: col_key(k, c))
        colorder[pid] = cols
        for name, sid in list(sections[pid].items()):
            if name not in cols: cmds.append(cmd("section_delete", {"id": sid})); sections[pid].pop(name)
        for i, name in enumerate(cols):
            if name not in sections[pid]:
                t = str(uuid.uuid4()); cmds.append(cmd("section_add", {"name": name, "project_id": pid, "section_order": i + 1}, t))
                sections[pid][name] = t; tmpsec[t] = (pid, name)
    ids = send(cmds) if cmds else {}
    for t, (pid, name) in tmpsec.items(): sections[pid][name] = ids.get(t, t)
    if stray: con.execute("DELETE FROM td_push WHERE task_id IN (%s)" % ",".join("?" * len(stray)), [i["id"] for i in stray])
    order_cmds = [cmd("project_reorder", {"projects": [{"id": boards[k], "child_order": i + 1} for i, k in enumerate(BOARDS)]})]
    for k in BOARDS:
        pid = boards[k]
        order_cmds.append(cmd("section_reorder", {"sections": [{"id": sections[pid][n], "section_order": i + 1} for i, n in enumerate(colorder[pid])]}))
        what = ("Every category at one glance: a card per platform with its count." if k == OVERVIEW else
                "Old cards listed once for cleanup, not counted." if k == BACKLOG else
                f"Everything not done for {k[4:]}, one column per person (whose miss). Same cards as the {k[4:]} board." if k.startswith("byp:") else
                f"Everything not done for {title(k)}, every platform.")
        order_cmds.append(cmd("project_update", {"id": pid, "description":
            f"{what} Copied from the IFA monitoring dashboard's Not done page after every check run (every 30 min). "
            "Read only: the next run rewrites it. Red flag: open 3 days or more."}))
    send(order_cmds)
    have = {r[0]: r[1:] for r in con.execute("SELECT key, task_id, project_id, section, hash FROM td_push")}
    live = {i["id"]: i for i in items if not i.get("checked") and not i.get("is_deleted")}
    cmds, adds, pos = [], {}, defaultdict(int)
    for key, v in sorted(want.items(), key=lambda kv: kv[1]["sort"]):
        pid = boards[v["board"]]; sid = sections[pid][v["col"]]
        pos[sid] += 1
        h = hashlib.md5(json.dumps([v["content"], v["description"],
                                    v["priority"], pid, v["col"], pos[sid]]).encode()).hexdigest()
        o = have.get(key)
        if o and o[0] in live:
            tid = o[0]
            if o[3] == h: continue
            if o[1] != pid or o[2] != v["col"]: cmds.append(cmd("item_move", {"id": tid, "section_id": sid}))
            cmds.append(cmd("item_update", {"id": tid, "content": v["content"], "description": v["description"], "priority": v["priority"]}))
            adds[key] = (tid, pid, v["col"], h)
        else:
            t = str(uuid.uuid4())
            cmds.append(cmd("item_add", {"content": v["content"], "description": v["description"], "project_id": pid, "section_id": sid,
                                         "priority": v["priority"], "child_order": pos[sid]}, t))
            adds[key] = (t, pid, v["col"], h)
    gone = [k for k in have if k not in want]
    for k in gone:
        if have[k][0] in live: cmds.append(cmd("item_close", {"id": have[k][0]}))
    ids = send(cmds) if cmds else {}
    for k, (t, pid, col, h) in adds.items():
        con.execute("INSERT OR REPLACE INTO td_push(key, task_id, project_id, section, hash, at) VALUES(?,?,?,?,?,datetime('now'))",
                    (k, ids.get(t, t), pid, col, h))
    for k in gone: con.execute("DELETE FROM td_push WHERE key=?", (k,))
    in_cards = sum(v["n"] for v in want.values() if v["counted"])
    ok = in_cards == total
    run(con, "todoist_push", ok, f"{len(want)} cards for {in_cards} of {total} misses; {len(adds)} written, {len(gone)} ticked off"
        + ("" if ok else " MISMATCH"))
    con.commit(); con.close()
    print(f"cards {len(want)}, misses in cards {in_cards} of {total}, written {len(adds)}, ticked off {len(gone)}, removed {len(stray)}")


def test():
    """Compare Todoist with the dashboard: board names against the dashboard's category counts, then every miss against its card."""
    rows, back = dashboard()
    cnt = counts(rows, back)
    BOARDS = boards_list()
    fails = []
    try:
        h = urllib.request.urlopen("http://127.0.0.1:8099/?tab=all&cat=all", timeout=60).read().decode()
        chips = {urllib.parse.unquote(k): int(a or b) for k, a, b in
                 re.findall(r'href="/\?tab=all&(?:amp;)?cat=([^"&]+)"[^>]*>[^<(]+?(?: \((\d+)\)|<span>(\d+)</span>)', h)}
        for c in categories():
            want = cnt.get("cat:" + c, 0)
            if chips.get(c, 0) != want: fails.append(f"dashboard category {c} shows {chips.get(c)}, data says {want}")
        if chips.get("all") not in (None, len(rows)): fails.append(f"dashboard All categories shows {chips.get('all')}, data says {len(rows)}")
    except Exception as e:
        fails.append(f"could not read the dashboard page: {e}")
    con = db()
    boards = dict(con.execute("SELECT cat, project_id FROM td_push_board").fetchall())
    keys = dict(con.execute("SELECT key, task_id FROM td_push").fetchall())
    con.close()
    st = api(resource_types=json.dumps(["projects", "sections", "items"]))
    proj = {p["id"]: p for p in st["projects"]}
    secs = {s["id"]: s["name"] for s in st["sections"]}
    items = {i["id"]: i for i in st["items"] if not i.get("checked") and not i.get("is_deleted")}
    for k in BOARDS:
        want = f"{title(k)} ({cnt.get(k, 0)})"
        if k not in boards or proj.get(boards[k], {}).get("name") != want: fails.append(f"board name: want {want}, have {proj.get(boards.get(k), {}).get('name')}")
    found = defaultdict(int)
    grid = defaultdict(int)
    persons = defaultdict(int)
    for m, bl in [(m, False) for m in rows] + [(m, True) for m in back]:
        b, col, _ = placement(m, bl)
        it = items.get(keys.get(card_key(m, bl)))
        where = f"{title(b)} / {col} / {m['place']} / {lab(m['check_no'])}"
        if not it: fails.append("no card: " + where); continue
        if it["project_id"] != boards.get(b): fails.append("wrong board: " + where); continue
        if secs.get(it.get("section_id")) != col: fails.append(f"wrong column ({secs.get(it.get('section_id'))}): " + where); continue
        if esc(short(m["title"], 150)) not in (it.get("description") or ""): fails.append("miss not written in the card: " + where); continue
        found[b] += 1
        if not bl: grid[(m["category"] or "Unsorted", m["platform"])] += 1
        if not bl and m["category"] in BY_PERSON:
            b2, col2, _ = person_place(m)
            it2 = items.get(keys.get(person_key(m)))
            w2 = f"{title(b2)} / {col2} / {m['place']} / {lab(m['check_no'])}"
            if not it2: fails.append("no card: " + w2)
            elif it2["project_id"] != boards.get(b2): fails.append("wrong board: " + w2)
            elif secs.get(it2.get("section_id")) != col2: fails.append(f"wrong column ({secs.get(it2.get('section_id'))}): " + w2)
            elif esc(short(m["title"], 150)) not in (it2.get("description") or ""): fails.append("miss not written in the card: " + w2)
            else:
                found[b2] += 1; persons[(b2, col2)] += 1
    # every platform column on every category board
    for c in categories():
        pid = boards.get("cat:" + c)
        cols = {secs.get(i.get("section_id")) for i in items.values() if i["project_id"] == pid}
        for p, pn in PLAT.items():
            if not any(x == pn or (x or "").startswith(pn + " · ") for x in cols): fails.append(f"{c}: no {pn} column")
    # the Overview numbers equal the dashboard's
    ov = boards.get(OVERVIEW)
    for i in items.values():
        if i["project_id"] != ov: continue
        c = secs.get(i.get("section_id")); mm = re.match(r"(\w+): (\d+)", i["content"])
        if c and mm:
            p = next((k for k, v in PLAT.items() if v == mm.group(1)), None)
            if p and int(mm.group(2)) != sum(1 for m in rows if (m["category"] or "Unsorted") == c and m["platform"] == p):
                fails.append(f"Overview {c} / {mm.group(1)} says {mm.group(2)}")
    extra = [i for i in items.values() if i["project_id"] in boards.values() and i["id"] not in set(keys.values())]
    if extra: fails.append(f"{len(extra)} cards on the boards that this sync did not write")
    print(f"{'Board':<34}{'dashboard':>10}{'found':>8}   " + "  ".join(f"{v:>9}" for v in PLAT.values()))
    for k in BOARDS:
        if k == OVERVIEW: continue
        line = f"{title(k):<34}{cnt.get(k, 0):>10}{found[k]:>8}   "
        if k.startswith("cat:"): line += "  ".join(f"{grid[(title(k), p)]:>9}" for p in PLAT)
        if k.startswith("byp:"): line += "  ".join(f"{c_[:16]} {n_}" for (b_, c_), n_ in sorted(persons.items(), key=lambda x: -x[1]) if b_ == k)
        print(line)
    print(f"{'Total counted':<34}{len(rows):>10}{sum(v for k, v in found.items() if k.startswith('cat:')):>8}")
    print(f"problems: {len(fails)}")
    for f in fails[:30]: print("  " + f)
    return not fails


if __name__ == "__main__":
    if "--test" in sys.argv: sys.exit(0 if test() else 1)
    main(dry="--dry-run" in sys.argv)
