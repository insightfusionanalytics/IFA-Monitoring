"""Shared harness for the 'core' proofs: runs Ajinkya's v1.main() on a temp database with synthetic data.
Never writes in the repo. No network: TODOIST_API_TOKEN is empty (no Todoist calls) and ai_v1 is stubbed."""

import json, os, sys, sqlite3, tempfile, types
from datetime import datetime, timedelta, timezone

REPO = __import__("os").environ.get("IFA_REPO", __import__("os").getcwd())
IST = timezone(timedelta(hours=5, minutes=30))
D = tempfile.mkdtemp(prefix="core_")
CFG = {
    "boards": ["CRM Workflow", "Alpha Board", "Team Board"],
    "client_boards": {"zorvan": "Alpha Board"},
    "client_chats": [
        ["IFA - Client - Screener Build - Zorvan - Stock", "Group", "Project checks"],
        ["Zorvan Kade", "One to one", "Project checks"],
        ["Quill Ostrander", "One to one", "Project checks"],
        ["Brin Lead", "One to one", "Sales checks"],
        [
            "IFA - Client - Old Work - Pellam - Stock",
            "Group",
            "Follow up only (CRM card)",
        ],
    ],
}


def setup(cfg=None):
    os.environ.update(
        COLLECTOR_DB=f"{D}/c.db",
        UPWORK_AGENT_DB=f"{D}/agent.db",
        IFA_V1_CONFIG=f"{D}/cfg.json",
        TODOIST_API_TOKEN="",
    )
    with open(f"{D}/cfg.json", "w") as f:
        json.dump(cfg or CFG, f)
    sys.path.insert(0, REPO)
    stub = types.ModuleType("ai_v1")  # AI is another reviewer's area: stubbed, no Groq
    stub.run_ai = lambda con, c: "stubbed"
    stub.judge = lambda con, c, M, out: None
    stub.TYPES = {}
    sys.modules["ai_v1"] = stub
    import common

    con = common.db()
    a = sqlite3.connect(f"{D}/agent.db")
    a.execute(
        "CREATE TABLE IF NOT EXISTS rooms(room_id TEXT, contact TEXT, name TEXT, topic TEXT, first_message_at TEXT, stage TEXT)"
    )
    a.execute(
        "CREATE TABLE IF NOT EXISTS messages(room_id TEXT, created_at TEXT, sender TEXT, text TEXT, is_own INTEGER)"
    )
    a.commit()
    a.close()
    return con


NOW = datetime.now(timezone.utc)


def ago(h):
    return (NOW - timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%SZ")


def ist_day(days):
    return (NOW.astimezone(IST) - timedelta(days=days)).strftime("%Y-%m-%d")


_n = [0]


def wa(con, chat, author, text, h, me=False, who=None):
    _n[0] += 1
    con.execute(
        "INSERT INTO wa_messages(id,chat_id,group_name,kind,time,who,text,author,from_me,mtype) VALUES(?,?,?,?,?,?,?,?,?,'chat')",
        (
            f"m{_n[0]}",
            chat,
            "",
            "",
            ago(h),
            who or ("team" if me else "them"),
            text,
            author,
            int(me),
        ),
    )


def place(con, key, name, kind=None, category=None, first_seen=None):
    con.execute(
        "INSERT OR REPLACE INTO places(platform,key,name,auto_kind,kind,category,first_seen) VALUES('whatsapp',?,?,?,?,?,?)",
        (key, name, kind, kind, category, first_seen or ago(24 * 30)),
    )


def board(con, pid, name):
    con.execute(
        "INSERT OR REPLACE INTO td_projects VALUES(?,?,NULL,0,0,NULL)", (pid, name)
    )


def section(con, sid, pid, name):
    con.execute("INSERT OR REPLACE INTO td_sections VALUES(?,?,?,0)", (sid, pid, name))


def user(con, uid, name):
    con.execute("INSERT OR REPLACE INTO td_users VALUES(?,?,NULL)", (uid, name))


def item(
    con,
    iid,
    pid,
    content,
    due=None,
    deadline=None,
    who=None,
    rec=0,
    section=None,
    added=None,
    parent=None,
    desc="",
    due_string=None,
    added_by="u_add",
):
    con.execute(
        "INSERT OR REPLACE INTO td_items(id,project_id,section_id,parent_id,content,responsible_uid,added_by_uid,priority,due_date,due_string,"
        "is_recurring,checked,is_deleted,added_at,updated_at,labels,description,deadline) VALUES(?,?,?,?,?,?,?,1,?,?,?,0,0,?,?,'[]',?,?)",
        (
            iid,
            pid,
            section,
            parent,
            content,
            who,
            added_by,
            due,
            due_string,
            rec,
            added or ago(24 * 40),
            added or ago(24 * 40),
            desc,
            deadline,
        ),
    )


def run_v1():
    import v1

    v1.main()
    import common

    con = common.db()
    rows = [dict(r) for r in con.execute("SELECT * FROM v1_misses")]
    return con, rows


def show(label, rows):
    print(f"  {label}:")
    for r in rows:
        print(
            f"    check {r['check_no']} kind={r.get('kind')} place={r['place']!r} title={r['title']!r} owner={r['owner']!r} closed={r['closed_at']}"
        )
    if not rows:
        print("    (none)")
