import json, os, sys, tempfile
os.environ["COLLECTOR_DB"] = os.path.join(tempfile.mkdtemp(), "c.db")
os.environ.setdefault("WHATSAPP_INGEST_KEY", "x"); os.environ.setdefault("COLLECTOR_SECRET", "x")
import pytest
from datetime import date
import commands as C, common, numbering

CARD = {}
SENT = []

def todo(path, commands=None):
    if commands is None:
        return {"results": [{"id": "7"}, {"id": "8"}]} if "collaborators" in path else dict(CARD[path.split("/")[1]])
    for kind, a in commands:
        SENT.append((kind, a)); c = CARD[a["id"]]
        if kind == "item_update": c.update({k: v for k, v in a.items() if k != "id"})
        if kind == "item_close": c["checked"] = True
        if kind == "item_uncomplete": c["checked"] = False

@pytest.fixture(autouse=True)
def base(monkeypatch):
    monkeypatch.setattr(C, "todo", todo); SENT.clear(); CARD.clear()
    con = common.db(); C.setup(con)
    for t in ("numbers",): con.execute("CREATE TABLE IF NOT EXISTS numbers(kind TEXT, no INTEGER, key TEXT, name TEXT, card_id TEXT)")
    for sql in ("CREATE TABLE IF NOT EXISTS v1_misses(id TEXT PRIMARY KEY, check_no INTEGER, platform TEXT, place TEXT, title TEXT, detail TEXT, owner TEXT, since TEXT, link TEXT, closed_at TEXT, kind TEXT, dup_of TEXT, num TEXT, nth INTEGER)",
                "CREATE TABLE IF NOT EXISTS v1_place_log(platform TEXT, key TEXT, place TEXT, check_no INTEGER, result TEXT, detail TEXT, at TEXT, item TEXT, miss_id TEXT, num TEXT, nth INTEGER)"): con.execute(sql)
    for t in ("numbers", "v1_misses", "v1_place_log", "v1_wrong", "cmd_log", "cmd_people", "cmd_pending", "cmd_invites", "td_items", "td_projects", "td_users"): con.execute(f"DELETE FROM {t}")
    con.execute("INSERT INTO numbers(kind,no,key,name,card_id) VALUES('W',45,'k','IFA - Client - Nadi - Stock','c1'),('T',283,'t1','',NULL),('W',46,'k2','IFA - Client - Otto',NULL)")
    con.execute("INSERT INTO td_projects(id,name,is_deleted) VALUES('p','CRM Workflow',0)")
    con.execute("INSERT INTO td_items(id,project_id,content,checked,is_deleted) VALUES('c1','p','Nadia Berg',0,0),('c2','p','Otto Lang',0,0),('c3','p','Otto Kern',0,0)")
    con.execute("INSERT INTO td_users(id,name) VALUES('7','Rhea Doer'),('8','oskarb'),('9','Not Member')")
    con.execute("INSERT INTO v1_misses(id,check_no,platform,place,title,kind,num,nth) VALUES('m1',14,'crm','IFA - Client - Nadi - Stock','Old client: crm card has no follow-up date','miss','W045',1)")
    con.execute("INSERT INTO v1_place_log(platform,check_no,result,miss_id) VALUES('crm',14,'not done','m1')")
    con.execute("INSERT INTO cmd_people(tg_id,name) VALUES('1','Rhea Doer'),('2','Sol Vane')"); con.commit(); con.close()
    CARD.update({"c1": {"id": "c1", "content": "Nadia Berg", "project_id": "p", "due": None, "description": "WhatsApp: A\nTelegram — MISSING\nNote: x", "responsible_uid": None},
                 "c2": {"id": "c2", "content": "Otto Lang", "project_id": "p", "due": None, "description": "", "responsible_uid": None},
                 "t1": {"id": "t1", "content": "Weekly call", "project_id": "p", "due": {"date": "2026-12-01", "string": "every monday", "is_recurring": True, "lang": "en"}, "description": "", "responsible_uid": None}})

def yes(text, who="1"):
    a, tok = C.message(who, text); assert tok, a
    assert not SENT, "nothing may be written before Yes"
    return C.answer(who, tok, True)

def test_strangers_and_links():
    assert "only for the IFA team" in C.message("99", "W045 date 5 Jan")[0]
    code = C.invite("Sol Vane"); assert "you are connected" in C.message("50", "/start " + code)[0]
    assert "already used" in C.message("51", "/start " + code)[0]          # one person, one time
    code = C.invite("Nadia Berg"); assert "This link is for Nadia Berg" in C.message("1", "/start " + code)[0]      # a connected person does not use up someone else's link
    assert "you are connected" in C.message("52", "/start " + code)[0] and "you are connected" not in C.message("1", "/start " + code)[0]

def test_date_and_undo():
    assert "Done" in yes("w45 date 2099-01-05") and CARD["c1"]["due"]["date"] == "2099-01-05"
    SENT.clear(); assert "Taken back" in yes("undo") and CARD["c1"]["due"] is None

def test_a_repeating_card_keeps_repeating():
    a, tok = C.message("1", "T0283 date 2099-01-05"); assert "already late" in a
    C.answer("1", tok, True); assert CARD["t1"]["due"] == {"date": "2099-01-05", "string": "every monday", "is_recurring": True, "lang": "en"}

def test_only_the_same_person_only_once_and_no_means_no():
    a, tok = C.message("1", "W045 date 2099-01-05")
    assert "no longer open" in C.answer("2", tok, True) and not SENT
    assert "nothing was changed" in C.answer("1", tok, False) and "no longer open" in C.answer("1", tok, True) and not SENT

def test_card_changed_in_between():
    a, tok = C.message("1", "W045 date 2099-01-05"); CARD["c1"]["due"] = {"date": "2099-02-02"}
    assert "changed in the meantime" in C.answer("1", tok, True) and not SENT
    CARD["c1"]["due"] = None; yes("W045 date 2099-01-05"); CARD["c1"]["due"] = {"date": "2099-03-03"}; SENT.clear()
    assert "Someone changed this card after you" in yes("undo") and not SENT

def test_lines_and_cards():
    yes("W045 line Telegram: none"); assert CARD["c1"]["description"] == "WhatsApp: A\nTelegram: none\nNote: x"
    SENT.clear(); assert "More than one card fits" in C.message("1", "W046 card Otto")[0]
    yes("W046 card Otto Lang"); assert CARD["c2"]["description"].strip() == "WhatsApp: IFA - Client - Otto"
    assert "has no CRM card" not in C.message("1", "W046 date 2099-01-01")[0]
    assert "\n".join(["WhatsApp: A", "WhatsApp: B", "Telegram — MISSING"]) == C.with_line("WhatsApp: A\nTelegram — MISSING", "WhatsApp: B")

def test_deadline_and_several_lines():
    CARD["t1"]["deadline"] = {"date": "2026-12-02", "lang": "en"}; a, tok = C.message("1", "T0283 date 2099-01-05"); assert "also has a deadline" in a
    yes("T0283 deadline 2099-01-06"); assert CARD["t1"]["deadline"]["date"] == "2099-01-06"; SENT.clear(); yes("undo"); assert CARD["t1"]["deadline"]["date"] == "2026-12-02"
    SENT.clear(); yes("W045 line Telegram: none; GitHub: https://github.com/x/y"); assert CARD["c1"]["description"] == "WhatsApp: A\nTelegram: none\nNote: x\nGitHub: https://github.com/x/y"
    assert C.fix({"check_no": 17, "title": "Card missing touch points: Telegram, GitHub"}, "C012") == "C012 line Telegram: none; GitHub: none"
    assert C.fix({"check_no": 31, "title": "Past its deadline 2026-12-02: x"}, "T1") == "T1 deadline 5 Jan" and C.fix({"check_no": 31, "title": "Past its due date 2026-12-02: the deadline list"}, "T1") == "T1 date 5 Jan"

def test_assign_and_done():
    yes("T0283 assign rhea"); assert CARD["t1"]["responsible_uid"] == "7"
    assert "not a member" in C.message("1", "T0283 assign not")[0] and "no one" in C.message("1", "T0283 assign zzz")[0]
    SENT.clear(); yes("T0283 done"); assert CARD["t1"]["checked"]; SENT.clear(); yes("undo"); assert not CARD["t1"]["checked"]
    assert "not completed from here" in C.message("1", "W045 done")[0]

def test_wrong_flag_stays_off_until_the_finding_changes():
    assert "add the reason" in C.message("1", "W045-SA-CR-01 wrong")[0]
    yes("W045-SA-CR-01 wrong: the card exists"); assert not SENT
    con = common.db(); assert con.execute("SELECT kind FROM v1_misses WHERE id='m1'").fetchone()[0] == "wrong"
    out = [{"id": "m1", "title": "Old client: crm card has no follow-up date", "kind": "miss"}]; log = [[0, 0, 0, 14, "not done", "", None, "m1"]]
    C.apply_wrong(con, out, log); assert out[0]["kind"] == "wrong" and log[0][4] == "wrong flag"
    out = [{"id": "m1", "title": "Old client: no crm card", "kind": "miss"}]; C.apply_wrong(con, out, []); assert out[0]["kind"] == "miss"; con.commit(); con.close()
    yes("undo"); con = common.db(); assert con.execute("SELECT kind FROM v1_misses WHERE id='m1'").fetchone()[0] == "miss"

def test_dates_and_strange_text():
    t = date(2026, 12, 28)                         # a Monday
    for s, d in (("5 jan", "2027-01-05"), ("Jan 5th", "2027-01-05"), ("tomorrow", "2026-12-29"), ("friday", "2027-01-01"), ("monday", "2027-01-04"), ("in 2 weeks", "2027-01-11"), ("30 December 2026", "2026-12-30")):
        assert C.parse_date(s, t) == d, s
    for s in ("31 feb", "soon", "2020-01-01", ""):
        with pytest.raises(C.Say): C.parse_date(s, t)
    for s in ("", "hello there", "W999 date 5 Jan", "W045 delete", "<b>x</b>", "'; DROP TABLE numbers;--", "W045 date", "W045 assign", "W045 card", "T0283 line"):
        assert C.message("1", s)[1] is None and not SENT, s

def test_list_says_each_name_once(monkeypatch):
    import app
    rows = [{"id": "a", "num": "T0001", "platform": "todoist", "place": "Board", "title": "Past its due date 2026-12-17: **Send the plan**", "person": "Rhea Doer", "since": "1"},
            {"id": "b", "num": "W002", "platform": "whatsapp", "place": "IFA - Client - Otto", "title": "Client not answered", "person": "Rhea", "since": "2"}]
    monkeypatch.setattr(app, "v1_data", lambda: None); monkeypatch.setattr(app, "nd_numbers", lambda d: (rows,)); monkeypatch.setattr(app, "set_persons", lambda r: None)
    a = C.message("1", "list")[0]; assert "<b>T0001</b> Send the plan\n   Past its due date 17 Dec\n" in a and "<b>W002</b> IFA - Client - Otto\n   Client not answered" in a and a.count("Send the plan") == 1

def test_the_team_group(monkeypatch):
    os.environ.setdefault("TELEGRAM_MONITOR_BOT_TOKEN", "x")
    import telegram_bot as B
    out = []; monkeypatch.setattr(B, "tg", lambda m, **p: out.append((m, p)))
    con = common.db(); con.execute("DELETE FROM state WHERE k='cmd_group'"); con.execute("INSERT INTO cmd_people(tg_id,name) VALUES('9','Ajinkya Dhumal')"); con.commit()
    G = {"id": -5, "type": "group", "title": "Team"}
    def send(text, i, first="Oskar", chat=G):
        out.clear(); u = {"message": {"text": text, "message_id": 3, "chat": chat, "from": {"id": i, "first_name": first}}}
        w = B.wants(con, u); con.commit()
        if w: B.handle(u)
        return out[-1][1] if out else None
    def tap(p, i, k=0, chat=G):
        out.clear(); B.handle({"callback_query": {"id": "q", "data": p["reply_markup"]["inline_keyboard"][0][k]["callback_data"], "from": {"id": i, "first_name": "Oskar"}, "message": {"message_id": 4, "chat": chat}}}); return out
    assert send("W045", 1) is None                                                             # not connected yet: silent
    assert "Only Ajinkya" in send("/connect", 1)["text"]
    assert "client group" in send("/connect", 9, chat={"id": -6, "type": "group", "title": "IFA - Client - Nadi"})["text"]
    assert "is connected" in send("/connect@ifa_monitoring_bot", 9)["text"]
    for t in ("hello team", "T0283 is ready, who can look?", "done", "the list is long", "ok 5 Jan"): assert send(t, 70) is None, t
    assert send("W045", 70, chat={"id": -6, "type": "group", "title": "Other"}) is None        # no other group
    p = send("W045 date 2099-01-05", 70); assert "Do this?" in p["text"] and p["reply_parameters"]["message_id"] == 3 and not SENT
    o = tap(p, 71); assert o[0][0] == "answerCallbackQuery" and "Only the person" in o[0][1]["text"] and len(o) == 1 and not SENT      # someone else taps
    o = tap(p, 70); assert "Done" in o[-1][1]["text"] and "Oskar" in o[-1][1]["text"] and CARD["c1"]["due"]["date"] == "2099-01-05"
    assert con.execute("SELECT who FROM cmd_log").fetchone()[0] == "Oskar"
    priv = {"id": 1, "type": "private"}; assert "only for the IFA team" in send("W045", 70, chat={"id": 70, "type": "private"})["text"]       # the group does not open the private chat
    p = send("W045 date 2099-02-05", 1, chat=priv); o = tap(p, 1, chat=priv); assert o[-1][1]["chat_id"] == "-5" and "in the private chat" in o[-1][1]["text"]
    assert C.team_name(con, {"id": 88, "first_name": "Sambhavi", "last_name": "S"}) == "Sambhavi Sabesan"
    B.wants(con, {"message": {"chat": G, "from": {"id": 1}, "migrate_to_chat_id": -100}}); assert C.group(con) == "-100"
    con.execute("DELETE FROM state WHERE k='cmd_group'"); con.commit()
