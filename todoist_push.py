"""Copy of the dashboard's Not done page in Todoist, folder "Tasks Not Done" (24 and 27 Dec meetings with Anmol).

27 Dec: ONE board instead of thirteen, and the same number in both places.
  - "Not done (N)": every task the dashboard shows as not done, one card per task, nothing else on the board,
    so Todoist's own count next to the board is the dashboard's number. Columns = category · platform
    ("PM · WhatsApp"), the same columns as the dashboard's board grouped by "Category and platform".
    The person is a label on the card: Display > Group by > Label gives one column per person.
  - "Old backlog (N)": the old cards, same columns, not counted. A board of its own because Todoist allows
    300 open tasks and 20 columns per project. If the tasks ever pass that, a second board opens by itself.
One card = one Todoist task, or one chat, room or CRM client; every miss on it is listed inside.
--test compares Todoist with the dashboard task by task, both ways.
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
MAIN, BACKLOG = "main", "backlog"
# Todoist cuts a long column name before the platform, so categories are short here (static/board.js has the same list)
SHORT = {"Project Management": "PM", "Management Tasks": "Management", "Product Development": "Product", "Finance & Legal": "Finance"}
MAX_TASKS, MAX_COLS = 290, 20          # Todoist: 300 open tasks and 20 sections per project


def title(k):
    return "Old backlog" if k == BACKLOG else "Not done" if k == MAIN else f"Not done, part {k[4:]}"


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


def person_label(p):
    """One label per person. No spaces, so it can be typed in Todoist's search and filters."""
    return re.sub(r"[^\w-]+", "_", p or "").strip("_")


def dashboard():
    """The dashboard's own cards (the same function draws its board), so both sides start from one list."""
    import app
    d = app.v1_data()
    rows, back, *_ = app.nd_numbers(d)
    app.set_persons(rows + back)
    return app.board_cards(rows, {}), app.board_cards(back, {}, old=True)


def column(c):
    return f"{SHORT.get(c['cat'], c['cat']) or 'Unsorted'} · {PLAT.get(c['p'], c['p'])}"


def col_order(cards):
    import categorize
    cats = list(categorize.CATEGORIES)
    k = lambda c: (cats.index(c["cat"]) if c["cat"] in cats else 99, c["cat"] or "", list(PLAT).index(c["p"]) if c["p"] in PLAT else 9)
    return [n for n, _ in sorted({column(c): k(c) for c in cards}.items(), key=lambda x: x[1])]


def split(live):
    """Which board each column is on: one board, and more only when Todoist's limits force it."""
    n = defaultdict(int)
    for c in live: n[column(c)] += 1
    out, k, t, cols = {}, 1, 0, 0
    for col in col_order(live):
        if n[col] > 300: raise RuntimeError(f"{col} has {n[col]} tasks; Todoist allows 300 on a board")
        if t and (t + n[col] > MAX_TASKS or cols >= MAX_COLS): k, t, cols = k + 1, 0, 0
        out[col] = MAIN if k == 1 else f"main{k}"
        t += n[col]; cols += 1
    return out


def build(c, now=None):
    """The text of one card, from the same data as the dashboard's popup."""
    ms = c["m"]; n = len(ms); people = list(dict.fromkeys(m["p"] for m in ms))
    name = c["name"] + (f" ({c['pn']})" if c["p"] == "todoist" and c["pn"] else "")
    what = ms[0]["t"] if n == 1 else f"{n} misses"
    dash = f"{SITE}/?view=board#{urllib.parse.quote(c['k'], safe='')}"
    lines = [f"**{n} {'miss' if n == 1 else 'misses'}{' (old backlog, not counted)' if c['old'] else ''}**  ·  **Whose miss:** {', '.join(people)}  ·  "
             f"**Category:** {c['cat']}  ·  **Platform:** {PLAT.get(c['p'], c['p'])}",
             f"[Open this card on the dashboard]({dash})" + (f"  ·  [Open the source]({c['link']})" if c["link"] else ""), ""]
    for m in ms:
        lines.append(f"- **{m['c']}** · {esc(short(m['t'], 150))}")
        lines.append(f"  whose miss: {esc(m['o'] or m['p'])} · since {m['at']}")
        if m["d"]: lines.append(f"  {esc(short(m['d'], 200))}")
        if m["w"]: lines.append(f"  why this owner: {esc(short(m['w'], 220))}")
        lines.append(f"  [Why is this not done?]({SITE}/why?id={urllib.parse.quote(m['id'])})")
    desc = "\n".join(lines)
    if len(desc) > 15000: desc = desc[:14800] + f"\n\n(the list continues on the dashboard: {dash})"
    h = max(m["h"] for m in ms)
    return {"content": f"{short(esc(name), 150)}  ·  {short(esc(what), 90)}", "description": desc, "labels": [person_label(p) for p in people],
            "priority": 1 if c["old"] else 4 if h >= 72 else 3, "col": column(c), "n": n, "sort": (-h, c["name"].lower(), c["k"])}


def plan():
    live, back = dashboard()
    where = split(live)
    want = {}
    for c in live: want[c["k"]] = {**build(c), "board": where[column(c)]}
    for c in back: want[c["k"]] = {**build(c), "board": BACKLOG}
    if len(want) != len(live) + len(back): raise RuntimeError("two dashboard cards share one key")
    cols = {b: [c for c in col_order(live) if where[c] == b] for b in dict.fromkeys(where.values())} or {MAIN: []}
    cols[BACKLOG] = col_order(back)
    cnt = {b: sum(1 for v in want.values() if v["board"] == b) for b in cols}
    return want, live, back, cols, cnt


def main(dry=False):
    if not TOKEN: print("no TODOIST_API_TOKEN"); return
    con = db()
    con.executescript("""CREATE TABLE IF NOT EXISTS td_push (key TEXT PRIMARY KEY, task_id TEXT, project_id TEXT, section TEXT, hash TEXT, at TEXT);
                         CREATE TABLE IF NOT EXISTS td_push_board (cat TEXT PRIMARY KEY, project_id TEXT);""")
    want, live, back, cols, cnt = plan()
    BOARDS = list(cols)
    misses = sum(len(c["m"]) for c in live)
    if dry:
        for b in BOARDS:
            print(f"{title(b)} ({cnt[b]})")
            for c in cols[b]: print(f"   {c}: {sum(1 for v in want.values() if v['board'] == b and v['col'] == c)}")
        print(f"{len(live)} tasks ({misses} misses) + {len(back)} old backlog"); con.close(); return
    st = api(resource_types=json.dumps(["projects", "sections", "folders", "items"]))
    folder = next((f for f in st.get("folders", []) if f["name"] == FOLDER_NAME and not f.get("is_deleted")), None)
    if not folder: raise RuntimeError(f"Todoist folder '{FOLDER_NAME}' not found")
    projects = {p["id"]: p for p in st["projects"] if not p.get("is_deleted") and not p.get("is_archived")}
    old = dict(con.execute("SELECT cat, project_id FROM td_push_board").fetchall())
    boards = {k: old[k] for k in BOARDS if old.get(k) in projects}
    cmds, new_tmp = [], []
    # boards of an earlier layout are archived with their cards, not deleted: they can be opened again in Todoist
    for k, pid in old.items():
        if k not in BOARDS and pid in projects: cmds.append(cmd("project_archive", {"id": pid}))
    for k in BOARDS:
        name = f"{title(k)} ({cnt[k]})"
        desc = (("Every task the IFA monitoring dashboard shows as not done: same tasks, same number. Columns are category · platform. "
                 "For one column per person: Display > Group by > Label. " if k != BACKLOG else
                 "Old cards from before the checks started, listed once for cleanup. Not counted in Not done. ")
                + "Rewritten after every check run (every 30 min), so please don't edit here. Red flag: open 3 days or more.")
        if k in boards:
            p = projects[boards[k]]
            if p["name"] != name or p.get("view_style") != "board" or p.get("description") != desc:
                cmds.append(cmd("project_update", {"id": boards[k], "name": name, "view_style": "board", "description": desc}))
        else:
            t = str(uuid.uuid4()); new_tmp.append(t); boards[k] = t
            cmds.append(cmd("project_add", {"name": name, "workspace_id": folder.get("workspace_id"), "folder_id": folder["id"], "view_style": "board", "description": desc}, t))
    if cmds:
        ids = send(cmds)
        boards = {k: ids.get(v, v) for k, v in boards.items()}
        share = [e.strip() for e in os.environ.get("TODOIST_PUSH_SHARE", "").split(",") if e.strip()]
        if share and new_tmp: send([cmd("share_project", {"project_id": ids.get(t, t), "email": e}) for t in new_tmp for e in share])
    con.execute("DELETE FROM td_push_board")
    for k, v in boards.items(): con.execute("INSERT INTO td_push_board(cat, project_id) VALUES(?,?)", (k, v))
    con.execute("DELETE FROM td_push WHERE project_id NOT IN (%s)" % ",".join("?" * len(boards)), list(boards.values()))
    con.commit()
    if new_tmp: st = api(resource_types=json.dumps(["projects", "sections", "items"]))
    mine = set(boards.values())
    items = {i["id"]: i for i in st["items"] if not i.get("checked") and not i.get("is_deleted")}
    have = {r[0]: r[1:] for r in con.execute("SELECT key, task_id, project_id, section, hash FROM td_push")}
    known = {v[0] for k, v in have.items() if k in want}
    # 1. anything on the boards that is not on the dashboard goes first (so the 300 limit is never hit half way)
    extra = [i for i in items.values() if i.get("project_id") in mine and i["id"] not in known]
    cmds = [cmd("item_delete", {"id": i["id"]}) for i in extra]
    # 2. columns
    sections, tmpsec, late = defaultdict(dict), {}, []
    for s in st.get("sections", []):
        if s.get("project_id") in mine and not s.get("is_deleted") and not s.get("is_archived"): sections[s["project_id"]][s["name"]] = s["id"]
    for b in BOARDS:
        pid = boards[b]
        for name, sid in list(sections[pid].items()):
            if name not in cols[b]: late.append(cmd("section_delete", {"id": sid})); sections[pid].pop(name)
        if len(cols[b]) + sum(1 for x in late) > MAX_COLS and late: cmds += late; late = []
        for i, name in enumerate(cols[b]):
            if name not in sections[pid]:
                t = str(uuid.uuid4()); cmds.append(cmd("section_add", {"name": name, "project_id": pid, "section_order": i + 1}, t))
                sections[pid][name] = t; tmpsec[t] = (pid, name)
    ids = send(cmds) if cmds else {}
    for t, (pid, name) in tmpsec.items(): sections[pid][name] = ids.get(t, t)
    for i in extra: items.pop(i["id"], None)
    # 3. cards
    cmds, wrote, pos = [], {}, defaultdict(int)
    for key, v in sorted(want.items(), key=lambda kv: kv[1]["sort"]):
        pid = boards[v["board"]]; sid = sections[pid][v["col"]]; pos[sid] += 1
        h = hashlib.md5(json.dumps([v["content"], v["description"], v["labels"], v["priority"], pid, v["col"]]).encode()).hexdigest()
        o = have.get(key); it = items.get(o[0]) if o else None
        if it:
            here = it.get("section_id") == sid
            if not here: cmds.append(cmd("item_move", {"id": it["id"], "section_id": sid}))
            if o[3] != h or it.get("content") != v["content"] or sorted(it.get("labels") or []) != sorted(v["labels"]):
                cmds.append(cmd("item_update", {k_: v[k_] for k_ in ("content", "description", "labels", "priority")} | {"id": it["id"]}))
            elif here: continue
            wrote[key] = (it["id"], pid, v["col"], h)
        else:
            t = str(uuid.uuid4())
            cmds.append(cmd("item_add", {k_: v[k_] for k_ in ("content", "description", "labels", "priority")} | {"project_id": pid, "section_id": sid, "child_order": pos[sid]}, t))
            wrote[key] = (t, pid, v["col"], h)
    ids = send(cmds + late) if cmds or late else {}
    for k, (t, pid, col, h) in wrote.items():
        con.execute("INSERT OR REPLACE INTO td_push(key, task_id, project_id, section, hash, at) VALUES(?,?,?,?,?,datetime('now'))", (k, ids.get(t, t), pid, col, h))
    gone = [k for k in have if k not in want]
    for k in gone: con.execute("DELETE FROM td_push WHERE key=?", (k,))
    con.commit()
    # 4. order: columns as on the dashboard, oldest first inside a column
    tid = dict(con.execute("SELECT key, task_id FROM td_push").fetchall())
    order, pos = [cmd("section_reorder", {"sections": [{"id": sections[boards[b]][n], "section_order": i + 1} for i, n in enumerate(cols[b])]}) for b in BOARDS if cols[b]], defaultdict(int)
    seq = []
    for key, v in sorted(want.items(), key=lambda kv: kv[1]["sort"]):
        c_ = (v["board"], v["col"]); pos[c_] += 1; it = items.get(tid[key])
        if not it or it.get("child_order") != pos[c_]: seq.append({"id": tid[key], "child_order": pos[c_]})
    for i in range(0, len(seq), 200): order.append(cmd("item_reorder", {"items": seq[i:i + 200]}))
    order.append(cmd("project_reorder", {"projects": [{"id": boards[b], "child_order": i + 1} for i, b in enumerate(BOARDS)]}))
    send(order)
    run(con, "todoist_push", True, f"{len(live)} tasks ({misses} misses) and {len(back)} old backlog on Todoist; {len(wrote)} written, {len(extra)} removed")
    con.commit(); con.close()
    print(f"tasks {len(live)} ({misses} misses), old backlog {len(back)}, written {len(wrote)}, removed {len(extra)}")


def test():
    """Task by task, both ways: every dashboard task is on Todoist once, in the right column, with every miss and person on it, and Todoist has nothing else."""
    want, live, back, cols, cnt = plan()
    fails = []
    con = db()
    boards = dict(con.execute("SELECT cat, project_id FROM td_push_board").fetchall())
    keys = dict(con.execute("SELECT key, task_id FROM td_push").fetchall()); con.close()
    st = api(resource_types=json.dumps(["projects", "sections", "folders", "items"]))
    proj = {p["id"]: p for p in st["projects"] if not p.get("is_deleted") and not p.get("is_archived")}
    secs = {s["id"]: s["name"] for s in st["sections"] if not s.get("is_deleted")}
    items = {i["id"]: i for i in st["items"] if not i.get("checked") and not i.get("is_deleted")}
    folder = next((f["id"] for f in st.get("folders", []) if f["name"] == FOLDER_NAME and not f.get("is_deleted")), None)
    others = [p["name"] for p in proj.values() if p.get("folder_id") == folder and p["id"] not in boards.values()]
    if others: fails.append(f"other boards in the folder: {others}")
    try:                     # the numbers as a person reads them on the page
        h = urllib.request.urlopen("http://127.0.0.1:8099/?view=list", timeout=60).read().decode()
        shown = int(re.search(r'All categories \((\d+)\)', h).group(1)); menu = int(re.search(r'<span class="count">(\d+)</span>', h).group(1))
        if not shown == menu == len(live): fails.append(f"dashboard page says {shown}, menu {menu}, data {len(live)}")
        for cat in {c["cat"] for c in live}:
            m = re.search(re.escape(cat.replace("&", "&amp;")) + r" \((\d+)\)", h); n = sum(c["cat"] == cat for c in live)
            if not m or int(m.group(1)) != n: fails.append(f"dashboard category {cat}: page {m and m.group(1)}, data {n}")
    except Exception as e:
        fails.append(f"could not read the dashboard page: {e}")
    used, good = set(), defaultdict(int)
    for k, v in want.items():
        it = items.get(keys.get(k)); w = f"{v['col']} / {v['content'][:70]}"; bad = len(fails)
        if not it: fails.append("missing on Todoist: " + w); continue
        if it["id"] in used: fails.append("one card used twice: " + w)
        used.add(it["id"])
        if it["project_id"] != boards.get(v["board"]): fails.append("wrong board: " + w)
        if secs.get(it.get("section_id")) != v["col"]: fails.append(f"wrong column ({secs.get(it.get('section_id'))}): " + w)
        if it["content"] != v["content"]: fails.append(f"title differs ({it['content'][:60]}): " + w)
        if sorted(it.get("labels") or []) != sorted(v["labels"]): fails.append(f"person differs ({it.get('labels')}): " + w)
        if (it.get("description") or "").count("Why is this not done?") != min(v["n"], v["description"].count("Why is this not done?")): fails.append("misses inside the card differ: " + w)
        if len(fails) == bad: good[(v["board"], v["col"])] += 1
    for b, pid in boards.items():
        on = [i for i in items.values() if i["project_id"] == pid]
        if len(on) != cnt.get(b, 0): fails.append(f"{title(b)}: Todoist counts {len(on)}, dashboard {cnt.get(b, 0)}")
        if proj.get(pid, {}).get("name") != f"{title(b)} ({cnt.get(b, 0)})": fails.append(f"board name is {proj.get(pid, {}).get('name')}")
        for i in on:
            if i["id"] not in used: fails.append(f"extra on Todoist: {i['content'][:80]}")
    print(f"{'Column':<44}{'dashboard':>10}{'Todoist':>9}{'same':>7}")
    for b in cols:
        for c in cols[b]:
            n = sum(1 for v in want.values() if v["board"] == b and v["col"] == c)
            t = sum(1 for i in items.values() if i["project_id"] == boards.get(b) and secs.get(i.get("section_id")) == c)
            print(f"{('old: ' if b == BACKLOG else '') + c:<44}{n:>10}{t:>9}{good[(b, c)]:>7}")
    print(f"{'Not done':<44}{len(live):>10}{sum(1 for i in items.values() for b, p in boards.items() if b != BACKLOG and i['project_id'] == p):>9}   {sum(len(c['m']) for c in live)} misses inside")
    print(f"{'Old backlog':<44}{len(back):>10}{sum(1 for i in items.values() if i['project_id'] == boards.get(BACKLOG)):>9}")
    print(f"problems: {len(fails)}")
    for f in fails[:40]: print("  " + f)
    return not fails


if __name__ == "__main__":
    if "--test" in sys.argv: sys.exit(0 if test() else 1)
    main(dry="--dry-run" in sys.argv)
