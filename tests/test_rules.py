"""Phase 2 rule tests with made-up data where the right answer is known. Run: python3 tests/test_rules.py"""
import os, sys, sqlite3, tempfile
from datetime import datetime, timedelta, timezone
D = tempfile.mkdtemp()
os.environ.update(COLLECTOR_DB=f"{D}/t.db", UPWORK_AGENT_DB=f"{D}/agent.db")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from common import db, upsert_place
import rules

now = datetime.now(timezone.utc)
iso = lambda h: (now - timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%SZ")
ist_date = lambda days: (now.astimezone(rules.IST) - timedelta(days=days)).strftime("%Y-%m-%d")
fails = []
def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name); ok or fails.append(name)

con = db()
def chat(key, name, kind, msgs):
    upsert_place(con, "whatsapp", key, name, kind, iso(0))
    for i, (h, author, text, me) in enumerate(msgs):
        con.execute("INSERT INTO wa_messages(id,chat_id,group_name,kind,time,who,text,author,from_me,mtype) VALUES(?,?,?,?,?,?,?,?,?, 'chat')",
                    (f"{key}{i}", key, name, kind, iso(h), "team" if me else "them", text, author, int(me)))
chat("c1", "IFA - Client - A", "client", [(30, "Client A", "Can you send the report?", False)])
chat("c2", "IFA - Client - B", "client", [(30, "Client B", "Can you send the report?", False), (29, "Anmol Pathak", "Sending today", False)])
chat("c3", "IFA - Client - C", "client", [(20, "Client C", "Any update?", False)])
chat("c4", "IFA - Client - D", "client", [(40, "Anmol Pathak", "Here it is", False), (30, "Client D", "Thanks a lot!", False)])
chat("c5", "IFA - Client - E", "client", [(5, "Client E", "Question?", False)])
chat("h1", "IFA - Applicants - X", "hiring", [(26, "Applicant", "When is the test?", False)])
chat("i1", "IFA - Int - Dev", "internal", [(50, "Someone", "Please do X", False)])
chat("d1", "+91 900", "direct", [(30, "Neha", "Interested in the trial project", False)])
chat("d2", "+91 901", "direct", [(30, "Neha", "hello", False), (29, "IFA (this phone)", "Hi!", True)])
chat("n1", "Personal", "direct", [(30, "Friend", "dinner?", False)])
con.execute("UPDATE places SET kind='not_ifa' WHERE key='n1'")
chat("c7", "IFA - Client - G", "client", [(40, "Anmol Pathak", "Report sent", False), (30, "Client G", "Thank you, guys. It's been a pleasure working with you", False)])
chat("c8", "IFA - Client - H", "client", [(30, "Client H", "Thanks! Can you also check the April data?", False)])
chat("c6", "IFA - Client - F", "client", [(50, "Chirag Pandya Upwork Algotrading", "Done", False), (30, "Client F", "One more thing please", False)])
# todoist
con.execute("INSERT INTO td_projects VALUES('p1','Client X',NULL,0,0,NULL)")
con.execute("INSERT INTO td_projects VALUES('p2','IFA — Client Project Template (Draft)',NULL,0,0,NULL)")
con.execute("INSERT INTO td_projects VALUES('p3','Telegram Bot — Test',NULL,0,0,NULL)")
upsert_place(con, "todoist", "p3", "Telegram Bot — Test", "project")
upsert_place(con, "todoist", "p1", "Client X", "project"); upsert_place(con, "todoist", "p2", "IFA — Client Project Template (Draft)", "project")
con.execute("INSERT INTO td_users VALUES('u1','Chirag',NULL)")
T = lambda i, p, due, rec=0, who=None, pr=1: con.execute(
    "INSERT INTO td_items(id,project_id,content,responsible_uid,priority,due_date,due_string,is_recurring,checked,is_deleted) VALUES(?,?,?,?,?,?,?,?,0,0)",
    (i, p, f"task {i}", who, pr, due, "every day" if rec else None, rec))
T("t1", "p1", ist_date(1), who="u1", pr=4)       # due yesterday: overdue
T("t2", "p1", ist_date(0))                      # due today (date only): not yet
T("t3", "p1", (now - timedelta(hours=2)).astimezone(rules.IST).strftime("%Y-%m-%dT%H:%M:%S"))  # due 2 h ago: overdue
T("t4", "p1", ist_date(1), rec=1)                # repeating, not done
T("t5", "p1", "2026-11-15")                      # before 1 Dec: backlog
T("t6", "p2", ist_date(3))                       # template project: left out
T("t7", "p1", ist_date(-2))                      # future
T("t8", "p3", ist_date(2))                       # test project: left out
con.commit()
# upwork agent db
a = sqlite3.connect(f"{D}/agent.db")
a.execute("CREATE TABLE messages(story_id TEXT, room_id TEXT, sender TEXT, text TEXT, created_at TEXT, is_own BOOLEAN)")
a.execute("INSERT INTO messages VALUES('s1','room_a','Hy H.','Can we talk?',?,0)", (iso(30),))
a.execute("INSERT INTO messages VALUES('s2','room_b','Bo O.','Proposal?',?,0)", (iso(30),))
a.execute("INSERT INTO messages VALUES('s3','room_b','Anmol P.','Yes',?,1)", (iso(29),))
a.execute("INSERT INTO messages VALUES('s4','room_c','Alex A.','Trial start?',?,0)", (iso(30),))
a.commit()
upsert_place(con, "upwork", "room_a", "Sam Example", "clients"); upsert_place(con, "upwork", "room_b", "Bo", "clients"); upsert_place(con, "upwork", "room_c", "Alex", "hiring")
con.commit(); con.close()

rules.main()
c = db(); M = {}
for r in c.execute("SELECT * FROM misses WHERE closed_at IS NULL"): M.setdefault(r["place_key"], []).append(dict(r))
st = lambda k: [m["status"] for m in M.get(k, [])]
check("client unanswered 30 h = not done, Critical", st("c1") == ["open"] and M["c1"][0]["severity"] == "Critical")
check("client answered = nothing", st("c2") == [])
check("client waiting 20 h = at risk", st("c3") == ["at_risk"])
check("client 'Thanks a lot!' 30 h = review, not a miss", st("c4") == ["review"])
check("client waiting 5 h = nothing yet", st("c5") == [])
check("applicant in hiring group 26 h = not done, High", st("h1") == ["open"] and M["h1"][0]["severity"] == "High")
check("client goodbye without a question = review", st("c7") == ["review"])
check("client thanks AND asks a question = not done", st("c8") == ["open"])
check("internal group = no reply rule", st("i1") == [])
check("unsorted direct chat 30 h = still checked, shown apart", st("d1") == ["unsorted"])
check("direct chat answered from this phone = nothing", st("d2") == [])
check("'not IFA work' chat = left out", st("n1") == [])
check("team member by WhatsApp name (Chirag ...) counts as IFA", st("c6") == ["open"] and "since" in M["c6"][0]["detail"])
todo = {m["title"].split(": ")[-1]: m for m in M.get("p1", [])}
check("Todoist due yesterday = overdue, P1 = Critical, assignee shown", "task t1" in todo and todo["task t1"]["severity"] == "Critical" and todo["task t1"]["assignee"] == "Chirag")
check("Todoist due today (no time) = not yet", "task t2" not in todo)
check("Todoist due 2 h ago = overdue", "task t3" in todo)
check("repeating task not done = flagged", "task t4" in todo and todo["task t4"]["rule"] == "recurring_missed")
check("overdue before 1 Dec = old backlog", "task t5" in todo and todo["task t5"]["backlog"] == 1)
check("template project left out", not M.get("p2"))
check("test project left out", not M.get("p3"))
check("future task = nothing", "task t7" not in todo)
check("Upwork client unanswered = not done, with link", st("room_a") == ["open"] and "upwork.com" in M["room_a"][0]["link"])
check("Upwork client answered = nothing", st("room_b") == [])
check("Upwork applicant unanswered = High", st("room_c") == ["open"] and M["room_c"][0]["severity"] == "High")
L = {(r["place_key"], r["check_name"][:5]): dict(r) for r in c.execute("SELECT * FROM check_log")}
check("checks log: answered client chat logged as fine, with who answered", L[("c2", "Reply")]["result"] == "ok" and "answered by Anmol" in L[("c2", "Reply")]["detail"])
check("checks log: unanswered chat logged as not done", L[("c1", "Reply")]["result"] == "not_done")
check("checks log: internal group logged as skipped", L[("i1", "Reply")]["result"] == "skipped")
check("checks log: future task logged as fine (not due)", L[("t7", "Done ")]["result"] == "ok")
check("checks log: template task logged as skipped", L[("t6", "Done ")]["result"] == "skipped")
# auto-close
c.execute("INSERT INTO wa_messages(id,chat_id,group_name,kind,time,who,text,author,from_me,mtype) VALUES('c1x','c1','IFA - Client - A','client',?,'team','Here you go','Ajinkya Dhumal',0,'chat')", (iso(1),))
c.execute("UPDATE td_items SET checked=1 WHERE id='t1'"); c.commit(); c.close()
rules.main()
c = db()
r1 = c.execute("SELECT closed_at, close_reason FROM misses WHERE place_key='c1'").fetchone()
check("reply sent = item closes by itself, with reason", r1[0] is not None and "Replied" in r1[1])
r2 = c.execute("SELECT closed_at FROM misses WHERE title LIKE '%task t1'").fetchone()
check("task ticked = item closes by itself", r2[0] is not None)
c.execute("UPDATE td_items SET checked=0 WHERE id='t1'"); c.commit(); c.close()
rules.main()
c = db()
check("task reopened = item comes back as not done", c.execute("SELECT closed_at FROM misses WHERE title LIKE '%task t1'").fetchone()[0] is None)
print(f"\n{len(fails)} failed" if fails else "\nall passed"); sys.exit(1 if fails else 0)
