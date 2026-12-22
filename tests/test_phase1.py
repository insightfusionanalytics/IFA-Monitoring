"""Phase 1 tests: source health, place status, checklist matching, sign-in. Run: python3 tests/test_phase1.py"""
import os, sys, json, tempfile
from datetime import datetime, timedelta, timezone
D = tempfile.mkdtemp()
os.environ.update(COLLECTOR_DB=f"{D}/t.db", WHATSAPP_INGEST_KEY="k", COLLECTOR_SECRET="s", COOKIE_SECURE="0")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from common import db, upsert_place, run
import coverage, app

now = datetime.now(timezone.utc)
iso = lambda d: d.strftime("%Y-%m-%dT%H:%M:%SZ")
fails = []
def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok: fails.append(name)

con = db()
# sources: whatsapp fresh, telegram stale, todoist failed, upwork fresh but agent stale
run(con, "whatsapp", True, "x"); run(con, "upwork", True, "x")
con.execute("UPDATE runs SET at=? WHERE source='upwork'", (iso(now),))
con.execute("INSERT INTO runs VALUES('telegram',?,1,'x')", (iso(now - timedelta(minutes=40)),))
run(con, "todoist", False, "boom")
con.execute("INSERT OR REPLACE INTO state VALUES('upwork_synced_at',?)", (iso(now - timedelta(hours=5)),))
con.commit()
h = {x["platform"]: x for x in coverage.health(con, now)}
check("whatsapp without chat list is flagged", not h["whatsapp"]["ok"] and "chat list" in h["whatsapp"]["why"])
con.execute("INSERT OR REPLACE INTO state VALUES('wa_places_at',?)", (iso(now),)); con.commit()
h = {x["platform"]: x for x in coverage.health(con, now)}
check("whatsapp fresh = ok", h["whatsapp"]["ok"])
check("telegram 40 min old = problem", not h["telegram"]["ok"])
check("todoist failed run = problem", not h["todoist"]["ok"] and "boom" in h["todoist"]["why"])
check("upwork agent 5 h stale = problem", not h["upwork"]["ok"] and "agent" in h["upwork"]["why"])

# places
upsert_place(con, "whatsapp", "a@g.us", "IFA - Client - A", "client", iso(now - timedelta(hours=2)))
upsert_place(con, "whatsapp", "b@c.us", "Someone", "direct", iso(now - timedelta(days=1)))
upsert_place(con, "whatsapp", "c@c.us", "Old contact", "direct", iso(now - timedelta(days=40)))
upsert_place(con, "whatsapp", "d@g.us", "IFA - Client - Gone", "client", iso(now - timedelta(days=1)))
con.execute("UPDATE places SET last_seen=? WHERE key='d@g.us'", (iso(now - timedelta(days=1)),))
upsert_place(con, "telegram", "-1", "IFA - Int - Product Dev - Claude", "internal", None, {"bot_status": "member"})
upsert_place(con, "telegram", "-2", "IFA - Int - Strategy Dev - Claude", "internal", iso(now), {"bot_status": "left"})
upsert_place(con, "todoist", "p", "Project", "project", None, {"open_tasks": 0})
upsert_place(con, "upwork", "r", "Client room", "clients", iso(now - timedelta(days=30)), {"messages": 3})
con.commit()
R = {r["key"]: r for r in coverage.places(con, now)}
check("active client group = reading", R["a@g.us"]["status"] == "ok")
check("active direct chat = needs a decision", R["b@c.us"]["status"] == "decide")
check("inactive unsorted chat = inactive, no decision", R["c@c.us"]["status"] == "quiet")
check("chat gone from WhatsApp list = not read", R["d@g.us"]["status"] == "bad")
check("telegram never-messaged group = reading", R["-1"]["status"] == "ok")
check("telegram bot removed = not read", R["-2"]["status"] == "bad")
check("todoist project with no open tasks = reading, quiet", R["p"]["status"] == "quiet")
check("upwork room silent 30 days = inactive", R["r"]["status"] == "quiet")
con.execute("UPDATE places SET kind='not_ifa' WHERE key='b@c.us'"); con.commit()
R = {r["key"]: r for r in coverage.places(con, now)}
check("admin 'not IFA work' = left out", R["b@c.us"]["status"] == "off")
E = {e["name"]: e for e in coverage.expected(list(R.values()))}
check("checklist place matched by title", E["Telegram: Product Dev"]["state"] == "ok")
check("checklist place with bot removed = not read", E["Telegram: Strategy Dev"]["state"] == "bad")
check("checklist place missing = not found", E["Telegram: Daily Report"]["state"] == "bad")
check("Loan Analysis left out", E["Telegram: Loan Analysis"]["state"] == "off")
check("project groups none marked = decide", E["Telegram: project groups (4)"]["state"] == "decide")

# WhatsApp intake: secrets masked, duplicates kept once
body = "\n".join([json.dumps({"type": "place", "chat_id": "z@g.us", "name": "IFA - Applicants - X", "is_group": True, "kind": "hiring", "last": int(now.timestamp())}),
                  json.dumps({"id": "w1", "chat_id": "z@g.us", "time": iso(now), "text": "password: hunter22 ok"}),
                  json.dumps({"id": "w1", "chat_id": "z@g.us", "time": iso(now), "text": "password: hunter22 ok"}), "not json"]).encode()
r = app.take_whatsapp(body)
c2 = db()
check("intake counts", r["received"] == 2 and r["places"] == 1)
check("duplicate message stored once", c2.execute("SELECT count(*) FROM wa_messages WHERE id='w1'").fetchone()[0] == 1)
check("password blanked", "hunter22" not in c2.execute("SELECT text FROM wa_messages WHERE id='w1'").fetchone()[0])
check("hiring group classified", c2.execute("SELECT auto_kind FROM places WHERE key='z@g.us'").fetchone()[0] == "hiring")

# sign-in
hp = app.hash_pw("correct horse 1")
check("password check right/wrong", app.check_pw("correct horse 1", hp) and not app.check_pw("nope", hp))
s = app.make_session("anmol")
check("session valid", app.read_session(s) == "anmol")
check("tampered session rejected", app.read_session(s.replace("anmol", "admin1")) is None)
print(f"\n{len(fails)} failed" if fails else "\nall passed"); sys.exit(1 if fails else 0)
