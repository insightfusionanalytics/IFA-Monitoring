"""Board view: every counted miss is on the board exactly once, with the same details as the list, and one name per person."""
import os, sys, sqlite3, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
os.environ.setdefault("COLLECTOR_DB", os.path.join(tempfile.mkdtemp(), "t.db")); os.environ.setdefault("COLLECTOR_SECRET", "x"); os.environ.setdefault("WHATSAPP_INGEST_KEY", "x")
import app

def miss(i, no, plat, place, title, owner, link="", since="2026-12-20T05:00:00Z"):
    return dict(id=i, check_no=no, platform=plat, place=place, title=title, detail="d" + i, evidence="e" + i, owner=owner, since=since, link=link,
                kind="miss", dup_of=None, owner_why="w" + i, category="Sales")

def cards(rows, monkeypatch):
    con = sqlite3.connect(":memory:"); con.row_factory = sqlite3.Row
    con.executescript("CREATE TABLE td_items(id,content,due_date,is_recurring,project_id,section_id,responsible_uid);CREATE TABLE td_projects(id,name);"
                      "CREATE TABLE td_sections(id,name);CREATE TABLE td_users(id,name);CREATE TABLE places(platform,name,label);"
                      "INSERT INTO td_items VALUES('A1','Send file','2026-12-19',0,NULL,NULL,NULL);")
    monkeypatch.setattr(app, "db", lambda: con)
    return app.board_cards(app.set_persons(rows), {})

ROWS = lambda: [miss("1", 24, "todoist", "P", "Date moved: Send file", "Rhea", "https://app.todoist.com/app/task/A1"),
                miss("2", 31, "todoist", "P", "Past its due date: Send file", "Rhea Doer", "https://app.todoist.com/app/task/A1"),
                miss("3", 10, "whatsapp", "Chat", "No reply", "Insight Fusion Analytics (shared login)"), miss("4", 11, "whatsapp", "Chat", "Quiet", "Insight Fusion Analytics"),
                miss("5", 4, "crm", "Chat", "Lead not in the CRM", "")]

def test_every_miss_once_with_its_details(monkeypatch):
    c = cards(ROWS(), monkeypatch); got = [m for x in c for m in x["m"]]
    assert sorted(m["id"] for m in got) == list("12345") and len(c) == 3          # one task, one chat, one CRM client
    assert all(m["d"] == "d" + m["id"] and m["e"] == "e" + m["id"] and m["w"] == "w" + m["id"] for m in got)

def test_one_name_per_person(monkeypatch):
    p = {m["id"]: m["p"] for x in cards(ROWS(), monkeypatch) for m in x["m"]}
    assert p == {"1": "Rhea Doer", "2": "Rhea Doer", "3": "Shared login", "4": "Shared login", "5": "Needs an owner"}

def test_todoist_plan_is_the_dashboard(monkeypatch):
    """Every card of the dashboard is planned on Todoist once, in the category · platform column, with one label per person and every miss inside."""
    import todoist_push as T
    c = cards(ROWS(), monkeypatch); monkeypatch.setattr(T, "dashboard", lambda: (c, []))
    want, live, back, cols, cnt = T.plan()
    assert set(want) == {x["k"] for x in c} and cnt[T.MAIN] == len(c) == app.nd_tasks(ROWS()) and cnt[T.BACKLOG] == 0
    assert sum(v["description"].count("Why is this not done?") for v in want.values()) == 5
    assert cols[T.MAIN] == ["Sales · WhatsApp", "Sales · Todoist", "Sales · CRM"]
    assert {tuple(v["labels"]) for v in want.values()} == {("Rhea_Doer",), ("Shared_login",), ("Needs_an_owner",)}

def test_more_than_300_open_a_second_board():
    import todoist_push as T
    mk = lambda cat, n: [{"cat": cat, "p": "crm"} for _ in range(n)]
    assert T.split(mk("Sales", 200) + mk("Hiring", 80)) == {"Sales · CRM": "main", "Hiring · CRM": "main"}
    assert sorted(set(T.split(mk("Sales", 200) + mk("Hiring", 120)).values())) == ["main", "main2"]

def test_short_column_names_are_the_same_on_both_sides():
    import todoist_push as T, pathlib, re
    js = (pathlib.Path(T.__file__).parent / "static" / "board.js").read_text()
    assert dict(re.findall(r"'([^']+)': '([^']+)'", re.search(r"var SHORT = \{(.*?)\}", js).group(1))) == T.SHORT
    assert T.column({"cat": "Project Management", "p": "todoist"}) == "PM · Todoist"
