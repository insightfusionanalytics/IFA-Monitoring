"""Phase 3 tests with a fake AI, so the safety rules are tested whatever the model says. Run: python3 tests/test_ai.py"""
import os, sys, json, tempfile
from datetime import datetime, timedelta, timezone
D = tempfile.mkdtemp()
os.environ.update(IFA_OLD_AI_FORCE="yes", COLLECTOR_DB=f"{D}/t.db", UPWORK_AGENT_DB=f"{D}/none.db", AI_SINCE="2026-12-01T00:00:00Z")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from common import db, upsert_place
import ai, rules

now = datetime.now(timezone.utc)
iso = lambda h: (now - timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%SZ")
fails = []
def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name); ok or fails.append(name)

con = db()
upsert_place(con, "whatsapp", "g1", "IFA - Client - Kay", "client", iso(1))
for i, (h, a, t) in enumerate([(50, "Client Kay", "Can you send the backtest report by Friday?"),
                               (49, "Anmol Pathak", "Sure, I will send the report tomorrow"),
                               (30, "Client Kay", "Also please share the zoom link for Monday"),
                               (2, "Client Kay", "Thanks, bye")]):
    con.execute("INSERT INTO wa_messages(id,chat_id,group_name,kind,time,who,text,author,from_me,mtype) VALUES(?,?,?,?,?,?,?,?,0,'chat')",
                (f"m{i}", "g1", "IFA - Client - Kay", "client", iso(h), "them", t, a))
con.commit()
rules.main()     # makes a "waiting" review item for "Thanks, bye"
c = db(); wid = c.execute("SELECT id FROM misses WHERE place_key='g1' AND rule LIKE 'reply_%'").fetchone(); c.close()
calls = []
def fake(answer):
    def f(prompt, log):
        calls.append(prompt); return answer(prompt)
    return f

ai.call_ai = fake(lambda p: {"items": [
    {"chat": "C1", "type": "promise", "quote": "I will send the report tomorrow", "said_by": "Anmol", "owner": "Anmol", "due": None,
     "status": "not_done", "done_quote": None, "confidence": 0.9, "why": "Report not sent"},
    {"chat": "C1", "type": "meeting", "quote": "please share the zoom link for Monday", "said_by": "Kay", "owner": "IFA", "due": None,
     "status": "not_done", "done_quote": None, "confidence": 0.5, "why": "Link not shared"},
    {"chat": "C1", "type": "request", "quote": "This sentence was never written", "status": "not_done", "confidence": 0.99},
    {"chat": "C1", "type": "request", "quote": "Also please share the zoom link", "status": "not_done", "confidence": 0.99, "owed_by_ifa": False},
    {"chat": "C9", "type": "request", "quote": "Can you send the backtest report", "status": "not_done", "confidence": 0.99},
    {"chat": "C1", "type": "deliverable", "quote": "Can you send the backtest report by Friday", "status": "done",
     "done_quote": "Here is the report (made up)", "confidence": 0.9}],
    "waiting": [{"id": wid[0] if wid else "x", "needs_reply": False, "confidence": 0.95, "why": "A goodbye"}]})
r = ai.main(); rules.main()
c = db()
I = {x["quote"][:20]: dict(x) for x in c.execute("SELECT * FROM ai_items")}
M = {x["id"]: dict(x) for x in c.execute("SELECT * FROM misses")}
check("one AI call for the chat, messages included", len(calls) == 1 and "Thanks, bye" in calls[0] and "(IFA)" in calls[0])
check("AI sees every waiting message, not only the last", "WAITING" in calls[0] and "zoom link for Monday" in calls[0].split("WAITING")[1])
check("made-up quote is dropped", not any("never written" in q for q in I))
check("unknown chat id is dropped; outside person's job is skipped", len(I) == 3)
check("confident not-done promise = not done on dashboard", any(m["rule"] == "ai_promise" and m["status"] == "open" and m["closed_at"] is None for m in M.values()))
check("low-confidence item = review, not a miss", any(m["rule"] == "ai_meeting" and m["status"] == "review" for m in M.values()))
check("'done' without real proof = review, not closed", I["Can you send the bac"]["status"] == "review")
check("goodbye judged 'no reply needed' closes the waiting item, with reason",
      wid and M[wid[0]]["closed_at"] is not None and "No reply needed" in M[wid[0]]["close_reason"])
check("evidence is the exact quote", any(m["evidence"] == "I will send the report tomorrow" for m in M.values()))
check("dashboard notes say who acts and confidence", any("AI confidence 90%" in (m["detail"] or "") for m in M.values()))
# a later message shows it done -> update closes it
c.execute("INSERT INTO wa_messages(id,chat_id,group_name,kind,time,who,text,author,from_me,mtype) VALUES('m9','g1','IFA - Client - Kay','client',?,'team','Attached the report as promised','Anmol Pathak',0,'chat')", (iso(0.5),))
c.commit()
pid = next(x["id"] for x in I.values() if x["type"] == "promise")
calls.clear()
ai.call_ai = fake(lambda p: {"updates": [{"id": pid, "status": "done", "done_quote": "Attached the report as promised", "confidence": 0.9}]})
ai.main()
c = db()
check("only chats with new messages are read again", len(calls) == 1 and "OPEN " + pid in calls[0])
m = c.execute("SELECT closed_at, close_reason FROM misses WHERE id=?", ("ai" + pid,)).fetchone()
check("done with real proof = closed, reason quotes the proof", m[0] is not None and "Attached the report" in m[1])
# no new messages -> no AI call at all
calls.clear(); ai.main()
check("nothing new = no AI call (saves the Groq limit)", calls == [])
# pending past due becomes not done without any AI call
c.execute("INSERT INTO ai_items(id,platform,place_key,place_name,place_kind,type,quote,quote_time,status,confidence,first_seen,updated_at) "
          "VALUES('p1','whatsapp','g1','IFA - Client - Kay','client','promise','will call you at 5',?, 'pending',0.9,?,?)", (iso(30), iso(30), iso(30)))
c.commit(); ai.main()
c = db()
check("pending promise 24 h old with no due time = review (no proof it was missed)", c.execute("SELECT status FROM misses WHERE id='aip1'").fetchone()[0] == "review")
c.execute("INSERT INTO ai_items(id,platform,place_key,place_name,place_kind,type,quote,quote_time,due,status,confidence,first_seen,updated_at) "
          "VALUES('p2','whatsapp','g1','IFA - Client - Kay','client','promise','will send the deck by noon',?,?,'pending',0.9,?,?)",
          (iso(30), (now - timedelta(hours=3)).astimezone(rules.IST).strftime('%Y-%m-%d %H:%M'), iso(30), iso(30)))
c.commit(); ai.main(); c = db()
check("pending promise past its stated due time = not done", c.execute("SELECT status FROM misses WHERE id='aip2'").fetchone()[0] == "open")
check("rule checks never close AI items", (rules.main() or True) and c.execute("SELECT closed_at FROM misses WHERE id='aip2'").fetchone()[0] is None)
# todoist: task already overdue by rules -> AI comment item not repeated; only newest comment per task
c.execute("INSERT INTO misses(id,platform,place_key,rule,status,link,first_seen,last_seen) VALUES('r1','todoist','proj','overdue','open','https://app.todoist.com/app/task/T9',?,?)", (iso(1), iso(1)))
for i, q in enumerate(["walkthrough due Saturday, share it", "please confirm walkthrough today"]):
    c.execute("INSERT INTO ai_items(id,platform,place_key,place_name,place_kind,type,quote,quote_time,status,confidence,first_seen,updated_at) "
              "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (f"t{i}", "todoist", "T9" if i == 0 else "T8", "P › task", "internal", "request", q, iso(40 - i), "not_done", 0.9, iso(1), iso(1)))
c.execute("INSERT INTO ai_items(id,platform,place_key,place_name,place_kind,type,quote,quote_time,status,confidence,first_seen,updated_at) "
          "VALUES('t2','todoist','T8','P › task','internal','request','older nudge on the same task',?,'not_done',0.9,?,?)", (iso(60), iso(1), iso(1)))
c.commit(); ai.main(); c = db()
check("AI item on a task already listed as overdue = not repeated", c.execute("SELECT count(*) FROM misses WHERE id='ait0' AND closed_at IS NULL").fetchone()[0] == 0)
check("one AI item per Todoist task (newest comment)", c.execute("SELECT count(*) FROM misses WHERE id IN ('ait1','ait2') AND closed_at IS NULL").fetchone()[0] == 1)
# AI mistakes seen in the dry run, caught by code
c.execute("INSERT INTO wa_messages(id,chat_id,group_name,kind,time,who,text,author,from_me,mtype) VALUES('m20','g1','IFA - Client - Kay','client',?,'team','Kindly send me your email address please','Anmol Pathak',0,'chat')", (iso(0.04),))
c.execute("INSERT INTO wa_messages(id,chat_id,group_name,kind,time,who,text,author,from_me,mtype) VALUES('m21','g1','IFA - Client - Kay','client',?,'team','Hi everyone, the onboarding recording is ready: [link: drive.google.com]','Anmol Pathak',0,'chat')", (iso(0.03),))
c.execute("INSERT INTO wa_messages(id,chat_id,group_name,kind,time,who,text,author,from_me,mtype) VALUES('m22','g1','IFA - Client - Kay','client',?,'team','I will send the final deck on 30 Dec','Anmol Pathak',0,'chat')", (iso(0.02),))
c.commit()
fut = (now + timedelta(days=5)).astimezone(rules.IST).strftime('%Y-%m-%d %H:%M')
ai.call_ai = fake(lambda p: {"items": [
    {"chat": "C1", "type": "request", "quote": "Kindly send me your email address", "status": "not_done", "confidence": 0.9},
    {"chat": "C1", "type": "deliverable", "quote": "the onboarding recording is ready", "status": "not_done", "confidence": 0.9},
    {"chat": "C1", "type": "promise", "quote": "I will send the final deck on 30 Dec", "due": fut, "status": "not_done", "confidence": 0.9}]})
ai.main(); c = db()
q = lambda s: c.execute("SELECT count(*) FROM misses WHERE evidence LIKE ? AND closed_at IS NULL", (f"%{s}%",)).fetchone()[0]
check("IFA asking a client to do something = not IFA's miss", q("Kindly send me your email") == 0)
check("a message that is itself the delivery = not a miss", q("recording is ready") == 0)
check("due date still in the future = not a miss yet", q("final deck on 30 Dec") == 0)
# broken answers from the model never crash the run
ai.call_ai = fake(lambda p: {"items": ["oops", {"chat": "C1", "type": "promise", "quote": 5}], "updates": "x", "waiting": None})
c.execute("INSERT INTO wa_messages(id,chat_id,group_name,kind,time,who,text,author,from_me,mtype) VALUES('m10','g1','IFA - Client - Kay','client',?,'them','ok noted','Client Kay',0,'chat')", (iso(0.01),)); c.commit()
try: ai.main(); ok = True
except Exception as e: ok = False; print(e)
check("odd-shaped AI answer is ignored, no crash", ok)
def bad(p, log): raise ai.BadBatch("json_validate_failed")
ai.call_ai = bad
c.execute("INSERT INTO wa_messages(id,chat_id,group_name,kind,time,who,text,author,from_me,mtype) VALUES('m11','g1','IFA - Client - Kay','client',?,'them','one more','Client Kay',0,'chat')", (iso(0.001),)); c.commit()
r = ai.main()
check("a rejected batch is skipped and retried next run", "1 batches skipped" in r and "0 chats checked" in r)
print(f"\n{len(fails)} failed" if fails else "\nall passed"); sys.exit(1 if fails else 0)
