"""Known-answer tests for v1.py (23 Dec audit APP-01): each test fails when its rule is broken.
Run from the repo folder:  python3 -m pytest -q tests/test_v1_rules.py
Runs v1.main() on a temporary database with made-up rows (tests/v1_harness.py); no network, nothing in the repo is changed."""
import os, sys, sqlite3
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("IFA_REPO", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import v1_harness as H

CFG = dict(H.CFG)
CFG["team_chats"] = [["Quill Ostrander", ""]]
con = H.setup(CFG)
import v1, rules                                   # noqa: E402  (imported after the harness set the environment)

# ---------------------------------------------------------------- data for the end-to-end run
G = "120363001@g.us"
H.place(con, G, "IFA - Client - Screener Build - Zorvan - Stock", "client")
H.place(con, "9100000002@c.us", "Quill Ostrander", "direct")
H.wa(con, G, "Zorvan", "Can you share the new screener output?", 30)
H.wa(con, G, "Dev Contractor Ravi", "Shared the output file in the drive folder, 240 rows", 29, who="team")
H.wa(con, "9100000002@c.us", "Quill Ostrander", "Pushed the branch, see PR 12", 24 * 10)
H.board(con, "pA", "Alpha Board"); H.board(con, "pC", "CRM Workflow"); H.board(con, "pT", "Team Board")
H.section(con, "sBL", "pA", "Backlog"); H.section(con, "sIR", "pA", "Internal Review"); H.section(con, "sRV", "pA", "Reviewed - sent to client")
H.user(con, "u1", "Rhea Doer"); H.user(con, "u2", "Omar Reviewer"); H.user(con, "u_add", "Ada Adder")
y = H.ist_day(1)
H.item(con, "late1", "pA", "Normal card due yesterday", due=y, who="u1")
H.item(con, "rep1", "pA", "Daily: send proposals", due=y, who="u1", rec=1, due_string="every day")
H.item(con, "dl1", "pA", "Deadline-only card", deadline=y, who="u1")
H.item(con, "noown", "pA", "Card with no owner", due=H.ist_day(-3), added=H.ago(48))
H.item(con, "blog", "pA", "Idea in backlog", section="sBL", added=H.ago(48))
H.item(con, "fresh", "pA", "Brand new card", added=H.ago(2))
H.item(con, "rev1", "pA", "Waiting for review", who="u2", section="sIR", due=H.ist_day(-2))
H.item(con, "rvd", "pA", "Already reviewed", who="u1", section="sRV", due=y)
con.commit(); con.close()
con, ROWS = H.run_v1()
OPEN = [r for r in ROWS if not r["closed_at"]]
def rows(no, key=None): return [r for r in OPEN if r["check_no"] == no and (key is None or key in (r["link"] or "") or key in (r["place"] or ""))]

# ---------------------------------------------------------------- reply rules (checks 5, 10, 13, 19)
def test_real_answer_with_thanks_counts_as_reply():
    assert v1.real_reply("Thanks, deployed the fix, please check")
    assert v1.real_reply("Ok, I have pushed the fix to the repo, please pull and run it again")
    assert v1.real_reply("Yes it's live")

def test_holding_reply_is_not_a_reply():
    for t in ("Let me look into this", "Will review and revert tomorrow", "We are looking into it", "okay I will amend it", "Ok", "Thanks", "👍"):
        assert not v1.real_reply(t), t

def test_request_with_thanks_still_needs_reply():
    for t in ("Thanks for the update. I need the final code by Friday", "Yes please go ahead and also send me the invoice",
              "Ok. The numbers in the report are wrong", "Thanks! Can you also check the April data?"):
        assert not rules.no_reply_needed(t), t

def test_pure_acknowledgement_needs_no_reply():
    for t in ("no worries", "Thanks a lot!", "Great, thank you!", "❤️", "🙌", "[sticker]"):
        assert rules.no_reply_needed(t), t

# ---------------------------------------------------------------- who is us
def test_team_name_is_whole_word():
    assert rules.is_team("Temi Oresanya", ["temi"])
    assert not rules.is_team("Artemis Client", ["temi"])

def test_extension_team_mark_is_used():
    assert not rows(10, "Zorvan - Stock"), "the contractor marked team by the extension answered in 1 h"

def test_team_chat_never_judged_as_client():
    assert not [r for r in OPEN if r["place"] == "Quill Ostrander"], "Quill is a team chat in the config"

# ---------------------------------------------------------------- Todoist 31 and 32
def test_31_overdue_normal_repeating_and_deadline():
    for key in ("late1", "rep1", "dl1"):
        assert rows(31, key), f"{key} is past its date and must be a check 31 miss"

def test_31_not_in_review_and_reviewed_column_is_not_review():
    assert not rows(31, "rev1"), "a card in Internal Review stops counting as late"
    assert rows(31, "rvd"), "'Reviewed - sent to client' is not an In Review column"

def test_32_no_owner_after_24h_but_not_backlog_or_fresh():
    assert rows(32, "noown") and rows(32, "noown")[0]["owner"] == "Ada Adder"
    assert not rows(32, "blog"), "Backlog cards may have no owner or date"
    assert not rows(32, "fresh"), "a card gets 24 hours"

def test_31_unassigned_shows_needs_an_owner():
    late_unassigned = [r for r in rows(31) if "nobody" in (r["detail"] or "")]
    assert all(r["owner"] == "Needs an owner" for r in late_unassigned)

def test_26_goes_to_current_assignee():
    r = rows(26, "rev1")
    assert r and r[0]["owner"] == "Omar Reviewer"

# ---------------------------------------------------------------- matching and counting
def test_dedupe_merges_only_the_same_item():
    a = v1.M(10, "whatsapp", "IFA - Client - Bot - Arlo - Crypto", ("a",), "t", "d", "Temi", "2026-12-18T10:00:00Z", client="arlo")
    b = v1.M(19, "upwork", "Arlo V.", ("b",), "t", "d", "Temi", "2026-12-19T10:00:00Z", client="arlo")
    v1.dedupe([a, b]); assert not a["dup_of"] and not b["dup_of"]
    c1 = v1.M(10, "whatsapp", "X", ("c",), "t", "d", "Temi", "2026-12-18T10:00:00Z", client="arlo")
    c2 = v1.M(13, "whatsapp", "X", ("d",), "t", "d", "Temi", "2026-12-18T10:00:00Z", client="arlo")
    v1.dedupe([c1, c2]); assert bool(c1["dup_of"]) != bool(c2["dup_of"])

def test_first_name_alone_is_not_a_crm_card():
    c = v1.Ctx(); c.wa_names = {}; c.card_by_key = {}; c.cards_named = {"arlo": [{"content": "(Arlo) Crypto bot build", "key": "arlo"}]}
    c.cards_named["arlo"].append({"content": "Arlo Stein", "key": "arlo"})
    assert v1.card_for(c, "Arlo Brandt") is None and v1.card_for(c, "IFA - Client - Bot Build - Arlo - Crypto") is None      # two people called Arlo
    c.cards_named["arlo"].pop()
    assert v1.card_for(c, "IFA - Client - Bot Build - Arlo - Crypto") is not None

def test_ai_off_by_default():
    assert v1.SETTINGS["ai_mode"][0] == "off"

def test_no_default_owner_24_dec():
    """24 Dec meeting: a name only when the source names one; otherwise 'Needs an owner', with the reason."""
    c = v1.Ctx(); c.wa_names = {}
    c.card_by_key = {}; c.cards_named = {"arlo": [{"content": "(Arlo) Crypto bot build", "key": "arlo", "owner": None, "section": "Active — Delivery"}]}
    o = v1.owner_of(c, "IFA - Client - Bot Build - Arlo - Crypto")
    assert o == "Needs an owner" and "no assignee" in o.why and "Arlo" in o.why
    c.cards_named["arlo"][0]["owner"] = "Rhea Doer"
    o = v1.owner_of(c, "IFA - Client - Bot Build - Arlo - Crypto")
    assert o == "Rhea Doer" and "Assignee of the client's CRM card" in o.why
    o = v1.owner_of(c, "IFA - Client - Other Job - Zed - Stock")
    assert o == "Needs an owner" and "No CRM card matches" in o.why
    m = v1.M(10, "whatsapp", "X", ("z",), "t", "d", o, "2026-12-18T10:00:00Z")
    assert m["owner"] == "Needs an owner" and m["owner_why"] and type(m["owner"]) is str

def test_every_miss_has_an_owner_reason():
    """Every counted miss of the end-to-end run says why it has that owner (the Why page shows it)."""
    rows = con.execute("SELECT check_no, owner, owner_why FROM v1_misses WHERE closed_at IS NULL").fetchall()
    assert rows and all(r[2] for r in rows), [r for r in rows if not r[2]][:3]

def test_every_miss_has_a_developer_line():
    """24 Dec meeting: the developer checks list has one line for each miss, tied to it by id."""
    ids = {r[0] for r in con.execute("SELECT id FROM v1_misses WHERE closed_at IS NULL AND check_no!=23 AND COALESCE(kind,'miss') IN ('miss','cleanup')")}
    lines = {r[0] for r in con.execute("SELECT miss_id FROM v1_place_log WHERE miss_id IS NOT NULL")}
    assert ids and ids <= lines, ids - lines
