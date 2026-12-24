"""Copy of the dashboard's Not done page in Todoist, folder "Tasks Not Done" (24 Dec, Ajinkya).

Same structure as the dashboard's home page: one board per platform tab, in the same order and with the same count
in its name ("WhatsApp (9)", "Telegram (1)", "Todoist (180)", "Upwork (8)", "CRM (155)"), then "Old backlog".
Inside a board, the dashboard's blocks:
  - WhatsApp, Telegram, Upwork: a column per category (Project Management, Sales, ...), Unsorted last;
    one card per group, chat or room, holding every miss on it.
  - Todoist: a column per Todoist project (most misses first, its category in the name), one card per Todoist card.
  - CRM: one card per client, as on the dashboard; columns by category and the client's first check, so no column is hundreds long.
  - Old backlog: a column per Todoist project, as on the dashboard, one card per Todoist card.
Every board starts with a Summary card: the counts per category, like the dashboard's category chips.
Every miss is written into exactly one card. --test compares Todoist with the dashboard miss by miss.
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
BOARDS = list(PLAT) + [BACKLOG]
TITLE = {**PLAT, BACKLOG: "Old backlog"}
SUMMARY = "Summary"
CRM_COL = {}
UNIT = {"whatsapp": "group or chat", "telegram": "group", "todoist": "Todoist card", "upwork": "room", "crm": "client", BACKLOG: "Todoist card"}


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
    # CRM: one card per client like the dashboard; the client's column is its first check (all its misses stay in its card)
    CRM_COL.clear()
    for m in sorted((m for m in rows if m["platform"] == "crm"), key=lambda m: m["check_no"]):
        CRM_COL.setdefault(m["place"] or "Other", f"{m['category']} · {lab(m['check_no'])} {check_name(m['check_no'])}".strip())
    return rows, back


def placement(m, backlog=False):
    """Where a miss goes: (board, column, card key). Used by the sync and by the test."""
    p = m["platform"]
    tid = re.search(r"/task/([A-Za-z0-9]+)", m.get("link") or "")
    if backlog: return BACKLOG, m["place"] or "Other", ("t:" + tid.group(1)) if tid else f"m:{m['id']}"
    if p == "todoist":
        return p, f"{m['place']} · {m['category']}", "t:" + (tid.group(1) if tid else m["id"])
    if p == "crm":
        return p, CRM_COL.get(m["place"] or "Other", m["category"]), f"p:{m['place'] or 'Other'}"
    return p, m["category"], f"p:{m['place'] or 'Other'}"


def card_key(m, backlog=False):
    b, c, k = placement(m, backlog)
    return f"{b}|{c}|{k}"


def desired():
    import categorize
    rows, back = dashboard()
    order = list(categorize.CATEGORIES)
    now = datetime.now(timezone.utc)
    cards = {}
    for m, bl in [(m, False) for m in rows] + [(m, True) for m in back]:
        b, col, _ = placement(m, bl)
        cards.setdefault(card_key(m, bl), {"board": b, "col": col, "misses": [], "plat": m["platform"], "place": m["place"],
                                           "cat": m["category"]})["misses"].append(m)
    out = {}
    for key, c in cards.items():
        ms = sorted(c["misses"], key=lambda m: (m["check_no"], m["since"] or ""))
        n = len(ms)
        counted = c["board"] != BACKLOG
        owners = sorted({who_short(m["owner"]) for m in ms} - {""})
        first = min((m["since"] for m in ms if m["since"]), default=None)
        days = (now - datetime.fromisoformat(first.replace("Z", "+00:00"))).days if first else 0
        checks = ", ".join(sorted({lab(m["check_no"]).replace("Check ", "") for m in ms}, key=lambda x: (len(x), x)))
        name = (re.sub(r"^.*?:\s+(?=\S)", "", ms[0]["title"], count=1) if c["plat"] == "todoist" else c["place"] or "Other")
        title = f"{short(esc(name), 95)}  ·  {n}  ·  checks {checks}  ·  {', '.join(owners[:2]) or 'Needs an owner'}"
        tl = next((m["link"] for m in ms if m["platform"] == "todoist" and "/task/" in (m.get("link") or "")), None)
        dash = f"{SITE}/group?name={urllib.parse.quote(c['place'] or '')}"
        lines = [f"**{n} {'miss' if n == 1 else 'misses'}{'' if counted else ' (old backlog, not counted)'}**  ·  "
                 f"**Whose miss:** {', '.join(owners) or 'Needs an owner'}  ·  **Category:** {c['cat']}  ·  **Open since:** {days} days",
                 f"[Open on the dashboard]({dash})" + (f"  ·  [Open in Todoist]({tl})" if tl else ""), ""]
        for m in ms:
            since = datetime.fromisoformat(m["since"].replace("Z", "+00:00")).astimezone(IST).strftime("%d %b %H:%M") if m["since"] else ""
            dup = " · counted once with the same client" if m.get("dup_of") else ""
            lines.append(f"- **{lab(m['check_no'])}** · {esc(short(m['title'], 150))}")
            lines.append(f"  whose miss: {esc(m['owner'] or '')} · since {since}{dup}")
            if m.get("detail"): lines.append(f"  {esc(short(m['detail'], 200))}")
            if m.get("link") and m["platform"] == "crm": lines.append(f"  [CRM card]({m['link']})")
        desc = "\n".join(lines)
        if len(desc) > 15000: desc = desc[:14800] + f"\n\n(the list continues on the dashboard: {dash})"
        prio = 4 if counted and days >= 3 else 3 if counted else 1          # Todoist 4 = red flag
        out[key] = {"board": c["board"], "col": c["col"], "cat": c["cat"], "content": title, "description": desc, "priority": prio,
                    "n": n, "counted": counted, "sort": (-n, name.lower())}
    col_n = defaultdict(int)
    for v in out.values(): col_n[(v["board"], v["col"])] += v["n"]
    def col_key(board, col):
        if board in ("todoist", BACKLOG): return (-col_n[(board, col)], 0, col)
        cat = col.split(" · ")[0]
        ci = order.index(cat) if cat in order and cat != "Unsorted" else (len(order) + 1 if cat == "Unsorted" else len(order))
        return (ci, -col_n[(board, col)], col)
    return out, rows, back, col_key


def counts(rows, back):
    n = defaultdict(int)
    for m in rows: n[m["platform"]] += 1
    n[BACKLOG] = len(back)
    return n


def main(dry=False):
    if not TOKEN: print("no TODOIST_API_TOKEN"); return
    con = db()
    con.executescript("""CREATE TABLE IF NOT EXISTS td_push (key TEXT PRIMARY KEY, task_id TEXT, project_id TEXT, section TEXT, hash TEXT, at TEXT);
                         CREATE TABLE IF NOT EXISTS td_push_board (cat TEXT PRIMARY KEY, project_id TEXT);""")
    want, rows, back, col_key = desired()
    total = len(rows)
    cnt = counts(rows, back)
    st = api(resource_types=json.dumps(["projects", "sections", "folders", "items"]))
    folder = next((f for f in st.get("folders", []) if f["name"] == FOLDER_NAME and not f.get("is_deleted")), None)
    if not folder: raise RuntimeError(f"Todoist folder '{FOLDER_NAME}' not found")
    projects = {p["id"]: p for p in st["projects"] if not p.get("is_deleted") and not p.get("is_archived")}
    old = dict(con.execute("SELECT cat, project_id FROM td_push_board").fetchall())
    cmds, plan = [], []
    if any(k not in BOARDS for k in old):
        # move from the first layout (one board per category) to the dashboard's layout: reuse those boards, clear their cards,
        # archive the ones left over (archived, not deleted: they can be brought back)
        reuse = [old[k] for k in ["Management Tasks", "Project Management"] + sorted(old) if k in old and old[k] in projects]
        reuse = list(dict.fromkeys(reuse))
        tracked = [r[0] for r in con.execute("SELECT task_id FROM td_push")]
        live = {i["id"] for i in st["items"] if not i.get("checked") and not i.get("is_deleted")}
        cmds += [cmd("item_delete", {"id": t}) for t in tracked if t in live]
        boards = {k: reuse[i] for i, k in enumerate(BOARDS) if i < len(reuse)}
        for pid in reuse[len(BOARDS):]:
            cmds.append(cmd("project_archive", {"id": pid})); plan.append(f"archive old board {projects[pid]['name']}")
        plan.append(f"move to the dashboard layout: reuse {len(boards)} boards, clear {len(cmds) - len(plan) + 1} old cards")
        if not dry:
            con.execute("DELETE FROM td_push"); con.execute("DELETE FROM td_push_board")
    else:
        boards = {k: v for k, v in old.items() if v in projects}
    new_tmp = []
    for k in BOARDS:
        name = f"{TITLE[k]} ({cnt.get(k, 0)})"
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
            print(f"  {TITLE[k]} ({cnt.get(k, 0)}): " + " | ".join(f"{c} {sum(v['n'] for v in want.values() if v['board'] == k and v['col'] == c)}" for c in cols))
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
    # a Summary card per board: the counts per column, like the dashboard's category chips
    now = datetime.now(IST).strftime("%d %b %Y, %H:%M IST")
    for k in BOARDS:
        bycol, bycat = defaultdict(int), defaultdict(int)
        for v in want.values():
            if v["board"] == k: bycol[v["col"]] += v["n"]; bycat[v["cat"]] += v["n"]
        head = (f"Old backlog: {cnt[BACKLOG]} items, listed once for cleanup, not counted  ·  updated {now}" if k == BACKLOG else
                f"{TITLE[k]}: {cnt.get(k, 0)} not done  ·  all platforms: {total}  ·  updated {now}")
        cats = "  ·  ".join(f"{c} {n}" for c, n in sorted(bycat.items(), key=lambda x: -x[1])) or "nothing missed here"
        cols = "\n".join(f"- {c}: {n}" for c, n in sorted(bycol.items(), key=lambda x: col_key(k, x[0])))
        want[f"{k}|{SUMMARY}|summary"] = {"board": k, "col": SUMMARY, "cat": "", "priority": 1, "n": 0, "counted": False, "sort": (-10**9, ""),
            "content": head,
            "description": (f"**By category:** {cats}\n\n**By column:**\n{cols}\n\n"
                            f"Same list as the dashboard's Not done page, {TITLE[k]} tab: {SITE}/?tab={k if k != BACKLOG else 'all'}\n"
                            f"One card per {UNIT[k]}; every miss on it is listed inside. Red flag = open 3 days or more. "
                            "Rewritten after every check run (every 30 min); do not edit.")}
    need = defaultdict(set)
    for v in want.values(): need[boards[v["board"]]].add(v["col"])
    tmpsec = {}
    colorder = {}
    for k in BOARDS:
        pid = boards[k]
        cols = [SUMMARY] + sorted(need[pid] - {SUMMARY}, key=lambda c: col_key(k, c))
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
        order_cmds.append(cmd("project_update", {"id": pid, "description":
            f"{TITLE[k]} tab of the IFA monitoring dashboard's Not done page, copied after every check run (every 30 min). "
            "Read only: the next run rewrites it. Red flag: open 3 days or more."}))
    send(order_cmds)
    # cards in the dashboard's order (most misses first)
    have = {r[0]: r[1:] for r in con.execute("SELECT key, task_id, project_id, section, hash FROM td_push")}
    live = {i["id"]: i for i in items if not i.get("checked") and not i.get("is_deleted")}
    cmds, adds, pos = [], {}, defaultdict(int)
    for key, v in sorted(want.items(), key=lambda kv: kv[1]["sort"]):
        pid = boards[v["board"]]; sid = sections[pid][v["col"]]
        pos[sid] += 1
        h = hashlib.md5(json.dumps([v["content"], v["description"], v["priority"], pid, v["col"], pos[sid]]).encode()).hexdigest()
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
    run(con, "todoist_push", ok, f"{len(want) - len(BOARDS)} cards for {in_cards} of {total} misses; {len(adds)} written, {len(gone)} ticked off"
        + ("" if ok else " MISMATCH"))
    con.commit(); con.close()
    print(f"cards {len(want) - len(BOARDS)}, misses in cards {in_cards} of {total}, written {len(adds)}, ticked off {len(gone)}, removed {len(stray)}")


def test():
    """Compare Todoist with the dashboard: board names against the dashboard's tabs, then every miss against its card."""
    rows, back = dashboard()
    cnt = counts(rows, back)
    fails = []
    try:
        h = urllib.request.urlopen("http://127.0.0.1:8099/?tab=all&cat=all", timeout=60).read().decode()
        tabs = {k: a or b for k, a, b in re.findall(r'href="/\?tab=([a-z]+)[^"]*"[^>]*>[A-Za-z]+(?: \((\d+)\)|<span>(\d+)</span>)', h)}
        for p in PLAT:
            if int(tabs.get(p, -1)) != cnt[p]: fails.append(f"dashboard tab {PLAT[p]} shows {tabs.get(p)}, data says {cnt[p]}")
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
        want = f"{TITLE[k]} ({cnt.get(k, 0)})"
        if k not in boards or proj.get(boards[k], {}).get("name") != want: fails.append(f"board name: want {want}, have {proj.get(boards.get(k), {}).get('name')}")
    found = defaultdict(int)
    for m, bl in [(m, False) for m in rows] + [(m, True) for m in back]:
        b, col, _ = placement(m, bl)
        it = items.get(keys.get(card_key(m, bl)))
        where = f"{TITLE[b]} / {col} / {m['place']} / {lab(m['check_no'])}"
        if not it: fails.append("no card: " + where); continue
        if it["project_id"] != boards.get(b): fails.append("wrong board: " + where); continue
        if secs.get(it.get("section_id")) != col: fails.append(f"wrong column ({secs.get(it.get('section_id'))}): " + where); continue
        if esc(short(m["title"], 150)) not in (it.get("description") or ""): fails.append("miss not written in the card: " + where); continue
        found[b] += 1
    extra = [i for i in items.values() if i["project_id"] in boards.values() and i["id"] not in set(keys.values())]
    if extra: fails.append(f"{len(extra)} cards on the boards that this sync did not write")
    print(f"{'Board':<14}{'dashboard':>10}{'found in Todoist':>18}")
    for k in BOARDS: print(f"{TITLE[k]:<14}{cnt.get(k, 0):>10}{found[k]:>18}")
    print(f"{'Total counted':<14}{len(rows):>10}{sum(found[p] for p in PLAT):>18}")
    print(f"problems: {len(fails)}")
    for f in fails[:30]: print("  " + f)
    return not fails


if __name__ == "__main__":
    if "--test" in sys.argv: sys.exit(0 if test() else 1)
    main(dry="--dry-run" in sys.argv)
