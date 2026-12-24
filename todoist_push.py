"""Mirror of the dashboard's Not done list in Todoist, folder "Tasks Not Done" (24 Dec, Ajinkya).

One board per category (the same category as the dashboard). Columns: a Summary card, then platform (and Todoist project),
then "Old backlog (not counted)". One card per task or chat, holding every miss on it; every miss is still listed
in the card, so the misses in the boards add up to the dashboard's Not done number (checked on every run).
Runs after each check run. Adds new cards, updates changed ones, ticks off cards whose misses are gone.
Nobody is assigned (no notifications). These boards are never read by the checks.
Usage: python3 todoist_push.py            (sync)
       python3 todoist_push.py --dry-run  (print what would change, write nothing)"""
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
# category -> board name; the two boards made by hand on 24 Dec are reused (found by these old names, then renamed)
BOARD = {"Project Management": "Project Management", "Management Tasks": "Management Tasks", "Sales": "Sales",
         "Hiring": "Hiring", "Hackathon": "Hackathon", "Product Development": "Product Development",
         "Finance and Legal": "Finance and Legal", "Rest": "Rest", "Unsorted": "Unsorted (needs a category)"}
OLD_NAMES = {"Project Management": ["Project Management (24 Dec)"], "Management Tasks": ["Management Tasks (24 Dec)"]}
PLAT = {"whatsapp": "WhatsApp", "telegram": "Telegram", "upwork": "Upwork", "todoist": "Todoist", "crm": "CRM"}
ORDER = ["whatsapp", "telegram", "upwork", "crm", "todoist"]
SUMMARY, BACKLOG = "Summary", "Old backlog (not counted)"


def api(commands=None, **params):
    data = {"sync_token": "*", **params}
    if commands is not None: data = {"commands": json.dumps(commands)}
    req = urllib.request.Request(SYNC, data=urllib.parse.urlencode(data).encode(), headers={"Authorization": f"Bearer {TOKEN}"})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=60) as r: return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 3: time.sleep(15 * (attempt + 1)); continue
            raise


def send(cmds):
    """Send commands 90 at a time; return temp_id -> real id. Any command that failed is raised."""
    ids = {}
    for i in range(0, len(cmds), 90):
        chunk = cmds[i:i + 90]
        r = api(chunk)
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


def esc(t):   # keep Todoist from reading our text as markdown links or labels
    return (t or "").replace("[", "(").replace("]", ")").replace("@", "＠")


def colkey(x):
    if x == BACKLOG: return (2, 0, x)
    if x.startswith("Todoist"): return (1, 0, x)
    plat = next((p for p, n in PLAT.items() if n == x), None)
    return (0, ORDER.index(plat) if plat in ORDER else 9, x)


def who_short(o):
    return "Shared login" if "shared login" in (o or "").lower() else (o or "").strip()


def desired():
    import app, v1
    d = app.v1_data()
    rows = app.not_done_rows(d)                       # exactly the dashboard's Not done list
    back = [m for m in d.rows if m.get("kind") == "cleanup"]
    con = db(); getcat = app.v1_category(con); con.close()
    now = datetime.now(timezone.utc)
    cards = {}                                        # key -> card
    crm_n = defaultdict(int)
    def add(m, counted):
        cat = getcat(m)
        tid = re.search(r"/task/([A-Za-z0-9]+)", m.get("link") or "")
        if m["platform"] == "crm":                    # CRM: one card per check, every client listed inside (no long column)
            crm_n[m["check_no"], counted] += 1
            gkey, col = f"crm:{m['check_no']}:{(crm_n[m['check_no'], counted] - 1) // 40}", "CRM"   # 40 clients a card
        elif m["platform"] == "todoist" and tid:
            gkey, col = "t:" + tid.group(1), f"Todoist · {m['place']}"
        else:
            gkey, col = f"p:{m['platform']}:{m['place']}", PLAT.get(m["platform"], m["platform"])
        if not counted: col = BACKLOG
        key = f"{cat}|{gkey}|{'n' if counted else 'b'}"
        c = cards.setdefault(key, {"cat": cat, "col": col, "plat": m["platform"], "place": m["place"], "misses": [],
                                   "link": m.get("link") if m["platform"] == "todoist" else None})
        c["misses"].append(m)
    for m in rows: add(m, True)
    for m in back: add(m, False)
    out = {}
    for key, c in cards.items():
        ms = sorted(c["misses"], key=lambda m: (m["check_no"], m["since"] or ""))
        owners = sorted({who_short(m["owner"]) for m in ms} - {""})
        first = min((m["since"] for m in ms if m["since"]), default=None)
        days = (now - datetime.fromisoformat(first.replace("Z", "+00:00"))).days if first else 0
        if c["plat"] == "crm":
            no = ms[0]["check_no"]
            name = f"{'Check ' if no < 100 else ''}{v1.LABEL(no)} · {(v1.CHECKS.get(no) or v1.BP_CHECKS.get(no) or ('', ''))[1]}"
        elif c["plat"] == "todoist":
            name = re.sub(r"^.*?:\s+(?=\S)", "", ms[0]["title"], count=1)
        else:
            name = c["place"]
        n = len(ms)
        title = (f"{short(esc(name), 110)}  ·  {n} {'clients' if n > 1 else 'client'}" if c["plat"] == "crm" else
                 f"{short(esc(name), 90)}  ·  {', '.join(owners[:2]) or 'Needs an owner'}" + (f" ({n})" if n > 1 else ""))
        open_link = c["link"] or (f"{SITE}/v1?c={ms[0]['check_no']}" if c["plat"] == "crm" else f"{SITE}/group?name={urllib.parse.quote(c['place'] or '')}")
        lines = [f"**Whose miss:** {', '.join(owners) or 'Needs an owner'}  ·  **Open since:** {days} days  ·  [Open]({open_link})", ""]
        for m in ms:
            if c["plat"] == "crm":
                lines.append(f"- **{esc(short(m['place'], 70))}** · {esc(short(m['title'], 120))} · {esc(m['owner'] or '')}"
                             + (f" · [card]({m['link']})" if m.get("link") else ""))
                continue
            since = datetime.fromisoformat(m["since"].replace("Z", "+00:00")).astimezone(IST).strftime("%d %b") if m["since"] else ""
            lab = ("Check " if m["check_no"] < 100 else "") + v1.LABEL(m["check_no"])
            dup = " (counted once with the same client)" if m.get("dup_of") else ""
            lines.append(f"- **{lab}** · {esc(short(m['title'], 140))} · {esc(m['owner'] or '')} · since {since}{dup}")
            if m.get("detail"): lines.append(f"  {esc(short(m['detail'], 220))}")
        lines += ["", f"Dashboard: {open_link if c['plat'] == 'crm' else SITE + '/group?name=' + urllib.parse.quote(c['place'] or '')}"]
        counted = not key.endswith("|b")
        prio = 4 if counted and days >= 3 else 3 if counted else 1          # Todoist 4 = red flag (p1)
        out[key] = {"cat": c["cat"], "col": c["col"], "plat": c["plat"], "content": title, "description": "\n".join(lines),
                    "priority": prio, "n": n if counted else 0, "order": (-n, title)}
    return out, rows, back


def main(dry=False):
    if not TOKEN: print("no TODOIST_API_TOKEN"); return
    con = db()
    con.executescript("""CREATE TABLE IF NOT EXISTS td_push (key TEXT PRIMARY KEY, task_id TEXT, project_id TEXT, section TEXT, hash TEXT, at TEXT);
                         CREATE TABLE IF NOT EXISTS td_push_board (cat TEXT PRIMARY KEY, project_id TEXT);""")
    want, rows, back = desired()
    total = len(rows)
    import categorize
    # every category gets its board, also with nothing not done (then its Summary says 0), in the dashboard's order
    allc = list(categorize.CATEGORIES) + [c for c in ("Unsorted",) if c not in categorize.CATEGORIES]
    cats = allc + sorted({c["cat"] for c in want.values()} - set(allc))
    st = api(resource_types=json.dumps(["projects", "sections", "folders"]))
    folder = next((f for f in st.get("folders", []) if f["name"] == FOLDER_NAME and not f.get("is_deleted")), None)
    if not folder: raise RuntimeError(f"Todoist folder '{FOLDER_NAME}' not found")
    projects = {p["id"]: p for p in st["projects"] if not p.get("is_deleted") and not p.get("is_archived")}
    boards = dict(con.execute("SELECT cat, project_id FROM td_push_board").fetchall())
    cmds, plan = [], []
    for cat in cats:
        pid = boards.get(cat) if boards.get(cat) in projects else None
        if not pid:
            names = [BOARD.get(cat, cat)] + OLD_NAMES.get(cat, [])
            pid = next((p["id"] for p in projects.values() if p["name"] in names and p.get("folder_id") == folder["id"]), None)
        if pid:
            if projects[pid]["name"] != BOARD.get(cat, cat):
                cmds.append(cmd("project_update", {"id": pid, "name": BOARD.get(cat, cat)})); plan.append(f"rename board -> {BOARD.get(cat, cat)}")
            if projects[pid].get("view_style") != "board":
                cmds.append(cmd("project_update", {"id": pid, "view_style": "board"}))
        else:
            tmp = str(uuid.uuid4())
            cmds.append(cmd("project_add", {"name": BOARD.get(cat, cat), "workspace_id": folder.get("workspace_id"), "folder_id": folder["id"],
                                            "view_style": "board"}, tmp))
            pid = tmp; plan.append(f"new board {BOARD.get(cat, cat)}")
        boards[cat] = pid
    if dry: print("\n".join(plan) or "boards ok")
    new_tmp = [c["temp_id"] for c in cmds if c["type"] == "project_add"]
    if cmds and not dry:
        ids = send(cmds)
        share = [e.strip() for e in os.environ.get("TODOIST_PUSH_SHARE", "").split(",") if e.strip()]
        if share and new_tmp:                         # new boards: add the people who should see them (guests see only boards they are on)
            send([cmd("share_project", {"project_id": ids.get(t, t), "email": e}) for t in new_tmp for e in share])
        boards = {c: ids.get(p, p) for c, p in boards.items()}
        for c, p in boards.items(): con.execute("INSERT OR REPLACE INTO td_push_board(cat, project_id) VALUES(?,?)", (c, p))
        con.commit()
        st = api(resource_types=json.dumps(["projects", "sections"]))
    mine = set(boards.values())
    # first run on a board made by hand: clear what was there (agreed 24 Dec: replace these two boards)
    known = {r[0] for r in con.execute("SELECT task_id FROM td_push")}
    items = api(resource_types=json.dumps(["items"]))["items"]
    stray = [i for i in items if i.get("project_id") in mine and not i.get("checked") and not i.get("is_deleted") and i["id"] not in known]
    sections = defaultdict(dict)
    for s in st.get("sections", []):
        if s.get("project_id") in mine and not s.get("is_deleted") and not s.get("is_archived"): sections[s["project_id"]][s["name"]] = s["id"]
    cmds = [cmd("item_delete", {"id": i["id"]}) for i in stray]
    plan.append(f"remove {len(stray)} cards not made by this sync")
    # columns: Summary, platforms in order, Todoist projects, Old backlog
    need = defaultdict(list)
    for k, c in want.items(): need[boards[c["cat"]]].append(c["col"])
    tmpsec = {}
    for pid in mine:
        cols = [SUMMARY] + sorted(set(need.get(pid, [])), key=colkey)
        for name, sid in list(sections[pid].items()):
            if name not in cols: cmds.append(cmd("section_delete", {"id": sid})); sections[pid].pop(name)
        for i, name in enumerate(cols):
            if name not in sections[pid]:
                t = str(uuid.uuid4()); cmds.append(cmd("section_add", {"name": name, "project_id": pid, "section_order": i + 1}, t))
                sections[pid][name] = t; tmpsec[t] = (pid, name)
    if dry:
        print("\n".join(plan)); print(f"{len(want)} cards for {total} misses + {len(back)} old backlog"); return
    ids = send(cmds) if cmds else {}
    for t, (pid, name) in tmpsec.items(): sections[pid][name] = ids.get(t, t)
    # column order: Summary first, then platforms, Todoist projects, Old backlog last; board description
    order_cmds = []
    for pid in mine:
        cols = [SUMMARY] + sorted([n for n in sections[pid] if n != SUMMARY], key=colkey)
        order_cmds.append(cmd("section_reorder", {"sections": [{"id": sections[pid][n], "section_order": i + 1} for i, n in enumerate(cols)]}))
    order_cmds.append(cmd("project_reorder", {"projects": [{"id": boards[c], "child_order": i + 1} for i, c in enumerate(cats)]}))
    for cat in cats:
        order_cmds.append(cmd("project_update", {"id": boards[cat], "description":
            f"Everything not done in {cat}, the same list as the IFA monitoring dashboard. Rewritten after every check run (every 30 min); "
            f"read only, do not edit. Red flag: open 3 days or more."}))
    send(order_cmds)
    if stray: con.execute("DELETE FROM td_push WHERE task_id IN (%s)" % ",".join("?" * len(stray)), [i["id"] for i in stray])
    # summary card per board
    by_board = defaultdict(lambda: [0, defaultdict(int)])
    for c in want.values():
        b = by_board[boards[c["cat"]]]; b[0] += c["n"]
    now = datetime.now(IST).strftime("%d %b %Y, %H:%M IST")
    for cat in cats:
        pid = boards[cat]; n = by_board[pid][0]
        want[f"{cat}|summary"] = {"cat": cat, "col": SUMMARY, "plat": "", "priority": 1, "n": 0, "order": (-10**9, ""),
                                  "content": f"Not done in {cat}: {n} misses  ·  all categories: {total}  ·  updated {now}",
                                  "description": (f"Same list as the dashboard's Not done page, category {cat}. One card per task or chat; every miss "
                                                  f"on it is listed inside and counted. Red flag = open 3 days or more. "
                                                  f"Old backlog (cards late before 1 Dec) is listed once, not counted.\n\n"
                                                  f"Dashboard: {SITE}/?cat={urllib.parse.quote(cat)}\n"
                                                  f"Updated after every check run (every 30 min). Do not edit these cards: the next run rewrites them.")}
    # cards: add, update, move, close
    have = {r[0]: r[1:] for r in con.execute("SELECT key, task_id, project_id, section, hash FROM td_push")}
    live = {i["id"]: i for i in items if not i.get("checked") and not i.get("is_deleted")}
    cmds, adds = [], {}
    for k, c in sorted(want.items(), key=lambda kv: kv[1]["order"]):
        pid = boards[c["cat"]]; sid = sections[pid][c["col"]]
        h = hashlib.md5(json.dumps([c["content"], c["description"], c["priority"], pid, c["col"]]).encode()).hexdigest()
        old = have.get(k)
        if old and old[0] in live:
            tid = old[0]
            if old[3] == h: continue
            if old[1] != pid or old[2] != c["col"]: cmds.append(cmd("item_move", {"id": tid, "section_id": sid}))
            cmds.append(cmd("item_update", {"id": tid, "content": c["content"], "description": c["description"], "priority": c["priority"]}))
            adds[k] = (tid, pid, c["col"], h)
        else:
            t = str(uuid.uuid4())
            cmds.append(cmd("item_add", {"content": c["content"], "description": c["description"], "project_id": pid, "section_id": sid,
                                         "priority": c["priority"]}, t))
            adds[k] = (t, pid, c["col"], h)
    gone = [k for k in have if k not in want]
    for k in gone:
        if have[k][0] in live: cmds.append(cmd("item_close", {"id": have[k][0]}))
    ids = send(cmds) if cmds else {}
    for k, (t, pid, col, h) in adds.items():
        con.execute("INSERT OR REPLACE INTO td_push(key, task_id, project_id, section, hash, at) VALUES(?,?,?,?,?,datetime('now'))",
                    (k, ids.get(t, t), pid, col, h))
    for k in gone: con.execute("DELETE FROM td_push WHERE key=?", (k,))
    # nothing missed: every Not done miss is inside exactly one card
    in_cards = sum(c["n"] for c in want.values())
    ok = in_cards == total
    run(con, "todoist_push", ok, f"{len(want) - len(cats)} cards for {in_cards} of {total} misses; {len(adds)} written, {len(gone)} ticked off"
        + ("" if ok else " MISMATCH"))
    con.commit(); con.close()
    print(f"cards {len(want) - len(cats)}, misses in cards {in_cards} of {total}, written {len(adds)}, closed {len(gone)}, removed {len(stray)}")


if __name__ == "__main__":
    main(dry="--dry-run" in sys.argv)
