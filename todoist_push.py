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
BACKLOG = "backlog"
SHORT = {"Project Management": "PM", "Management Tasks": "Management", "Product Development": "Product", "Finance & Legal": "Finance"}      # static/board.js has the same list
MAX_TASKS = 300                        # Todoist: 300 open tasks per project


def title(k):
    return "Old backlog" if k == BACKLOG else k


def call(req):
    """Todoist allows a number of requests per 15 minutes and other IFA tools use the same account, so wait as long as Todoist asks."""
    for attempt in range(9):
        try:
            with urllib.request.urlopen(req, timeout=90) as r: return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503) or attempt == 8: raise
            wait = e.headers.get("Retry-After")
            if not wait and e.code == 429:
                try: wait = json.load(e)["error_extra"]["retry_after"]
                except Exception: pass
            time.sleep(min(int(wait or 15), 120) + 1 + attempt * 3)


def api(commands=None, **params):
    data = {"commands": json.dumps(commands)} if commands is not None else {"sync_token": "*", **params}
    return call(urllib.request.Request(SYNC, data=urllib.parse.urlencode(data).encode(), headers={"Authorization": f"Bearer {TOKEN}"}))


def rest(what, **q):
    out, cur = [], None
    while True:
        d = call(urllib.request.Request(f"https://api.todoist.com/api/v1/{what}?" + urllib.parse.urlencode({**q, "limit": 200, **({"cursor": cur} if cur else {})}),
                                        headers={"Authorization": f"Bearer {TOKEN}"}))
        out += d["results"]; cur = d.get("next_cursor")
        if not cur: return out


def read(pids):
    """27 Dec: only our own boards. Reading all of IFA's Todoist each time hit the limit, and updates were skipped without a word."""
    live = {p["id"]: p for p in rest("projects") if not p.get("is_deleted") and not p.get("is_archived")}
    st = {"projects": live, "sections": [], "items": []}
    for pid in pids:
        if pid in live: st["sections"] += rest("sections", project_id=pid); st["items"] += rest("tasks", project_id=pid)
    return st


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
    """Inside a category board a column is a platform. The old backlog is one board, so its columns also name the category."""
    p = PLAT.get(c["p"], c["p"])
    return f"{SHORT.get(c['cat'], c['cat']) or 'Unsorted'} · {p}" if c["old"] else p


def categories():
    import categorize
    return list(categorize.CATEGORIES)


def col_order(cards):
    cats = categories()
    k = lambda c: ((cats.index(c["cat"]) if c["cat"] in cats else 99, c["cat"] or "") if c["old"] else (0, ""), list(PLAT).index(c["p"]) if c["p"] in PLAT else 9)
    return [n for n, _ in sorted({column(c): k(c) for c in cards}.items(), key=lambda x: x[1])]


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
        lines.append(f"- **{'[' + m['id2'] + '](' + m['ru'] + ')' if m['ru'] else m['id2']}** · {esc(short(m['t'], 150))}")
        lines.append(f"  whose miss: {esc(m['o'] or m['p'])} · since {m['at']}")
        if m["d"]: lines.append(f"  {esc(short(m['d'], 200))}")
        if m["w"]: lines.append(f"  why this owner: {esc(short(m['w'], 220))}")
        lines.append(f"  [Why is this not done?]({SITE}/why?id={urllib.parse.quote(m['id'])})")
    desc = "\n".join(lines)
    if len(desc) > 15000: desc = desc[:14800] + f"\n\n(the list continues on the dashboard: {dash})"
    h = max(m["h"] for m in ms)
    return {"content": f"{short(esc(name), 150)}  ·  {short(esc(what), 90)}", "description": desc, "labels": [person_label(p) for p in people],
            "priority": 1 if c["old"] else 4 if h >= 72 else 3, "col": column(c), "n": n, "sort": (min(m["s"] for m in ms), c["name"].lower(), c["k"])}


def plan(cards=None):
    live, back = ([c for c in cards if not c["old"]], [c for c in cards if c["old"]]) if cards is not None else dashboard()
    want = {}
    for c in live: want[c["k"]] = {**build(c), "board": c["cat"] or "Unsorted"}
    for c in back: want[c["k"]] = {**build(c), "board": BACKLOG}
    if len(want) != len(live) + len(back): raise RuntimeError("two dashboard cards share one key")
    # 28 Dec (Anmol: "everything is gone"): one board per category again, every category shown, also when nothing is open in it
    cols = {b: col_order([c for c in live if (c["cat"] or "Unsorted") == b]) for b in dict.fromkeys(categories() + sorted({c["cat"] or "Unsorted" for c in live}))}
    cols[BACKLOG] = col_order(back)
    cnt = {b: sum(1 for v in want.values() if v["board"] == b) for b in cols}
    if max(cnt.values()) > MAX_TASKS: raise RuntimeError(f"a board needs {max(cnt.values())} tasks; Todoist allows {MAX_TASKS}")
    return want, live, back, cols, cnt


def signature(cards):
    """What must be the same on both sides, in one short code: every card, its column, its people and its misses."""
    return hashlib.md5(json.dumps(sorted([c["k"], column(c), sorted({m["p"] for m in c["m"]}), sorted([m["id"], m["id2"], m["t"]] for m in c["m"])] for c in cards)).encode()).hexdigest()


def main(dry=False):
    if not TOKEN: print("no TODOIST_API_TOKEN"); return
    if dry: return push(dry=True)
    import fcntl
    from common import DB
    with open(os.path.join(os.path.dirname(DB), "todoist_push.lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)            # one update at a time: the 5 minute timer and the check run can meet
        fails = []
        for _ in range(3):
            fails = push()
            if not fails: break
            print("not the same yet:", fails[:3])
    if fails: raise SystemExit(f"{len(fails)} differences left")


def push(dry=False):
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
    old = dict(con.execute("SELECT cat, project_id FROM td_push_board").fetchall())
    st = read(old.values()); projects = st["projects"]; folder = None
    boards = {k: old[k] for k in BOARDS if old.get(k) in projects}
    cmds, new_tmp = [], []
    # boards of an earlier layout: their cards move to the new boards first, then the empty board is archived
    retire = {k: pid for k, pid in old.items() if k not in BOARDS and pid in projects}
    # an empty board must not look like finished work when no check runs in that category
    checked = {r[0] for r in con.execute("SELECT DISTINCT p.category FROM v1_place_log l JOIN places p ON p.platform=l.platform AND p.key=l.key")}
    for k in BOARDS:
        name = f"{title(k)} ({cnt[k]})"
        desc = (((f"{cnt[k]} not done in {k}" if cnt[k] else f"Nothing open in {k}" if k in checked else f"Nothing in {k} is checked yet, so this board is empty; nothing open") + f" right now, the same as on the IFA monitoring dashboard ({len(live)} not done in all categories). Columns are platforms. "
                 "For one column per person: Display > Group by > Label. " if k != BACKLOG else
                 "Old cards from before the checks started, listed once for cleanup. Not counted in Not done. ")
                + "Rewritten every 5 minutes, so please don't edit here. Red flag: open 3 days or more.")
        if k in boards:
            p = projects[boards[k]]
            if p["name"] != name or p.get("view_style") != "board" or p.get("description") != desc:
                cmds.append(cmd("project_update", {"id": boards[k], "name": name, "view_style": "board", "description": desc}))
        else:
            if not folder:
                folder = next((f for f in api(resource_types='["folders"]').get("folders", []) if f["name"] == FOLDER_NAME and not f.get("is_deleted")), None)
                if not folder: raise RuntimeError(f"Todoist folder '{FOLDER_NAME}' not found")
            t = str(uuid.uuid4()); new_tmp.append(t); boards[k] = t
            cmds.append(cmd("project_add", {"name": name, "workspace_id": folder.get("workspace_id"), "folder_id": folder["id"], "view_style": "board", "description": desc}, t))
    if cmds:
        ids = send(cmds)
        boards = {k: ids.get(v, v) for k, v in boards.items()}
        share = [e.strip() for e in os.environ.get("TODOIST_PUSH_SHARE", "").split(",") if e.strip()]
        if share and new_tmp: send([cmd("share_project", {"project_id": ids.get(t, t), "email": e}) for t in new_tmp for e in share])
    con.execute("DELETE FROM td_push_board")
    for k, v in [*boards.items(), *retire.items()]: con.execute("INSERT INTO td_push_board(cat, project_id) VALUES(?,?)", (k, v))
    con.execute("DELETE FROM td_push WHERE project_id NOT IN (%s)" % ",".join("?" * (len(boards) + len(retire))), [*boards.values(), *retire.values()])
    con.commit()
    if new_tmp: st = read([*boards.values(), *retire.values()])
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
    if retire:
        left = [i for pid in retire.values() for i in rest("tasks", project_id=pid)]
        if left: raise RuntimeError(f"{len(left)} cards did not move from the old board; it stays open")
        send([cmd("project_archive", {"id": pid}) for pid in retire.values()])
        for k in retire: con.execute("DELETE FROM td_push_board WHERE cat=?", (k,))
        con.commit()
    # 4. order: columns as on the dashboard, oldest first inside a column. Read again: this is also the proof that both sides are the same
    tid = dict(con.execute("SELECT key, task_id FROM td_push").fetchall())
    for again in (False, True):
        if cmds or late or again: st = read(boards.values())
        items = {i["id"]: i for i in st["items"]}; order = []
        for b in BOARDS:
            have_ = [s["name"] for s in sorted((s for s in st["sections"] if s["project_id"] == boards[b]), key=lambda s: s.get("section_order") or 0)]
            if have_ != cols[b]: order.append(cmd("section_reorder", {"sections": [{"id": sections[boards[b]][n], "section_order": i + 1} for i, n in enumerate(cols[b])]}))
            for c_ in cols[b]:
                ks = [k for k, v in sorted(want.items(), key=lambda kv: kv[1]["sort"]) if v["board"] == b and v["col"] == c_]
                now_ = sorted((k for k in ks if tid.get(k) in items), key=lambda k: items[tid[k]].get("child_order") or 0)
                # 28 Dec: two cards on the same position count as a wrong order too
                at_ = [items[tid[k]].get("child_order") or 0 for k in now_]
                if now_ != ks or len(set(at_)) < len(at_): order += [cmd("item_reorder", {"items": [{"id": tid[k], "child_order": i + 1} for i, k in enumerate(ks)]})]
        if order and not again: send(order); continue
        break
    fails = differ(want, cols, cnt, boards, tid, st)
    con.execute("INSERT OR REPLACE INTO state(k, v) VALUES('td_match', ?)", (json.dumps({"at": datetime.now(timezone.utc).isoformat(), "ok": not fails, "sig": signature(live + back),
                "live": len(live), "back": len(back), "fails": fails[:5]}),))
    run(con, "todoist_push", not fails, f"{len(live)} tasks ({misses} misses) and {len(back)} old backlog on Todoist; {len(wrote)} written, {len(extra)} removed; " + ("the same on both sides" if not fails else f"{len(fails)} differences: {fails[0]}"))
    con.commit(); con.close()
    print(f"tasks {len(live)} ({misses} misses), old backlog {len(back)}, written {len(wrote)}, removed {len(extra)}, differences {len(fails)}")
    return fails


def differ(want, cols, cnt, boards, keys, st, good=None):
    """Card by card, both ways: every card of the dashboard is on Todoist once, with the same title, column, place in the column, people and text; and nothing else is there."""
    fails, used, proj = [], set(), st["projects"]
    secs = {s["id"]: s["name"] for s in st["sections"]}; items = {i["id"]: i for i in st["items"]}
    for k, v in want.items():
        it = items.get(keys.get(k)); w = f"{v['col']} / {v['content'][:70]}"; bad = len(fails)
        if not it: fails.append("missing on Todoist: " + w); continue
        if it["id"] in used: fails.append("one card used twice: " + w)
        used.add(it["id"])
        if it["project_id"] != boards.get(v["board"]): fails.append("wrong board: " + w)
        if secs.get(it.get("section_id")) != v["col"]: fails.append(f"wrong column ({secs.get(it.get('section_id'))}): " + w)
        if it["content"].strip() != v["content"].strip(): fails.append(f"title differs ({it['content'][:60]}): " + w)
        if sorted(it.get("labels") or []) != sorted(v["labels"]): fails.append(f"person differs ({it.get('labels')}): " + w)
        if (it.get("description") or "").strip() != v["description"].strip(): fails.append("text inside the card differs: " + w)
        if it.get("priority") != v["priority"]: fails.append("flag differs: " + w)
        if len(fails) == bad and good is not None: good[(v["board"], v["col"])] += 1
    for b, pid in boards.items():
        on = [i for i in items.values() if i["project_id"] == pid]
        if len(on) != cnt.get(b, 0): fails.append(f"{title(b)}: Todoist counts {len(on)}, dashboard {cnt.get(b, 0)}")
        if proj.get(pid, {}).get("name") != f"{title(b)} ({cnt.get(b, 0)})": fails.append(f"board name is {proj.get(pid, {}).get('name')}")
        got = [s["name"] for s in sorted((s for s in st["sections"] if s["project_id"] == pid), key=lambda s: s.get("section_order") or 0)]
        if got != cols.get(b, []): fails.append(f"{title(b)}: columns are {got}")
        fails += [f"extra on Todoist: {i['content'][:80]}" for i in on if i["id"] not in used]
        for c_ in cols.get(b, []):
            a = [keys.get(k) for k, v in sorted(want.items(), key=lambda kv: kv[1]["sort"]) if v["board"] == b and v["col"] == c_]
            t = [i["id"] for i in sorted((i for i in on if secs.get(i.get("section_id")) == c_), key=lambda i: i.get("child_order") or 0)]
            if a != t and set(a) == set(t): fails.append(f"order differs in {c_}")
    return fails


def test():
    """Reads the dashboard page the way a browser gets it, reads the two Todoist boards, and compares every card. Neither side's own notes are used."""
    raw = urllib.request.urlopen("http://127.0.0.1:8099/?view=board", timeout=60).read().decode()
    page = json.loads(re.search(r'<script type="application/json" id="bdata">(.*?)</script>', raw, re.S).group(1))["cards"]
    want, live, back, cols, cnt = plan(page)
    con = db(); boards = dict(con.execute("SELECT cat, project_id FROM td_push_board").fetchall()); con.close()
    st = read(boards.values()); good = defaultdict(int)
    # which Todoist card is which: from the dashboard link written on the card itself
    keys, twice = {}, []
    for i in st["items"]:
        m = re.search(r"/\?view=board#([^)\s]+)\)", i.get("description") or ""); k = urllib.parse.unquote(m.group(1)) if m else None
        if k in keys: twice.append(f"two Todoist cards for one dashboard card: {i['content'][:80]}")
        elif k: keys[k] = i["id"]
    fails = twice + differ(want, cols, cnt, boards, keys, st, good)
    home = next((st["projects"][p].get("folder_id") for p in boards.values() if p in st["projects"]), None)
    others = [p["name"] for p in st["projects"].values() if home and p.get("folder_id") == home and p["id"] not in boards.values()]
    if others: fails.append(f"other boards in the folder: {others}")
    h = urllib.request.urlopen("http://127.0.0.1:8099/?view=list", timeout=60).read().decode()          # the numbers as a person reads them
    shown = int(re.search(r'All categories \((\d+)\)', h).group(1)); menu = int(re.search(r'<span class="count">(\d+)</span>', h).group(1))
    if not shown == menu == len(live): fails.append(f"dashboard list says {shown}, menu {menu}, board {len(live)}")
    for cat in {c["cat"] for c in live}:
        m = re.search(re.escape(cat.replace("&", "&amp;")) + r" \((\d+)\)", h); n = sum(c["cat"] == cat for c in live)
        if not m or int(m.group(1)) != n: fails.append(f"dashboard category {cat}: list {m and m.group(1)}, board {n}")
    secs = {s["id"]: s["name"] for s in st["sections"]}
    print("boards: " + ", ".join(f"{title(b)} ({cnt[b]})" for b in cols))
    print(f"{'Column':<34}{'dashboard':>10}{'Todoist':>9}{'same':>7}")
    for b in cols:
        for c in cols[b]:
            n = sum(1 for v in want.values() if v["board"] == b and v["col"] == c)
            t = sum(1 for i in st["items"] if i["project_id"] == boards.get(b) and secs.get(i.get("section_id")) == c)
            print(f"{('old: ' if b == BACKLOG else b + ' · ') + c:<34}{n:>10}{t:>9}{good[(b, c)]:>7}")
    for name, n, bs in (("Not done", len(live), [b for b in boards if b != BACKLOG]), ("Old backlog", len(back), [BACKLOG])):
        print(f"{name:<34}{n:>10}{sum(1 for i in st['items'] if i['project_id'] in [boards.get(b) for b in bs]):>9}{sum(v for (b, c), v in good.items() if b in bs):>7}")
    if "--each" in sys.argv:
        items = {i["id"]: i for i in st["items"]}
        for k, v in sorted(want.items(), key=lambda kv: (kv[1]["board"] == BACKLOG, list(cols[kv[1]["board"]]).index(kv[1]["col"]), kv[1]["sort"])):
            it = items.get(keys.get(k)); print("\t".join([title(v["board"]), v["col"], v["content"], (it or {}).get("content", "MISSING"), ", ".join(v["labels"]), ", ".join((it or {}).get("labels", [])), str(v["n"])]))
    print(f"problems: {len(fails)}")
    for f in fails[:40]: print("  " + f)
    return not fails


if __name__ == "__main__":
    if "--test" in sys.argv: sys.exit(0 if test() else 1)
    main(dry="--dry-run" in sys.argv)
