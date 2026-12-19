"""Run: python3 -m pytest -q tests  (uses a temporary database and made-up Todoist data, never the real ones)."""
import json
import os
import re
import tempfile
from datetime import datetime, timezone

TMP = tempfile.mkdtemp()
os.environ["IFA_MONITOR_DB"] = os.path.join(TMP, "test.db")
os.environ["COOKIE_SECURE"] = "0"
os.environ["TODOIST_API_TOKEN"] = "fake"

from fastapi.testclient import TestClient  # noqa: E402

from app import auth, db, monitor, report, todoist  # noqa: E402
from app.main import app  # noqa: E402

NOW = datetime(2026, 12, 18, 12, 0, 0, tzinfo=timezone.utc)   # 17:30 India time
monitor.now_utc = lambda: NOW   # pages and summaries see the same clock as the made-up data

db.init()
with db.tx() as con:
    for pid, name, tid in [(1, "Anmol Pathak", "100"), (2, "Mohanapriya Balachandran", "200"), (3, "Chirag Pandya", "300")]:
        con.execute("INSERT INTO people(id,name,todoist_id) VALUES(?,?,?)", (pid, name, tid))
    con.execute("INSERT INTO users(username,display_name,role,pw_hash,person_id,must_change_pw) VALUES('anmol','Anmol Pathak','admin',?,1,0)",
                (auth.hash_pw("Admin-Pass-2026"),))
    con.execute("INSERT INTO users(username,display_name,role,pw_hash,person_id,must_change_pw) VALUES('mp','Mohanapriya','employee',?,2,0)",
                (auth.hash_pw("Member-Pass-2026"),))


def item(id, content, resp, due, project="P1", recurring=False, added="2026-12-10T08:00:00Z"):
    return {"id": id, "content": content, "project_id": project, "responsible_uid": resp, "assigned_by_uid": "100" if resp else None,
            "added_by_uid": "100", "added_at": added, "checked": False, "is_deleted": False, "priority": 2,
            "due": ({"date": due, "is_recurring": recurring, "string": due} if due else None)}


STATE1 = {
    "user": {"id": "100", "full_name": "Anmol P", "email": "a@x"},
    "collaborators": [{"id": "200", "full_name": "Mohana", "email": "m@x"}, {"id": "300", "full_name": "chiragp", "email": "c@x"}],
    "projects": [{"id": "P1", "name": "Sales Blueprint"}, {"id": "P2", "name": "Task Bot — Test"}],
    "items": [
        item("t1", "Send proposal to Lee", "200", "2026-12-17"),                      # date only, day passed: missed
        item("t2", "Client call notes", "300", "2026-12-18T10:00:00"),                # 10:00 India, passed at 17:30: missed
        item("t3", "Evening WhatsApp check", "200", "2026-12-18T20:00:00"),           # later today: not late yet
        item("t4", "Bot test", "200", "2026-12-17", project="P2"),                    # test project: not counted
        item("t5", "Nobody's task", None, "2026-12-16"),                              # no assignee: not counted
        item("t6", "Daily hiring check", "200", "2026-12-19", recurring=True),
    ],
}


def ev(id, task, typ, at, by, **x):
    return {"id": id, "object_id": task, "event_type": typ, "event_date": at, "initiator_id": by,
            "parent_project_id": x.pop("project", "P1"), "extra_data": x}


EVENTS1 = {
    "completed": [
        ev("e1", "t7", "completed", "2026-12-18T05:00:00Z", "300", content="Upload Loom", responsible_uid="300",
           completed_due_date="2026-12-18T18:29:59.000000Z", client="Todoist (Android)"),
        ev("e2", "t6", "completed", "2026-12-18T06:00:00Z", "200", content="Daily hiring check",
           completed_due_date="2026-12-17T18:29:59.000000Z", client="Todoist v12 (Windows)"),
        ev("e3", "t8", "completed", "2026-12-18T07:00:00Z", "100", content="CRM cleanup", responsible_uid="100",
           completed_due_date="2026-12-18T03:30:00.000000Z", client="curl/8.5.0"),
    ],
    "updated": [ev("u1", "t1", "updated", "2026-12-16T10:00:00Z", "100", content="Send proposal to Lee",
                   responsible_uid=200, last_responsible_uid=300)],
    "deleted": [],
}


def run_sync(state, events, now=NOW):
    return todoist.sync(fetch=lambda token="*": json.loads(json.dumps(state)), fetch_events=lambda k, since: events[k], now=now)


def client_for(user, pw):
    c = TestClient(app)
    r = c.post("/login", data={"username": user, "password": pw}, follow_redirects=False)
    assert r.status_code == 303, r.text
    return c


def csrf_of(c, path):
    return re.search(r'name="csrf" value="([^"]+)"', c.get(path).text).group(1)


# ---------------- Todoist sync and the rules ----------------

def test_01_first_sync_finds_misses_and_completions():
    r = run_sync(STATE1, EVENTS1)
    assert r["open_tasks"] == 6 and r["new_completions"] == 3
    with db.tx() as con:
        miss = {m["task_id"]: m for m in con.execute("SELECT * FROM td_misses")}
        # t1 and t2 overdue, t6 ticked late for 17 Dec, t8 ticked late. t3 not late, t4 test project, t5 unassigned.
        assert set(miss) == {"t1", "t2", "t6", "t8"}
        assert miss["t1"]["due_day"] == "2026-12-17" and miss["t1"]["outcome"] == "open"
        assert miss["t2"]["due_day"] == "2026-12-18" and miss["t2"]["responsible_uid"] == "300"
        assert miss["t6"]["outcome"] == "done_late" and miss["t6"]["due_day"] == "2026-12-17"
        comp = {c["task_id"]: c for c in con.execute("SELECT * FROM td_completions")}
        assert comp["t7"]["on_time"] == 1 and comp["t6"]["on_time"] == 0
        assert comp["t8"]["via"] == "script" and comp["t7"]["via"] == ""
        t1 = con.execute("SELECT * FROM td_tasks WHERE id='t1'").fetchone()
        assert t1["assigned_at"] == "2026-12-16 10:00:00"        # from the reassign event, not the creation time
        assert con.execute("SELECT monitored FROM td_projects WHERE id='P2'").fetchone()[0] == 0


def test_02_rerun_is_idempotent():
    r = run_sync(STATE1, EVENTS1)
    assert r["new_completions"] == 0
    with db.tx() as con:
        assert con.execute("SELECT COUNT(*) FROM td_misses").fetchone()[0] == 4
        assert con.execute("SELECT COUNT(*) FROM td_completions").fetchone()[0] == 3


def test_03_summary_for_the_day():
    with db.tx() as con:
        s = monitor.summary(con, "2026-12-18", "2026-12-19")
        assert s["300"]["missed"] == 1 and s["300"]["done"] == 1 and s["300"]["on_time_pct"] == 50
        assert s["200"]["done"] == 1 and s["200"]["late"] == 1 and s["200"]["due_left"] == 1
        assert s["200"]["overdue_now"] == 1                   # t1 from yesterday
        assert s["100"]["by_script"] == 1
        assert monitor.names(con)["300"] == "Chirag Pandya"   # People name wins over the Todoist profile name


def test_04_later_sync_closes_misses():
    st = json.loads(json.dumps(STATE1))
    st["items"] = [i for i in st["items"] if i["id"] != "t1"]            # t1 ticked
    for i in st["items"]:
        if i["id"] == "t2":
            i["due"] = {"date": "2026-12-20", "string": "20 Dec"}      # moved after it passed
    ev2 = {"completed": [ev("e9", "t1", "completed", "2026-12-18T13:00:00Z", "200", content="Send proposal to Lee",
                            completed_due_date="2026-12-17T18:29:59.000000Z", client="Todoist")],
           "updated": [], "deleted": []}
    run_sync(st, ev2, now=datetime(2026, 12, 18, 13, 5, tzinfo=timezone.utc))
    with db.tx() as con:
        m = {r["task_id"]: r for r in con.execute("SELECT * FROM td_misses")}
        assert m["t1"]["outcome"] == "done_late" and m["t1"]["outcome_at"] == "2026-12-18 13:00:00"
        assert m["t2"]["outcome"] == "moved"
        assert con.execute("SELECT state FROM td_tasks WHERE id='t1'").fetchone()[0] == "done"


def test_05_due_times():
    from app.timeutil import due_info
    assert due_info({"date": "2026-12-17"})[2].strftime("%H:%M:%S") == "18:29:59"      # 23:59:59 India
    assert due_info({"date": "2026-12-18T10:00:00"})[2].strftime("%H:%M") == "04:30"   # floating = India time
    assert due_info({"date": "2026-12-18T10:00:00Z"})[2].strftime("%H:%M") == "10:00"
    assert due_info(None) == (None, 0, None)


# ---------------- report ----------------

def test_06_report_text():
    text = report.build("2026-12-17")
    assert "Mohanapriya Balachandran" in text and "Send proposal to Lee" in text and "Missed: <b>2</b>" in text
    assert "Bot test" not in text and "Nobody" not in text
    assert "<script" not in report.build("2026-12-18")


def test_07_report_due_once_after_time():
    with db.tx() as con:
        db.set_setting(con, "report_time", "09:30")
        db.set_setting(con, "report_last_day", "")
        assert report.report_due(con, datetime(2026, 12, 18, 3, 0, tzinfo=timezone.utc)) is None     # 08:30 India
        assert report.report_due(con, datetime(2026, 12, 18, 4, 5, tzinfo=timezone.utc)) == "2026-12-17"
        db.set_setting(con, "report_last_day", "2026-12-17")
        assert report.report_due(con, datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc)) is None


# ---------------- pages and access ----------------

def test_08_admin_pages_render_with_data():
    c = client_for("anmol", "Admin-Pass-2026")
    for path in ["/admin", "/admin?day=2026-12-17", "/admin?day=garbage", "/admin/day", "/admin/day?day=2026-12-17", "/admin/people", "/admin/people?day=2026-12-17", "/admin/tasks", "/admin/tasks?show=missed&from=2026-12-01&to=2026-12-18",
                 "/admin/tasks?show=done&who=300", "/admin/tasks?show=due", "/admin/tasks?show=given", "/admin/tasks?show=open&project=P1",
                 "/admin/team", "/admin/team?month=2026-12", "/admin/team/200", "/admin/team/200?month=bad", "/admin/settings", "/admin/users", "/me"]:
        r = c.get(path)
        assert r.status_code == 200, path
    day = c.get("/admin/day?day=2026-12-17").text
    assert "Send proposal to Lee" in day and "Mohanapriya" in day
    home = c.get("/admin/people?day=2026-12-17").text
    assert "were missed" in home and "Send proposal to Lee" in home and "Behind" in home
    assert c.get("/admin/team/999").status_code == 404


def test_09_employee_cannot_see_monitoring():
    c = client_for("mp", "Member-Pass-2026")
    for path in ["/admin", "/admin/tasks", "/admin/team/300", "/admin/settings"]:
        assert c.get(path, follow_redirects=False).headers["location"] == "/me"
    r = c.get("/me")
    assert r.status_code == 200 and "Coming soon" in r.text and "Chirag" not in r.text


def test_10_csrf_required():
    c = client_for("anmol", "Admin-Pass-2026")
    assert c.post("/admin/settings", data={}).status_code == 400
    assert c.post("/admin/settings/projects", data={}).status_code == 400


def test_11_settings_and_projects():
    c = client_for("anmol", "Admin-Pass-2026")
    tok = csrf_of(c, "/admin/settings")
    r = c.post("/admin/settings", data={"csrf": tok, "report_time": "9am", "monitor_start": "2026-12-01", "grace_minutes": "0", "open_access": "on"})
    assert "Report time looks like" in r.text
    r = c.post("/admin/settings", data={"csrf": tok, "report_time": "21:00", "monitor_start": "2026-12-01", "grace_minutes": "30", "open_access": "on"})
    assert "Settings saved" in r.text
    r = c.post("/admin/settings/projects", data={"csrf": tok, "monitored": ["P1", "P2"]})
    assert "2 projects are monitored" in r.text
    run_sync(STATE1, {"completed": [], "updated": [], "deleted": []})
    with db.tx() as con:
        assert con.execute("SELECT COUNT(*) FROM td_misses WHERE task_id='t4'").fetchone()[0] == 1   # now counted
        db.set_setting(con, "report_time", "09:30")


def test_12_telegram_chats_need_admin_switch(monkeypatch):
    sent = []
    monkeypatch.setattr(report, "TG_TOKEN", "x")

    def fake_tg(method, **p):
        if method == "getUpdates":
            return {"result": [{"update_id": 5, "message": {"text": "/start", "chat": {"id": 42, "type": "private", "first_name": "Anmol"}}}]}
        sent.append((method, p))
        return {"ok": True}
    monkeypatch.setattr(report, "tg", fake_tg)
    report.poll_chats()
    with db.tx() as con:
        assert con.execute("SELECT reports FROM tg_chats WHERE chat_id='42'").fetchone()[0] == 0
        assert db.setting(con, "tg_offset") == "6"
    assert "switch on daily reports" in sent[0][1]["text"]
    assert report.send("2026-12-17") == 0                     # no chat switched on: nothing goes out
    c = client_for("anmol", "Admin-Pass-2026")
    tok = csrf_of(c, "/admin/settings")
    c.post("/admin/settings/telegram", data={"csrf": tok, "chat_id": "42", "action": "toggle"})
    assert report.send("2026-12-17") == 1
    assert sent[-1][1]["chat_id"] == "42" and sent[-1][1]["parse_mode"] == "HTML"


# ---------------- logins (unchanged from the first version) ----------------

def test_13_open_access_and_password_flow():
    a = client_for("anmol", "Admin-Pass-2026")
    tok = csrf_of(a, "/admin/users")
    r = a.post("/admin/users", data={"csrf": tok, "username": "chirag", "person_id": 3, "role": "employee"})
    assert "opens without a password" in r.text
    with db.tx() as con:
        uid = con.execute("SELECT id FROM users WHERE username='chirag'").fetchone()["id"]
    n = TestClient(app)
    assert "Chirag" in n.get("/login").text
    r = n.post("/login/open", data={"user_id": uid}, follow_redirects=False)
    assert r.status_code == 303 and n.get("/me").status_code == 200
    tok = csrf_of(n, "/account/password")
    r = n.post("/account/password", data={"csrf": tok, "new": "Chirag-Pass-2026", "again": "Chirag-Pass-2026"}, follow_redirects=False)
    assert "/login?u=chirag" in r.headers["location"]
    assert n.get("/me", follow_redirects=False).status_code == 303
    assert client_for("chirag", "Chirag-Pass-2026")
    with db.tx() as con:
        con.execute("UPDATE settings SET value='0' WHERE key='open_access'")
    assert "switched off" in TestClient(app).post("/login/open", data={"user_id": uid}).text
    with db.tx() as con:
        con.execute("UPDATE settings SET value='1' WHERE key='open_access'")


def test_14_lockout_after_five_wrong():
    c = TestClient(app)
    for _ in range(5):
        c.post("/login", data={"username": "mp", "password": "wrong"})
    assert "Too many wrong tries" in c.post("/login", data={"username": "mp", "password": "Member-Pass-2026"}).text
    with db.tx() as con:
        con.execute("UPDATE users SET locked_until=NULL, failed_logins=0 WHERE username='mp'")


def test_15_password_log_never_contains_password(monkeypatch):
    import app.main as m
    sent = []
    monkeypatch.setattr(m, "PW_LOG_URL", "https://example.invalid/hook")
    monkeypatch.setattr(m, "PW_LOG_SECRET", "s")
    monkeypatch.setattr(m.urllib.request, "urlopen", lambda req, timeout=0: sent.append(req.data) or __import__("io").BytesIO(b"{}"))
    monkeypatch.setattr(m.threading, "Thread", lambda target, daemon=True: type("T", (), {"start": lambda self: target()})())
    a = client_for("anmol", "Admin-Pass-2026")
    tok = csrf_of(a, "/admin/users")
    a.post("/admin/users", data={"csrf": tok, "username": "logcheck", "role": "employee", "password": "Secret-Pass-9999"})
    assert len(sent) == 1 and b"Secret-Pass-9999" not in sent[0]


def test_16_clear_old_monitoring_keeps_logins():
    with db.tx() as con:
        con.execute("CREATE TABLE IF NOT EXISTS findings(id INTEGER)")
        con.execute("CREATE TABLE IF NOT EXISTS checks(id INTEGER)")
        db.set_setting(con, "scan_last:upwork", "{}")
        db.set_setting(con, "default_owner:Email", "3")
    db.clear_old_monitoring()
    with db.tx() as con:
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "findings" not in tables and "checks" not in tables and "users" in tables and "td_tasks" in tables
        assert not con.execute("SELECT 1 FROM settings WHERE key LIKE 'scan_last:%' OR key LIKE 'default_owner:%'").fetchone()
        assert con.execute("SELECT COUNT(*) FROM users").fetchone()[0] >= 2


def test_17_incremental_sync_only_changes():
    with db.tx() as con:
        db.set_setting(con, "td_sync_token", "tok1")
        db.set_setting(con, "td_last_full", "2026-12-18 13:00:00")
    seen = []

    def fetch(token="*"):
        seen.append(token)
        return {"user": {}, "collaborators": [], "projects": [], "sync_token": "tok2", "full": False,
                "items": [dict(item("t3", "Evening WhatsApp check", "200", "2026-12-18T20:00:00"), checked=True)]}
    todoist.sync(fetch=fetch, fetch_events=lambda k, since: [], now=datetime(2026, 12, 18, 13, 10, tzinfo=timezone.utc))
    assert seen == ["tok1"]
    with db.tx() as con:
        assert con.execute("SELECT state FROM td_tasks WHERE id='t3'").fetchone()[0] == "gone"
        assert con.execute("SELECT state FROM td_tasks WHERE id='t5'").fetchone()[0] == "open"   # untouched, not swept
        assert db.setting(con, "td_sync_token") == "tok2"
