"""Anmol's V1, stage 1: plain-rule checks, no AI. Read only: nothing is changed on any platform.
Scope comes from Anmol's workbook: the client chats list (v1_scope.json) and the 14 checked Todoist boards.
A miss stays open, and is counted again every day, until what it asks for has happened (rule 6).
Left out for now, as agreed: Freelancer.com, Gmail, Google Calendar, Calendly, Zoom (checks 3, 9, 12, 21, 27-30)."""
import json, os, re, sqlite3, time, urllib.request, urllib.error, urllib.parse
from datetime import datetime, timedelta, timezone
from common import db, run, now_iso, MONITOR_START
from rules import t, iso, hrs, mid, is_team, team_names, no_reply_needed, AGENT_DB, IST
import bp

HERE = os.path.dirname(os.path.abspath(__file__))
TOKEN = os.environ.get("TODOIST_API_TOKEN", "")
SHARED_UID = os.environ.get("TODOIST_SHARED_UID", "59146516")   # the shared company Todoist login
# Client lists stay on the server, not in the code: /etc/ifa-monitor-v1.json (see v1_config.example.json).
CONFIG_PATH = os.environ.get("IFA_V1_CONFIG", "/etc/ifa-monitor-v1.json")
CONFIG_ERROR = ""
def _config():
    global CONFIG_ERROR
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f: return json.load(f)
    except (OSError, ValueError) as e:
        CONFIG_ERROR = f"client list config {CONFIG_PATH} could not be read: {str(e)[:80]}"
        return {}
CFG = _config()
BOARDS = CFG.get("boards", [])                       # the Todoist boards that are checked
CLIENT_BOARDS = CFG.get("client_boards", {})         # client first name -> that client's Todoist board

# Rule 43: nothing hard coded. Temi or an admin changes these on the settings page.
SETTINGS = {
    "reply_hours": ("24", "Hours to give a real reply (checks 5, 10, 19)"),
    "silent_days": ("7", "Days an active client can go without hearing from us (check 11)"),
    "comment_hours": ("24", "Hours to answer a Todoist comment (check 25)"),
    "review_hours": ("24", "Hours a card may sit in In Review (check 26)"),
    "card_hours": ("24", "Hours to put a new lead, chat or card into the CRM / give a card an owner and date (4, 16, 22, rule 19)"),
    "followup_days": ("30", "An old client's CRM follow-up date must be at most this many days ahead (check 14)"),
    "default_owner": ("Temi", "Not used since 24 Dec: with no assignee on the client's CRM card the miss says “Needs an owner”"),
    "crm_owner": ("Mohanapriya", "Who keeps the CRM (checks 4, 14, 15, 17, 18, 22)"),
    "switch_on": ("", "Switch-on date (YYYY-MM-DD). Older overdue or ownerless cards are listed once for cleanup, not counted (rule 55)"),
}

CHECKS = {   # number: (area, the miss, whose miss)
    4: ("CRM", "A WhatsApp lead has no card in the CRM", "Keeps the CRM"),
    5: ("WhatsApp, sales", "A lead wrote last and got no real reply", "Client's owner"),
    10: ("WhatsApp / Telegram, projects", "A client wrote last and got no real reply", "Client's owner"),
    11: ("WhatsApp / Telegram, projects", "Active client heard nothing from us and has no dated card in Todoist", "Client's owner"),
    13: ("WhatsApp / Telegram, projects", "A holding reply (\"will check\") got no real answer by the next day", "Client's owner"),
    14: ("CRM", "An old client or dead lead has no CRM card with a follow-up date within 30 days", "Keeps the CRM"),
    15: ("CRM", "A client in the CRM has no WhatsApp chat the monitor can read", "Keeps the CRM"),
    16: ("CRM", "An open lead has no next step with a date", "Client's owner"),
    17: ("CRM", "A client card is missing touch-point lines (WhatsApp, Telegram, GitHub, Loom, Drive, or \"none\")", "Keeps the CRM"),
    18: ("CRM", "Reverse check: a client chat or Upwork room has no card in the CRM", "Keeps the CRM"),
    19: ("Upwork", "A client wrote last and got no reply", "Client's owner"),
    22: ("Upwork", "A new Upwork lead (room) is not in the CRM", "Keeps the CRM"),
    23: ("Todoist", "A due date was changed (old date, new date, who)", "The person who changed the date"),
    24: ("Todoist", "A card due today or earlier and not done had its date moved", "The person who changed the date"),
    25: ("Todoist", "A comment that tags a person has no real answer within 24 h (comments are read for nothing else)", "The person tagged, else the card owner"),
    26: ("Todoist", "A card has sat in In Review for over 24 hours (a miss for whoever has to review it)", "The reviewer (current assignee)"),
    31: ("Todoist tasks", "An open card is past its due date (a miss every day until ticked or its date changes)", "The card's owner"),
    32: ("Todoist tasks", "A card added to Todoist has no owner or no due date after 24 hours", "Whoever added the card"),
    901: ("Todoist, projects (old blueprint extra)", "The weekly meeting with an active client is not scheduled", "Client's owner"),
    902: ("Upwork (old blueprint extra)", "A warning about our own Upwork account is not in Todoist the same day", "Anmol"),
}
# 22 Dec meeting: the checks are fixed in advance. Each source has a known set of checks; nothing is made up from comments.
# (source, what one item is, live checks, checks that exist but are off or waiting, why they are off)
CHECK_MAP = [
    ("WhatsApp and Telegram client groups", "one active client chat", [10, 11, 13, 901, 1034], [6, 7, 8, 1365, 1041, 1369],
     "AI checks 6, 7, 8 and the AI blueprint checks are in preview until Anmol approves"),
    ("WhatsApp sales chats", "one lead chat", [4, 5, 1034], [1, 2, 3], "1 and 2 are AI (preview); 3 needs Calendly and Calendar (set aside)"),
    ("Upwork client rooms", "one client or lead room", [19, 22, 1111, 1114, 902], [20], "20 needs Upwork access to offers and invitations"),
    ("Upwork applicant rooms", "one applicant room", [1139], [], ""),
    ("WhatsApp hiring groups", "one hiring or hackathon group", [1044], [], ""),
    ("Todoist cards on the checked boards", "one open card", [23, 24, 25, 26, 31, 32, 1395, 1400, 1402], [], ""),
    ("Todoist, per person", "one team member's day", [1401], [], ""),
    ("CRM Workflow board", "one client or lead card", [14, 15, 16, 17, 18, 1346], [], ""),
    ("Team", "one team member's working day", [1371], [], ""),
    ("The monitor itself", "one place or setting", [1439, 1440, 1448, 1449], [], ""),
    ("Set aside for now", "Zoom, Calendly, Google Calendar, Gmail, Freelancer", [], [9, 12, 21, 27, 28, 29, 30],
     "not connected yet, as agreed"),
]

LABEL = lambda no: bp.LABEL(no) if no > bp.BP else f"Extra {no - 900}" if no > 900 else f"Rule {no - 100}" if no > 100 else str(no)
BP_CHECKS = {bp.BP + n: v for n, v in bp.CHECKS.items()}
SETTINGS.update(bp.ROLE_SETTINGS)
SETTINGS["ai_mode"] = ("off", "AI checks: off, preview (runs once a day, shown on the AI tab, not counted) or on (counted). Switch on after Anmol approves the cost")
STAGE1 = [n for n in range(1, 33) if n not in (1, 2, 6, 7, 8)]
NOT_LIVE = {3: "Set aside: Calendly and Google Calendar are not connected yet.", 9: "Set aside: Calendly, Zoom and Google Calendar are not connected yet.", 12: "Set aside: Google Calendar and Zoom are not connected yet.", 20: "Needs Upwork access to invitations and offers; the Upwork agent does not read them yet.", 21: "Set aside: Gmail is not connected yet.", 27: "Set aside: Zoom is not connected yet.", 28: "Set aside: Zoom is not connected yet.", 29: "Set aside: Google Calendar and Calendly are not connected yet.", 30: "Set aside: Google Calendar and Calendly are not connected yet.", 1: "Stage 2 (AI): off until Anmol approves the cost.", 2: "Stage 2 (AI): off until Anmol approves the cost.", 6: "Stage 2 (AI): off until Anmol approves the cost.", 7: "Stage 2 (AI): off until Anmol approves the cost.", 8: "Stage 2 (AI): off until Anmol approves the cost."}
LATER = {20: "Upwork: invitation or offer not answered (needs Upwork API access to offers and invitations; the agent does not read them)",
         22: "Upwork: new invitations and offers not in the CRM (same access; rooms are already checked)",
         1: "AI: scheduled demo not in Todoist", 2: "AI: proposal not in Todoist", 6: "AI: promised file not in Todoist",
         7: "AI: anything agreed not in Todoist", 8: "AI: complaint or refund not in Todoist for Anmol"}
SET_ASIDE = "3, 9, 12, 21, 27, 28, 29, 30 and the Freelancer.com half of 18–22 (Freelancer, Gmail, Calendar, Calendly, Zoom: set aside for now)"

# our message that is not a real answer: emoji only, or a short holding / acknowledging message (rules 32, 47, 52)
# 23 Dec audit (core-01): our message is NOT a real reply only when the whole message is an acknowledgement or a holding
# phrase ("ok", "thanks", "let me look into this", "will review and revert", "okay I will amend it"). A message that says
# something of its own ("Thanks, deployed the fix, please check") is a real reply, whatever polite words it carries.
HOLD_WORDS = set("""ok okay k kk sure thanks thank thx ty you u noted got it great perfect cool fine alright i we i'll we'll ill well will
shall would can let me us look looking looked into check checking checked review reviewing revert reverting get getting back to you
confirm confirming update updating share sharing send sending do doing on it this that these the a an and or for in now today tonight
tomorrow soon shortly asap sir bro dear maam ma'am please pls are am is be it's its i'm we're just some time give minutes min mins
hour hours morning evening eod by end of day amend amending work working try trying see seeing know let's lets also
will be from side our my your team""".split())
HOLDING = re.compile(r"\b(will (check|do|update|confirm|revert|get back|look|share|send|amend|review|fix)|let me (check|see|confirm|look)|"
                     r"look(ing)? into|review and revert|checking|on it|give me (some )?time|get back to you)\b", re.I)
PROMISE = re.compile(r"\b(will (check|update|confirm|revert|get back|look into|let you know|share|send|review|amend)|let me (check|see|confirm|look)|"
                     r"i'?ll (check|update|confirm|revert|get back|look into|let you know|share|send|review)|checking (it|this|on)|give me (some )?time|"
                     r"get back to you|look(ing)? into|review and revert)\b", re.I)

def real_reply(text):
    x = (text or "").strip()
    if not re.search(r"[A-Za-z0-9]", x): return False                    # emoji, sticker or media only
    if re.fullmatch(r"\[[^\]]*\]", x): return False                     # media placeholder only
    words = re.findall(r"[a-z0-9']+", x.lower())
    content = [w for w in words if w not in HOLD_WORDS]
    return len(content) >= 2 or (len(content) == 1 and not HOLDING.search(x) and len(words) <= 3)

def norm(s): return re.sub(r"[^a-z0-9]", "", (s or "").lower())
def digits(s): return re.sub(r"\D", "", s or "")
def day_n(since, limit_h, now): return int(max(0, hrs(now, since) - limit_h) // 24) + 1
def fmt(d): return d.astimezone(IST).strftime("%d %b %H:%M")

STOP = {"ifa", "client", "stock", "cfd", "nfo", "group", "project", "upwork", "pm", "algo", "trader", "manager", "expert", "int",
        "trading", "platform", "system", "software", "strategy", "backtesting", "bot", "audit", "development", "developmen", "engine",
        "analysis", "automation", "building", "optimisation", "optimization", "screener", "indicator", "market", "options", "option",
        "execution", "data", "agentic", "pattern", "recognition", "learning", "claude", "pilot", "requirements", "us", "nifty", "pdf",
        "extractor", "the", "and", "for", "of", "a", "via", "ml", "ea", "mt5", "sports", "football", "crypto", "prediction", "spread",
        "put", "inventory", "management", "procurement", "chatbot", "telegram", "turinix", "binance", "copier", "trade", "ninjatrader",
        "polymarket", "zerodha", "pinescript", "fractals", "copy", "sharp", "c", "applicant"}

def client_name(chat):
    """The client's first name in a chat, room or card title: 'IFA - Client - Screener Software - Alex - Stock' -> alex."""
    chat = re.sub(r"[\u200e\u202a\u202c]", "", chat or "").strip()
    for k in CLIENT_BOARDS:
        if re.search(rf"\b{k}\b", chat, re.I): return k
    parts = [p.strip() for p in re.split(r"\s+[-–—]\s+|\s*\|\s*", chat) if p.strip()]
    for p in reversed(parts):
        w = [x for x in re.findall(r"[A-Za-z][A-Za-z.']*", p) if x.lower().strip(".") not in STOP and not (x.isupper() and len(x) > 1)]
        if w and w[0][0].isupper(): return w[0].lower().strip(".'")
    w = [x for x in re.findall(r"[A-Za-z]+", chat) if x.lower() not in STOP]
    return w[0].lower() if w else ""

# ---------------------------------------------------------------- settings
def settings(con):
    have = dict(con.execute("SELECT k, v FROM v1_settings").fetchall())
    for k, (v, note) in SETTINGS.items():
        if k not in have:
            if k == "switch_on": v = datetime.now(IST).strftime("%Y-%m-%d")
            con.execute("INSERT INTO v1_settings(k,v,note) VALUES(?,?,?)", (k, v, note)); have[k] = v
    return have

# ---------------------------------------------------------------- Todoist reads (read only)
def api(path, q):
    for attempt in range(6):
        req = urllib.request.Request(f"https://api.todoist.com/api/v1/{path}?" + urllib.parse.urlencode(q),
                                     headers={"Authorization": f"Bearer {TOKEN}", "User-Agent": "ifa-collector"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r: return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 5:
                time.sleep(min(int(e.headers.get("Retry-After") or 15), 60) + 2 + attempt * 3); continue
            raise

def sync_activity(con, boards):
    """Item events (date changes, moves) for the checked boards since 1 Dec, newest first, until we reach what we already have."""
    for pid in boards.values():
        known = con.execute("SELECT max(event_date) FROM td_activity WHERE project_id=?", (pid,)).fetchone()[0]
        cursor = None
        for _ in range(30):
            q = {"object_type": "item", "parent_project_id": pid, "limit": 100, "date_from": MONITOR_START + "T00:00:00Z"}
            if cursor: q["cursor"] = cursor
            d = api("activities", q)
            res = d.get("results", [])
            for e in res:
                con.execute("INSERT OR IGNORE INTO td_activity(id,project_id,item_id,event_type,event_date,initiator,extra) VALUES(?,?,?,?,?,?,?)",
                            (str(e["id"]), pid, e.get("object_id"), e.get("event_type"), e.get("event_date"), e.get("initiator_id"),
                             json.dumps(e.get("extra_data") or {})))
            cursor = d.get("next_cursor")
            if not cursor or not res or (known and res[-1]["event_date"] <= known): break

# ---------------------------------------------------------------- shared lookups
class Ctx:
    pass

def load(con, S):
    c = Ctx(); c.S = S; c.faulty = {}
    c.now = datetime.now(timezone.utc)
    c.today = c.now.astimezone(IST).strftime("%Y-%m-%d")
    try: c.switch_on = datetime.strptime(S.get("switch_on") or "", "%Y-%m-%d").strftime("%Y-%m-%d")   # a bad value must not stop the run
    except ValueError: c.switch_on = c.today
    c.default_owner, c.crm_owner = S["default_owner"], S["crm_owner"]
    # 23 Dec: Anmol's WhatsApp labels sheet is the client list (server config only). A row is
    # [chat name, group or one to one, which checks, chat id, Todoist board to look in, time limit, special rule].
    # Match on the chat id where the sheet has one, else on the exact chat name. Only the 19 Watched chats are read.
    scope = CFG.get("client_chats", [])
    c.wa_names = dict(con.execute("SELECT key, name FROM places WHERE platform='whatsapp'").fetchall())
    wa = {}
    for key, name in c.wa_names.items():
        wa.setdefault(norm(name), key)
        if len(digits(name)) >= 8: wa.setdefault("tel" + digits(name)[-10:], key)
    c.chats = {"Project checks": [], "Sales checks": [], "Follow up only (CRM card)": [], "AI only (team chat)": []}
    c.chat_board, c.chat_limit = {}, {}
    c.missing, listed = [], set()
    for row in scope:
        name, typ, chk = row[:3]
        cid = row[3] if len(row) > 3 else ""
        if norm(name) == "you": continue
        key = (cid if cid and cid in c.wa_names else None) or wa.get(norm(name)) or \
              (wa.get("tel" + digits(name)[-10:]) if len(digits(name)) >= 8 else None)
        if key: listed.add(key)
        if len(row) > 4 and row[4]: c.chat_board[name] = row[4]
        if len(row) > 5 and row[5]:
            m_ = re.match(r"(\d+)", str(row[5])); c.chat_limit[name] = float(m_.group(1)) if m_ else None
        if chk in c.chats:
            if key: c.chats[chk].append((key, name))
            elif chk != "Follow up only (CRM card)": c.missing.append(name)
    c.old_clients = [r[0] for r in scope if r[2] == "Follow up only (CRM card)"]
    # team and contractor chats (Team in the labels sheet) are never judged as clients or leads; the person in a team 1:1 counts as us
    tc = CFG.get("team_chats", [])                    # [chat name, chat id or ""]
    team_ids = {str(i) for _, i in tc if i}
    team_nm = {norm(n) for n, _ in tc}
    c.team_keys = {k for k, n in c.wa_names.items() if k in team_ids or norm(n) in team_nm}
    c.team_people = sorted({(n or "").lower() for k, n in c.wa_names.items() if k in c.team_keys and not k.endswith("@g.us") and len(n or "") >= 4})
    for chk in ("Project checks", "Sales checks", "Follow up only (CRM card)"):
        c.chats[chk] = [(k, n) for k, n in c.chats[chk] if k not in c.team_keys]
    # a chat that is not in the labels sheet at all needs a label and is not read (23 Dec, item 39: do not read it until settled)
    labels = CFG.get("wa_labels", [])
    known_ids = {str(r[1]) for r in labels if r[1]}; known_nm = {norm(r[0]) for r in labels}
    active = {r[0] for r in con.execute("SELECT DISTINCT chat_id FROM wa_messages WHERE time>=? AND COALESCE(from_me,0)=0 AND who!='team'",
                                        (MONITOR_START,))}
    c.needs_label = sorted([(k, n) for k, n in c.wa_names.items()
                            if labels and k not in known_ids and norm(n) not in known_nm and k in active
                            and norm(n) not in ("whatsapp", "whatsappbusiness")], key=lambda x: x[1] or "")
    c.new_chats = [] if labels else [(k, n) for k, n, cat, kind, auto in con.execute(
        "SELECT key, name, category, kind, auto_kind FROM places WHERE platform='whatsapp'").fetchall()
        if k not in listed and k in active and k not in c.team_keys and (cat in (None, "", "Unsorted"))
        and (kind or auto) not in ("internal", "not_ifa", "hiring")]
    fs = dict(con.execute("SELECT key, first_seen FROM places WHERE platform='whatsapp'").fetchall())
    c.new_since_switch_on = {k for k, _ in c.new_chats if (fs.get(k) or "")[:10] > c.switch_on}
    c.new_chats = [(k, n) for k, n in c.new_chats if norm(n) not in ("whatsapp", "whatsappbusiness")]
    # judge the person, not the chat: who writes in which client group (a one to one chat of someone we serve in a group)
    groups = [k for k, _ in c.chats["Project checks"] + c.chats["Sales checks"] if k.endswith("@g.us")]
    c.person_groups = {}
    for g in groups:
        for (a,) in con.execute("SELECT DISTINCT author FROM wa_messages WHERE chat_id=? AND author IS NOT NULL AND COALESCE(from_me,0)=0", (g,)):
            c.person_groups.setdefault(a.strip().lower(), set()).add(g)
    c.boards = dict(con.execute("SELECT name, id FROM td_projects WHERE is_deleted=0 AND name IN (%s)" % ",".join("?" * len(BOARDS)), BOARDS).fetchall())
    c.users = {k: TIDY.get((v or "").strip().lower(), v) for k, v in con.execute("SELECT id, name FROM td_users").fetchall()}
    # the CRM: CRM Workflow cards, without the guide cards and the reference / recurring sections
    crm = c.boards.get("CRM Workflow")
    sec = dict(con.execute("SELECT id, name FROM td_sections WHERE project_id=?", (crm,)).fetchall())
    c.cards = []
    for r in load_items(con, "project_id=? AND is_deleted=0 AND checked=0 AND parent_id IS NULL", (crm,)).values():
        if r["checked"]: continue
        sname = sec.get(r["section_id"], "")
        if (r["content"] or "").startswith("*") or re.search(r"reference|recurring", sname, re.I): continue
        if TEST_CARD.match(r["content"] or ""): continue                  # 28 Dec: "test 3", "TEST client, delete me" are not clients
        r["section"] = sname
        r["stage"] = ("active" if re.search(r"active", sname, re.I) else
                      "closed" if re.search(r"lost|disqualified|delivered|dormant", sname, re.I) else "lead")
        desc = r.get("description") or ""
        # 28 Dec: a client can have several chats, one "WhatsApp: <chat name>" line each; every line counts, and so do the Upwork rooms on the card
        lines = re.findall(r"^\W*whatsapp(?: group| chat| link)?\W*[:\u2013\u2014-]\s*(.+)$", desc, re.I | re.M)
        lines = [(re.match(r"\[([^\]]+)\]\(", x.strip()) or [None, x])[1].strip() for x in lines]
        r["wa_lines"] = [x for x in dict.fromkeys(lines) if x and not re.match(r"^\W*missing\W*$", x, re.I)]
        r["wa_line"] = " / ".join(r["wa_lines"])
        r["rooms"] = set(re.findall(r"room_[0-9a-f]+", desc))
        r["phones"] = {digits(x)[-10:] for x in re.findall(r"\+?\d[\d ()\-\u2010-\u2015]{8,}\d", " ".join(re.findall(r"^\W*whatsapp.*$", desc, re.I | re.M))) if 10 <= len(digits(x)) <= 13}
        r["key"] = client_name(re.sub(r"^\(([^)]*)\).*", r"\1", r["content"] or ""))
        own = re.search(r"^\W*owner\W*:\s*([A-Za-z]+)", desc, re.I | re.M)
        labs = [l[6:] for l in json.loads(r.get("labels") or "[]") if l.lower().startswith("owner-")]
        r["owner"] = c.users.get(str(r["responsible_uid"])) if r["responsible_uid"] and str(r["responsible_uid"]) != SHARED_UID else None
        c.cards.append(r)
    index_cards(c)
    return c

TEST_CARD = re.compile(r"^\W*test(\s+(client|card|lead)\b.*|\s*\d*)\W*$", re.I)

def index_cards(c):
    c.card_by_key, c.cards_named = {}, {}
    for r in c.cards:
        c.cards_named.setdefault(r["key"], []).append(r)
        for x in r["wa_lines"]:
            if not re.match(r"^\W*none\W*$", x, re.I): c.card_by_key.setdefault("wa:" + norm(x), r)
        for x in r["rooms"]: c.card_by_key.setdefault("room:" + x, r)
        for x in r["phones"]: c.card_by_key.setdefault("tel:" + x, r)

def person_words(name):
    """The person in a chat name: 'IFA - Backtesting - Nadia Berg' -> [nadia, berg]; one word when only a first name is written."""
    k = client_name(name)
    for p in reversed(re.split(r"\s+[-\u2013\u2014]\s+|\s*\|\s*", name or "")):
        w = [x.lower().strip(".'") for x in re.findall(r"[A-Za-z][A-Za-z.']*", p) if x.lower().strip(".") not in STOP]
        if k and k in w: return w[w.index(k):]
    return [k] if k else []

def candidates(c, name):
    """CRM cards with the same first name whose surname does not say it is somebody else."""
    want = person_words(name); out = []
    for r in c.cards_named.get(client_name(name), []) if want else []:
        text = " ".join([r.get("content") or "", r.get("wa_line") or "", r.get("description") or ""]).lower()
        have = person_words(r["content"])          # "Nadia B." and "Nadia Berg" can be one person, "Otto Lang" and "Otto Kern" can not
        if len(want) >= 2 and len(want[1]) == 1:
            if len(have) >= 2 and have[1][0] != want[1]: continue
        elif len(want) >= 2 and not re.search(rf"\b{re.escape(want[1])}\b", text):
            if len(have) < 2 or not (len(have[1]) == 1 and want[1].startswith(have[1])): continue
        out.append(r)
    return out

def no_card_why(c, name, line=None):
    line = line or f"WhatsApp: {name}"; n = [r["content"] for r in candidates(c, name)]
    if len(n) > 1: return f"{len(n)} CRM cards could be this client ({', '.join(n[:4])}). Write “{line}” on the right card"
    return f"No CRM card lists this chat or matches “{' '.join(person_words(name)) or name}”. If the card exists, write “{line}” on it (one line for each chat)"

def card_for(c, name, wa_key=None, room=None):
    """The client's CRM card. First what is written on the card (Upwork room, every WhatsApp line, WhatsApp number), then the name;
    a name that fits several cards, or somebody else's surname, is no match."""
    names = [name] + ([c.wa_names.get(wa_key, "")] if wa_key else [])
    for k in ([f"room:{room}"] if room else []) + ["wa:" + norm(n) for n in reversed(names) if n] + ["tel:" + digits(n)[-10:] for n in names if len(digits(n)) >= 10]:
        if k in c.card_by_key: return c.card_by_key[k]
    got = candidates(c, name)
    exact = [r for r in got if norm(r["content"]) == norm(name)]
    return exact[0] if exact else got[0] if len(got) == 1 else None

TIDY = {"chiragp": "Chirag Pandya", "oresanyatemi": "Temi Oresanya"}      # Todoist display names that are not the real name
NO_OWNER = "Needs an owner"

class Own(str):
    """A person's name that also carries why it is that person (24 Dec meeting: no name without a visible source)."""
    def __new__(cls, name, why=""):
        o = super().__new__(cls, name or NO_OWNER)
        o.why = why
        return o

def owner_of(c, name, wa_key=None):
    """Whose miss on a client chat: the assignee of the client's CRM card. No default name (24 Dec): no assignee, no owner."""
    card = card_for(c, name, wa_key)
    if card and card.get("owner"):
        return Own(card["owner"], f"Assignee of the client's CRM card “{card['content']}” (CRM Workflow, {card.get('section') or 'no section'})")
    if card:
        return Own(NO_OWNER, f"The client's CRM card “{card['content']}” has no assignee in Todoist, so no one is named. "
                             "Assign that card to set whose miss it is.")
    return Own(NO_OWNER, f"No CRM card matches “{client_name(name) or name}”, so no one is named. "
                         "Add a CRM card for this client (or a “WhatsApp: <chat name>” line on its card) and assign it.")

def todo_owner(c, it, role="assignee"):
    who_ = card_owner(c, it)
    if who_: return Own(who_, f"Assignee of the Todoist card ({role})")
    sh = it.get("responsible_uid") and str(it.get("responsible_uid")) == SHARED_UID
    return Own(NO_OWNER, "The Todoist card is assigned to the shared login, which counts as no one" if sh
               else "The Todoist card has no assignee, so no one is named")

def who(c, uid):
    return (c.users.get(str(uid)) or str(uid)) + (" (shared login)" if str(uid) == SHARED_UID else "")

def link(i): return f"https://app.todoist.com/app/task/{i}"

def card_owner(c, it):
    """Whose card it is: only the person it is assigned to in Todoist (22 Dec: comments, descriptions and labels are not used)."""
    r = it.get("responsible_uid")
    return c.users.get(str(r)) if r and str(r) != SHARED_UID else None

def wa_msgs(con, key):
    # 23 Dec audit (core-04): the extension's who='team' mark is used for every message, not only when the author is empty
    return [(t(r[0]), r[1], r[2], bool(r[3]), r[4] == "team") for r in con.execute(
        "SELECT time, author, text, from_me, who FROM wa_messages WHERE chat_id=? AND time>=? "
        "AND mtype NOT IN ('revoked','call_log','e2e_notification') ORDER BY time", (key, MONITOR_START))]

def M(no, plat, place, key_parts, title, detail, owner, since, link_=None, evidence="", kind="miss", client=None):
    why = getattr(owner, "why", "") or ""
    return {"id": mid("v1", no, plat, *key_parts), "check_no": no, "platform": plat, "place": place, "title": title[:300],
            "detail": detail, "evidence": (evidence or "")[:300], "owner": str(owner) if owner else NO_OWNER, "owner_why": why,
            "since": since, "link": link_, "kind": kind, "client": client}

# ---------------------------------------------------------------- chat checks
def reply_check(c, no, plat, place, msgs, names, owner, link_=None, note="", extra=None):
    """extra: messages from the client groups this person also writes in; our real replies there count as replies."""
    lim = float(c.S["reply_hours"])
    if extra:
        msgs = sorted(msgs + [m for m in extra if is_team(m[1], names, m[3], m[4])], key=lambda m: m[0])
    last_real = None
    for m in msgs:
        if is_team(m[1], names, m[3], m[4]) and real_reply(m[2]): last_real = m[0]
    waiting = [m for m in msgs if not is_team(m[1], names, m[3], m[4]) and (last_real is None or m[0] > last_real)]
    if not waiting or hrs(c.now, waiting[0][0]) < lim: return None
    if all(no_reply_needed(m[2]) for m in waiting): return None       # a closing message (no worries, thanks) asks nothing
    f, l = waiting[0], waiting[-1]
    holding = [m for m in msgs if is_team(m[1], names, m[3], m[4]) and m[0] > f[0]]
    return M(no, plat, place, (place, iso(f[0])), f"No real reply for {int(hrs(c.now, f[0]) // 24)} day(s){note}",
             f"{len(waiting)} message(s) from {f[1] or 'them'} since {fmt(f[0])} IST"
             + (f"; our only answer since: “{(holding[-1][2] or '')[:80]}” (holding/emoji does not count)" if holding else "; nothing from us since"),
             owner, iso(f[0]), link_, l[2], client=client_name(place))

def silent_check(con, c, plat, place, msgs, names, owner, extra=None):
    """Judge the person, not the chat: no message at all since 1 Dec means the chat is not active (team, contractor or a client served
    elsewhere); our messages in a group the same person writes in count as hearing from us."""
    days = float(c.S["silent_days"])
    if not msgs: return None
    ours = [m[0] for m in msgs + (extra or []) if is_team(m[1], names, m[3], m[4])]
    if not ours and not any(not is_team(m[1], names, m[3], m[4]) for m in msgs): return None
    last = max(ours) if ours else t(MONITOR_START + "T00:00:00")
    if hrs(c.now, last) < days * 24: return None
    board = getattr(c, "chat_board", {}).get(place) or CLIENT_BOARDS.get(client_name(place)); pid = c.boards.get(board) if board else None
    if pid and any(not i["checked"] and not i["is_deleted"] and (i["due_date"] or "")[:10] >= c.today
                   for i in load_items(con, "project_id=?", (pid,)).values()):
        return None
    return M(11, plat, place, (place, iso(last)), f"Nothing from us for {int(hrs(c.now, last) // 24)} days" if ours else "Nothing from us since before 1 Dec",
             (f"Our last message {fmt(last)} IST" if ours else "No message from us since 1 Dec")
             + (f"; no open card with a date in “{board}”" if pid else "; no Todoist board linked to this client"),
             owner, iso(last), client=client_name(place))

def holding_check(c, plat, place, msgs, names, owner):
    team = [m for m in msgs if is_team(m[1], names, m[3], m[4])]
    for i, m in enumerate(team):
        if not PROMISE.search(m[2] or ""): continue
        deadline = (m[0].astimezone(IST) + timedelta(days=2)).replace(hour=0, minute=0, second=0, microsecond=0)
        answered = any(real_reply(x[2]) and len((x[2] or "").strip()) >= 40 and not PROMISE.search(x[2] or "") for x in team[i + 1:])
        if answered or c.now < deadline: continue
        return M(13, plat, place, (place, iso(m[0])), "“Will check” with no real answer",
                 f"{m[1] or 'We'} wrote this {fmt(m[0])} IST; no real answer from us by the end of the next day",
                 owner, iso(deadline), evidence=m[2], client=client_name(place))
    return None

def person_extra(con, c, key, msgs):
    """Messages of the client groups where the person of this one to one chat also writes."""
    authors = {(m[1] or "").strip().lower() for m in msgs if m[1] and not m[3]}
    gs = set().union(*[c.person_groups.get(a, set()) for a in authors]) if authors else set()
    out = []
    for g in gs - {key}:
        out += wa_msgs(con, g)
    return out

PLOG = []   # every check made on every chat, with its result: the group page shows them all

def plog(plat, key, place, no, miss, ok_detail):
    PLOG.append([plat, str(key), place, no, "not done" if miss else "ok", (miss["title"] + ". " + miss["detail"]) if miss else ok_detail, None,
                 (miss or {}).get("id")])

def chat_state(msgs, names):
    team = [m for m in msgs if is_team(m[1], names, m[3], m[4])]
    them = [m for m in msgs if not is_team(m[1], names, m[3], m[4])]
    f = lambda m: f"{m[1] or '?'} {m[0].astimezone(IST).strftime('%d %b %H:%M')}"
    return (f"last from client: {f(them[-1]) if them else 'none since 1 Dec'}; last from us: {f(team[-1]) if team else 'none since 1 Dec'}")

def chat_checks(con, c, names, out, counted):
    tg = [(str(r[0]), r[1]) for r in con.execute("SELECT key, name FROM places WHERE platform='telegram' AND COALESCE(kind,auto_kind)='client'")]
    # 23 Dec audit (APP-02): a Telegram feed that runs but has saved no group message for 7 days is a source fault; its
    # client groups are not judged on missing data and their open misses stay open.
    week = (c.now - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%S")
    # 27 Dec: quiet is not broken. telegram_poll proves every 25 min that the bot is in the groups and may read them (state tg_see);
    # it is a fault when that proof fails, is missing or is older than 2 hours.
    if tg and not con.execute("SELECT 1 FROM tg_messages WHERE time>=? LIMIT 1", (week,)).fetchone():
        st = dict(con.execute("SELECT k, v FROM state WHERE k IN ('tg_see','tg_see_at')").fetchall())
        fresh = st.get("tg_see_at", "") >= (c.now - timedelta(hours=2)).isoformat()
        if not fresh or st.get("tg_see") != "ok":
            c.faulty["telegram"] = "Telegram saved no group message in 7 days and the bot may not see them" + (f" ({st['tg_see']})" if fresh and st.get("tg_see") else "")
            tg = []
    wa_run = con.execute("SELECT at FROM runs WHERE source='whatsapp' AND ok=1").fetchone()
    if wa_run and hrs(c.now, t(wa_run[0])) > float(c.S.get("feed_fault_hours") or 3):
        c.faulty["whatsapp"] = f"WhatsApp feed silent since {fmt(t(wa_run[0]))} IST"
    proj = [("whatsapp", k, n) for k, n in c.chats["Project checks"]] + [("telegram", k, n) for k, n in tg]
    c.project_and_sales = []
    for plat, key, name in proj:
        msgs = wa_msgs(con, key) if plat == "whatsapp" else [(t(r[0]), r[1], r[2], False, bool(r[3])) for r in con.execute(
            "SELECT time, from_name, text, is_bot FROM tg_messages WHERE chat_id=? AND time>=? ORDER BY time", (key, MONITOR_START))]
        c.project_and_sales.append((plat, key, name, msgs))
        o = owner_of(c, name, key if plat == "whatsapp" else None)
        extra = person_extra(con, c, key, msgs) if plat == "whatsapp" and not key.endswith("@g.us") else None
        r10, r11, r13 = (reply_check(c, 10, plat, name, msgs, names, o, extra=extra), silent_check(con, c, plat, name, msgs, names, o, extra),
                         holding_check(c, plat, name, msgs, names, o))
        st = chat_state(msgs, names)
        plog(plat, key, name, 10, r10, f"Answered or not due yet: {st}")
        plog(plat, key, name, 11, r11, f"We wrote within {c.S['silent_days']} days, or a dated card is on the board: {st}")
        plog(plat, key, name, 13, r13, "No 'will check' left without a real answer")
        for m in (r10, r11, r13):
            if m: out.append(m)
    sales = c.chats["Sales checks"] + [(k, n) for k, n in c.new_chats]
    new = {k for k, _ in c.new_chats}
    for key, name in sales:
        msgs = wa_msgs(con, key)
        if key not in new: c.project_and_sales.append(("whatsapp", key, name, msgs))
        m = reply_check(c, 5, "whatsapp", name, msgs, names, owner_of(c, name, key),
                        note=" (chat not sorted yet: sales rules apply)" if key in new else "",
                        extra=person_extra(con, c, key, msgs) if not key.endswith("@g.us") else None)
        plog("whatsapp", key, name, 5, m, f"Answered or not due yet: {chat_state(msgs, names)}")
        if m: out.append(m)
    counted[10] = counted[11] = counted[13] = (len(proj), f"{len(proj)} active client chats ({len(c.chats['Project checks'])} watched WhatsApp chats from the labels sheet, {len(tg)} Telegram)")
    counted[5] = (len(sales), f"{len(c.chats['Sales checks'])} watched sales chats from the labels sheet" + (f" + {len(c.new_chats)} unsorted chats" if c.new_chats else ""))
    return proj, sales

# ---------------------------------------------------------------- Upwork
def upwork(con, c, names, out, counted):
    # 23 Dec audit (core-13): an unreadable Upwork database is a source fault: the run says so and no Upwork miss is closed
    try:
        if not os.path.exists(AGENT_DB): raise FileNotFoundError(AGENT_DB)
        a = sqlite3.connect(f"file:{AGENT_DB}?mode=ro", uri=True, timeout=30)
        rooms = {r[0]: {"name": r[1] or r[2] or r[0], "topic": r[3], "first": r[4], "stage": r[5]} for r in
                 a.execute("SELECT room_id, contact, name, topic, first_message_at, stage FROM rooms")}
        by = {}
        for room, ts, sender, text, me in a.execute("SELECT room_id, created_at, sender, text, is_own FROM messages WHERE created_at>=? ORDER BY room_id, created_at", (MONITOR_START,)):
            by.setdefault(room, []).append((t(ts), sender, text, bool(me), False))
    except Exception as e:
        c.faulty["upwork"] = f"Upwork database could not be read ({str(e)[:60]})"
        return []
    cats = {r[0]: (r[1], r[2] or r[3]) for r in con.execute("SELECT key, category, kind, auto_kind FROM places WHERE platform='upwork'")}
    client_rooms = []
    c.hiring_rooms = set()
    for room, info in rooms.items():
        cat, kind = cats.get(room, (None, None))
        hiring = cat == "Hiring" or kind in ("hiring", "not_ifa") or (info["stage"] or "") in ("New applicant", "Interview scheduled")
        info["hiring"] = hiring
        if hiring:
            c.hiring_rooms.add(room); continue
        client_rooms.append(room)
        if room in by:
            m = reply_check(c, 19, "upwork", info["name"], by[room], names, owner_of(c, info["name"]),
                            f"https://www.upwork.com/ab/messages/rooms/{room}")
            plog("upwork", room, info["name"], 19, m, f"Answered or not due yet: {chat_state(by[room], names)}")
            if m: out.append(m)
    counted[19] = (sum(1 for r in client_rooms if r in by), "Upwork client rooms with messages since 1 Dec (hiring rooms left out)")
    return [(r, rooms[r], r in by) for r in client_rooms]

# ---------------------------------------------------------------- CRM
TOUCH = [("WhatsApp", r"whats\s*app"), ("Telegram", r"telegram"), ("GitHub", r"git\s*hub"), ("Loom", r"loom"),
         ("Drive", r"(one\s*drive|google\s*drive|drive)")]

def crm_checks(con, c, out, counted, proj, sales, up_rooms):
    lim = float(c.S["card_hours"]); fdays = int(c.S["followup_days"])
    cm = Own(c.crm_owner, f"Keeps the CRM: the V1 setting “CRM owner” names {c.crm_owner} for every CRM check")
    crm_link = f"https://app.todoist.com/app/project/{c.boards.get('CRM Workflow', '')}"
    wa_first = dict(con.execute("SELECT chat_id, min(time) FROM wa_messages GROUP BY chat_id").fetchall())
    # 4: every WhatsApp lead (sales list + new unsorted chats) has a CRM card within 24 h
    new = {k for k, _ in c.new_chats}
    for key, name in sales:
        first = t(wa_first.get(key)) if wa_first.get(key) else None
        cd = card_for(c, name, key)
        if cd: plog("whatsapp", key, name, 4, None, f"CRM card: {cd['content']} ({cd['section']})")
        if cd or (first and hrs(c.now, first) < lim): continue
        if key in new and key not in c.new_since_switch_on: continue      # an older unsorted chat gets the reply rule, not the new-lead rule
        out.append(M(4, "crm", name, (key,), "Lead not in the CRM", no_card_why(c, name), cm, iso(first) if first else MONITOR_START + "T00:00:00Z",
                     crm_link, client=client_name(name)))
    counted[4] = (len(sales), f"{len(sales)} WhatsApp sales chats matched against {len(c.cards)} CRM cards")
    # 14: every old client / dead lead has a CRM card with a follow-up date at most 30 days ahead; a passed date counts daily
    limit = (c.now.astimezone(IST) + timedelta(days=fdays)).strftime("%Y-%m-%d")
    seen = {}
    for name in c.old_clients:
        card = card_for(c, name)
        # 28 Dec: the CRM stage decides who is an old client, not the labels list alone (a lead that came back is not old: checks 16 and 17 follow him)
        if card and card["stage"] != "closed":
            plog("crm", name, name, 14, None, f"Not an old client now: CRM card “{card['content']}” is in {card['section']}, so the lead checks follow it"); continue
        if card and card["id"] in seen:      # his group and his private chat are one client: one card, one flag
            plog("crm", name, name, 14, None, f"Same CRM card as “{seen[card['id']]}” (“{card['content']}”): checked once, there"); continue
        if card: seen[card["id"]] = name
        if card and card["due_date"] and c.today <= card["due_date"][:10] <= limit:
            plog("crm", name, name, 14, None, f"CRM card “{card['content']}” has a follow-up date {card['due_date'][:10]} within {fdays} days"); continue
        why = (no_card_why(c, name) if not card else "CRM card has no follow-up date" if not card["due_date"] else
               f"Follow-up date {card['due_date'][:10]} has passed" if card["due_date"][:10] < c.today else
               f"Follow-up date {card['due_date'][:10]} is more than {fdays} days ahead")
        out.append(M(14, "crm", name, (name,), "Old client: no crm card" if not card else f"Old client: {why.lower()}", why + (f" (card “{card['content']}”)" if card else ""),
                     cm, MONITOR_START + "T00:00:00Z", link(card["id"]) if card else crm_link, client=client_name(name)))
        plog("crm", name, name, 14, out[-1], "")
    counted[14] = (len(c.old_clients), f"{len(c.old_clients)} old clients (Client Completed or Client Lost in the old clients list)")
    # 15 and 17: client cards
    wa_keys = {client_name(n) for n in c.wa_names.values()} - {""}
    wa_norms = {norm(n) for n in c.wa_names.values()}; wa_tel = {digits(n)[-10:] for n in c.wa_names.values() if len(digits(n)) >= 10}
    live = [r for r in c.cards if r["stage"] in ("active", "lead")]
    for r in live:
        has_wa = any(norm(x) in wa_norms or re.match(r"^\W*none\W*$", x, re.I) for x in r["wa_lines"]) or bool(r["phones"] & wa_tel) or r["key"] in wa_keys
        if not has_wa:
            out.append(M(15, "crm", r["content"], (r["id"],), "Client card has no WhatsApp chat we can read",
                         f"No WhatsApp chat matches “{r['key']}” and the card has no “WhatsApp: <chat name>” (or “WhatsApp: none”) line",
                         cm, r["added_at"], link(r["id"]), client=r["key"]))
        plog("crm", r["id"], r["content"], 15, out[-1] if not has_wa else None,
             f"A WhatsApp chat matches “{r['key']}”" + (f" (card line “WhatsApp: {r['wa_line']}”)" if r["wa_line"] else ""))
        desc = r.get("description") or ""
        miss = [lab for lab, rx in TOUCH if not re.search(rf"^\W*{rx}\W*:", desc, re.I | re.M)]
        if miss:
            out.append(M(17, "crm", r["content"], (r["id"],), f"Card missing touch points: {', '.join(miss)}",
                         "Each line goes in the card description, e.g. “Telegram: none”, “GitHub: <link>”", cm, r["added_at"], link(r["id"]),
                         client=r["key"]))
        plog("crm", r["id"], r["content"], 17, out[-1] if miss else None, "Every touch-point line (WhatsApp, Telegram, GitHub, Loom, Drive) is on the card")
    counted[15] = counted[17] = (len(live), f"{len(live)} client cards (active and open leads) in CRM Workflow")
    # 16: open lead has a next step with a date (not past), after 24 h
    leads = [r for r in c.cards if r["stage"] == "lead"]
    for r in leads:
        if hrs(c.now, t(r["added_at"])) < lim:
            plog("crm", r["id"], r["content"], 16, None, f"Card added less than {int(lim)} h ago: not due yet"); continue
        if r["due_date"] and r["due_date"][:10] >= c.today:
            plog("crm", r["id"], r["content"], 16, None, f"Next step dated {r['due_date'][:10]}"); continue
        out.append(M(16, "crm", r["content"], (r["id"], r["due_date"] or ""),
                     "Open lead has no next step with a date" if not r["due_date"] else f"Open lead's next step date {r['due_date'][:10]} has passed",
                     f"Stage: {r['section']}", Own(r["owner"], "Assignee of the lead's CRM card") if r["owner"] else
                     Own(NO_OWNER, "The lead's CRM card has no assignee, so no one is named"), r["added_at"], link(r["id"]), client=r["key"]))
        plog("crm", r["id"], r["content"], 16, out[-1], "")
    counted[16] = (len(leads), f"{len(leads)} open lead cards")
    # 18 (reverse) and 22 (new Upwork lead): platform -> CRM
    n18 = 0
    for plat, key, name in proj:
        n18 += 1
        cd = card_for(c, name, key if plat == "whatsapp" else None, key if plat == "upwork" else None)
        plog(plat, key, name, 18, None if cd else {"title": "No card in the CRM", "detail": no_card_why(c, name)},
             f"CRM card: {cd['content']} ({cd['section']})" if cd else "")
        if cd: continue
        out.append(M(18, "crm", name, (key,), "Client chat has no card in the CRM", no_card_why(c, name),
                     cm, MONITOR_START + "T00:00:00Z", crm_link, client=client_name(name)))
    n22 = 0
    for room, info, active in up_rooms:
        new = (info["first"] or "") >= MONITOR_START
        if not (active or new): continue
        if card_for(c, info["name"], room=room): continue
        why22 = no_card_why(c, info["name"], "Room: <link of the Upwork room>")
        first = t(info["first"]) if info["first"] else None
        if new:
            n22 += 1
            if first and hrs(c.now, first) < lim: continue
            out.append(M(22, "crm", info["name"], (room,), "New Upwork lead not in the CRM",
                         f"Room opened {fmt(first) if first else '?'} IST" + (f" · {info['topic']}" if info["topic"] else "") + ". " + why22,
                         cm, iso(first) if first else MONITOR_START + "T00:00:00Z", f"https://www.upwork.com/ab/messages/rooms/{room}",
                         client=client_name(info["name"])))
        else:
            n18 += 1
            out.append(M(18, "crm", info["name"], (room,), "Active Upwork client has no card in the CRM",
                         "Messages since 1 Dec. " + no_card_why(c, info["name"], "Room: <link of the Upwork room>"), cm, MONITOR_START + "T00:00:00Z",
                         f"https://www.upwork.com/ab/messages/rooms/{room}", client=client_name(info["name"])))
    counted[18] = (n18, "Project chats and older active Upwork client rooms checked against CRM Workflow")
    counted[22] = (n22, "Upwork rooms opened since 1 Dec (invitations and offers need extra access)")

# ---------------------------------------------------------------- Todoist
DONE_SECTION = re.compile(r"^\W*(completed?|done)\W*$", re.I)

def done_sections(con):
    """Sections that mean the card is done: a card moved to a Completed column counts as completed (meeting 22 Dec)."""
    return {r[0] for r in con.execute("SELECT id, name FROM td_sections") if DONE_SECTION.match(r[1] or "")}

def load_items(con, where, args):
    done = done_sections(con)
    items = {}
    for r in con.execute(f"SELECT * FROM td_items WHERE {where}", args):
        r = dict(r)
        if r["section_id"] in done: r["checked"] = 1
        items[r["id"]] = r
    return items

def todoist_checks(con, c, out, counted):
    pids = list(c.boards.values()); pname = {v: k for k, v in c.boards.items()}
    ph = ",".join("?" * len(pids))
    items = load_items(con, f"project_id IN ({ph})", pids)
    # 23 Dec audit (core-09): an In Review column is named "In Review", "Internal Review", "Review" or "To Review"; a finished column
    # like "Reviewed - sent to client" is not, and only the CRM board's "Inbox - To Review" is left out.
    crm_id = c.boards.get("CRM Workflow")
    review = {r[0] for r in con.execute(f"SELECT id, name, project_id FROM td_sections WHERE is_deleted=0 AND project_id IN ({ph})", pids)
              if re.search(r"\breview\b", r[1] or "", re.I) and not re.search(r"\breviewed\b", r[1] or "", re.I)
              and not (r[2] == crm_id and re.search(r"inbox", r[1] or "", re.I))}
    skip_sec = {r[0] for r in con.execute(f"SELECT id FROM td_sections WHERE project_id IN ({ph}) AND (lower(name) LIKE '%reference%' "
                                          "OR lower(name) LIKE '%guideline%')", pids)}
    # 23 and 24: due date changes
    ev = con.execute(f"SELECT * FROM td_activity WHERE project_id IN ({ph}) AND event_type='updated' AND event_date>=? ORDER BY event_date",
                     pids + [MONITOR_START]).fetchall()
    completed = {(r[0], r[1][:16]) for r in con.execute("SELECT item_id, event_date FROM td_activity WHERE event_type='completed'")}
    n23 = 0
    for e in ev:
        x = json.loads(e["extra"] or "{}")
        old, new = x.get("last_due_date"), x.get("due_date")
        if "due_date" not in x or not old or old == new: continue
        if (e["item_id"], e["event_date"][:16]) in completed: continue          # a repeating card moving on after being done (rule 48)
        n23 += 1
        when = t(e["event_date"]); o, nw = t(old), (t(new) if new else None)
        od = o.astimezone(IST).strftime("%d %b"); nd = nw.astimezone(IST).strftime("%d %b") if nw else "no date"
        it = items.get(e["item_id"], {})
        title = x.get("content") or it.get("content") or "?"
        out.append(M(23, "todoist", pname.get(e["project_id"], ""), (e["id"],), f"Date moved {od} → {nd}: {title}",
                     f"Changed by {who(c, e['initiator'])} on {fmt(when)} IST", Own(who(c, e["initiator"]), "Changed the date (Todoist activity log)"),
                     iso(when), link(e["item_id"]), kind="info"))
        if o.astimezone(IST).date() <= when.astimezone(IST).date() and it and not it.get("checked") and not it.get("is_deleted"):
            out.append(M(24, "todoist", pname.get(e["project_id"], ""), (e["id"],), f"Due {od}, not done, moved to {nd}: {title}",
                         f"Moved by {who(c, e['initiator'])} on {fmt(when)} IST; card still open. Flagged to Anmol.",
                         Own(who(c, e["initiator"]), f"Moved the due date on {fmt(when)} IST (Todoist activity log)"), iso(when), link(e["item_id"])))
    counted[23] = counted[24] = (len(ev), f"{len(ev)} card updates read; {n23} were date changes")
    # 25 (kept on, 22 Dec): a person tagged in a comment must answer within 24 h. Comments are read for nothing else.
    clim = float(c.S["comment_hours"])
    rows = con.execute(f"SELECT n.* FROM td_notes n JOIN td_items i ON i.id=n.item_id WHERE n.is_deleted=0 AND i.project_id IN ({ph}) "
                       "AND n.posted_at>=? ORDER BY n.posted_at", pids + [MONITOR_START]).fetchall()
    by_item = {}
    for n in rows: by_item.setdefault(n["item_id"], []).append(n)
    asked = 0
    for item_id, ns in by_item.items():
        for i, n in enumerate(ns):
            body = n["content"] or ""
            tags = re.findall(r"\[([^\]]+)\]\(todoist-mention://", body)
            if not tags and not re.search(r"(^|\s)@[A-Za-z]", body): continue          # only a tagged person must answer (meeting 22 Dec)
            asked += 1
            if hrs(c.now, t(n["posted_at"])) < clim: continue
            if any(len(re.findall(r"\w+", m["content"] or "")) > 3 and (m["posted_uid"] != n["posted_uid"] or str(m["posted_uid"]) == SHARED_UID)
                   for m in ns[i + 1:]):
                continue
            it = items.get(item_id, {})
            if it.get("checked") or it.get("is_deleted"): continue
            ment = re.findall(r"\]\(todoist-mention://(\d+)", body)
            owner = (Own(who(c, ment[0]), "Tagged in the comment") if ment and str(ment[0]) in c.users else
                     Own(tags[0], "Tagged in the comment") if tags else todo_owner(c, it, "no one tagged could be matched"))
            out.append(M(25, "todoist", pname.get(it.get("project_id"), ""), (n["id"],), f"Comment not answered: {it.get('content') or '?'}",
                         f"Comment by {who(c, n['posted_uid'])} on {fmt(t(n['posted_at']))} IST; no real answer since",
                         owner, n["posted_at"], link(item_id), re.sub(r"\(todoist-mention://[^)]*\)", "", body)))
    counted[25] = (len(rows), f"{len(rows)} comments read for a tag; {asked} tagged someone")
    # 26: In Review too long
    rlim = float(c.S["review_hours"]); n26 = 0
    for it in items.values():
        if it["checked"] or it["is_deleted"] or it["section_id"] not in review: continue
        n26 += 1
        moved = [r for r in con.execute("SELECT event_date, extra, event_type FROM td_activity WHERE item_id=? ORDER BY event_date DESC", (it["id"],))
                 if r[2] == "moved" and json.loads(r[1] or "{}").get("section_id") == it["section_id"]]
        since = t(moved[0][0]) if moved else t(it["added_at"] or it["updated_at"])
        if not since or hrs(c.now, since) < rlim: continue
        out.append(M(26, "todoist", pname.get(it["project_id"], ""), (it["id"], it["section_id"]),   # id does not move with an edit (core-10)
                     f"In Review for {int(hrs(c.now, since) // 24)} day(s): {it['content']}",
                     f"In Review since {fmt(since)} IST" + ("" if moved else " (at least)"),
                     todo_owner(c, it, "the reviewer"), iso(since), link(it["id"])))
    counted[26] = (n26, f"{n26} cards sitting in an In Review section")
    # 31 (was rule 7): an open card past its due date is a miss every day until it is ticked or its date changes. A Todoist deadline
    # counts as a date; Completed cards are skipped; a card in In Review stops counting for the person who did it (rule 46);
    # repeating cards count too (23 Dec audit core-07). Late before 1 Dec = old backlog, listed once, not counted.
    # 32 (was rule 19): a card added from switch-on day with no owner or no due date 24 h after it was added; whoever added it.
    # A card in a Backlog section may have no owner and no date (23 Dec). The shared login counts as no owner.
    crm = c.boards.get("CRM Workflow")
    backlog = {r[0] for r in con.execute("SELECT id FROM td_sections WHERE lower(name) LIKE '%backlog%'")}
    n7 = n19 = 0
    for it in items.values():
        if it["checked"] or it["is_deleted"] or it["section_id"] in skip_sec or (it["content"] or "").startswith("*"): continue
        if it["project_id"] == crm: continue                       # CRM cards are covered by checks 14 to 17
        board = pname.get(it["project_id"], "")
        owner = card_owner(c, it)
        late_on = it["due_date"] or it.get("deadline")
        if it.get("deadline") and it["due_date"] and it["deadline"][:10] < it["due_date"][:10]: late_on = it["deadline"]   # the earlier date
        if late_on: n7 += 1
        if late_on and it["section_id"] not in review:
            due = t(late_on) + (timedelta(days=1) if len(late_on) == 10 else timedelta(0))
            if due <= c.now:
                old = late_on[:10] < MONITOR_START
                what = "deadline" if late_on != it["due_date"] else "due date"
                rep_ = " (repeating card)" if it["is_recurring"] else ""
                out.append(M(31, "todoist", board, (it["id"], late_on),
                             f"{'Old card past its ' + what if old else 'Past its ' + what} {late_on[:10]}: {it['content']}{rep_}",
                             f"Assigned to {owner or 'nobody: needs an owner'}" + (". Late before 1 Dec: old backlog, listed once, not counted." if old else
                                                                   f". Day {day_n(due, 0, c.now)} late."),
                             todo_owner(c, it), iso(due), link(it["id"]), kind="cleanup" if old else "miss"))
        dated = it["due_date"] or it.get("deadline") or it["is_recurring"]
        if (not owner or not dated) and it["section_id"] not in backlog:
            n19 += 1
            added = t(it["added_at"]) if it["added_at"] else None
            if added and hrs(c.now, added) < float(c.S["card_hours"]): continue
            old = (it["added_at"] or "")[:10] < c.switch_on
            lack = " and ".join(x for x, ok in (("owner", owner), ("due date", dated)) if not ok)
            out.append(M(32, "todoist", board, (it["id"], lack), f"{'Old card' if old else 'Card'} with no {lack}: {it['content']}",
                         f"Added by {who(c, it['added_by_uid'])}" + (" before switch-on: listed once for cleanup, not counted." if old else
                                                                    "; needs an owner and a due date, or a move to Backlog"),
                         Own(who(c, it["added_by_uid"]), "Added the card (Todoist)") if it.get("added_by_uid") else
                         Own(NO_OWNER, "Todoist does not say who added the card"), it["added_at"] or MONITOR_START,
                         link(it["id"]), kind="cleanup" if old else "miss"))
    counted[31] = (n7, f"Checked: {n7} open cards with a due date or a Todoist deadline on the 13 non-CRM boards (repeating cards included)")
    counted[32] = (n19, f"{n19} open cards without an owner or a date, outside Backlog sections")
    # every check made on every card, with its result: the board page shows them card by card
    done_ids = done_sections(con)
    flagged = {}
    for x in out:
        m_ = re.search(r"/task/([A-Za-z0-9]+)", x.get("link") or "")
        if m_ and x["check_no"] in (24, 25, 26, 31, 32) and x["kind"] in ("miss", "cleanup"):
            flagged.setdefault((x["check_no"], m_.group(1)), x)
    for it in items.values():
        if it["is_deleted"] or it["project_id"] == crm or (it["content"] or "").startswith("*"): continue
        if it["checked"] and it["section_id"] not in done_ids: continue          # ticked: nothing to check
        board = pname.get(it["project_id"], ""); key = it["project_id"]; title = (it["content"] or "")[:120]
        if it["section_id"] in done_ids:
            PLOG.append(["todoist", key, board, 0, "done", f"{title}|In the Completed column: counted as done, no checks needed", it["id"], None]); continue
        def lg(no, ok_text):
            x = flagged.get((no, it["id"]))
            PLOG.append(["todoist", key, board, no, "not done" if x and x["kind"] == "miss" else "old" if x else "ok",
                         f"{title}|" + (x["title"] + ". " + x["detail"] if x else ok_text), it["id"], (x or {}).get("id")])
        late_on = it["due_date"] or it.get("deadline")
        lg(31, f"Not late (due {late_on[:10]})" if late_on else "No due date to be late against")
        lg(32, "In a Backlog section: no owner or date needed" if it["section_id"] in backlog else "Has an owner and a date")
        lg(24, "Date not moved after it was due")
        if it["section_id"] in review: lg(26, f"In Review for less than {c.S['review_hours']} h")
        if any(n_ for n_ in con.execute("SELECT 1 FROM td_notes WHERE item_id=? AND content LIKE '%todoist-mention://%' LIMIT 1", (it["id"],))):
            lg(25, "Every tagged person answered")

# ---------------------------------------------------------------- new Monitoring Blueprint (22 Dec): checks not covered above
MEETING_CARD = re.compile(r"\b(meeting|meet|call|sync|catch ?up|check[- ]?in|stand ?up|zoom|review session|demo)\b", re.I)
WEEKLY = re.compile(r"\bevery\b.*\b(week|weekly|day|daily|weekday|mon|tue|wed|thu|fri|sat|sun)", re.I)
ACCOUNT_WARN = re.compile(r"verify (your )?identity|identity verification|account (health|review|restricted|suspended|on hold|limited|at risk)|"
                          r"(suspend|restrict)(ed|ion) (of )?(your|our) account|policy violation|terms of service violation|"
                          r"job success score (dropped|fell)|account warning", re.I)
def new_blueprint_checks(con, c, out, counted, proj, up_rooms):
    # 31: every active client needs its weekly meeting scheduled in Todoist (a repeating meeting card, or one dated in the next 7 days)
    seen, n31 = set(), 0
    week_end = (c.now.astimezone(IST) + timedelta(days=7)).date().isoformat()
    for plat, key, name in proj:
        client = client_name(name)
        if not client or client in seen: continue
        seen.add(client); n31 += 1
        board = c.chat_board.get(name) or CLIENT_BOARDS.get(client); pid = c.boards.get(board) if board else None
        cards = [i for i in load_items(con, "project_id=? AND is_deleted=0", (pid,)).values() if not i["checked"]] if pid else []
        ok = [i for i in cards if MEETING_CARD.search(i["content"] or "") and
              ((i["is_recurring"] and WEEKLY.search(i["due_string"] or "")) or c.today <= (i["due_date"] or "")[:10] <= week_end)]
        plog(plat, key, name, 901, None if ok else {"title": "Weekly client meeting not scheduled", "detail": f"no meeting card on {board or 'any board'}"},
             f"Meeting card: {ok[0]['content'][:80]}" if ok else "")
        if ok: continue
        out.append(M(901, plat, name, (client, c.today[:8] + "w" + str(c.now.astimezone(IST).isocalendar()[1])),
                     "Weekly client meeting not scheduled",
                     (f"No repeating meeting card and no meeting card dated in the next 7 days on “{board}”" if pid
                      else "No Todoist board linked to this client, so no meeting can be scheduled there"),
                     owner_of(c, name, key if plat == "whatsapp" else None), c.today + "T00:00:00+05:30", client=client))
    counted[901] = (n31, f"{n31} active clients checked for a weekly meeting card")
    # 32: a warning about our own account must be in Todoist the same day (reads Upwork rooms and team chats; email warnings need Gmail)
    n32 = 0
    since = MONITOR_START
    hits = []
    try:
        if AGENT_DB and os.path.exists(AGENT_DB):
            a = sqlite3.connect(f"file:{AGENT_DB}?mode=ro", uri=True)
            hits += [("upwork", r[0], t(r[1]), r[2]) for r in a.execute(
                "SELECT room_id, created_at, text FROM messages WHERE created_at>=? AND COALESCE(is_own,0)=0", (since,)) if ACCOUNT_WARN.search(r[2] or "")]
            a.close()
    except Exception:
        pass
    hits += [("whatsapp", r[0], t(r[1]), r[2]) for r in con.execute(
        "SELECT chat_id, time, text FROM wa_messages WHERE time>=?", (since,)) if ACCOUNT_WARN.search(r[2] or "")]
    cards = [i for i in load_items(con, "is_deleted=0 AND added_at>=?", (since,)).values()
             if re.search(r"upwork|freelancer", (i["content"] or "") + " " + (i["description"] or ""), re.I)
             and re.search(r"account|verif|identity|warning|suspend|restrict|health", i["content"] or "", re.I)]
    for plat, key, when, text in hits:
        n32 += 1
        day = when.astimezone(IST).date().isoformat()
        if any((i["added_at"] or "")[:10] >= day for i in cards): continue
        end = datetime.fromisoformat(day).replace(tzinfo=IST) + timedelta(days=1)
        if c.now < end: continue
        out.append(M(902, plat, key, (key, iso(when)), "Account warning not put in Todoist",
                     f"Warning seen {fmt(when)} IST; no Todoist card about it was added that day", c.S.get("role_founder") or "Anmol",
                     iso(end), evidence=(text or "")[:400]))
    counted[902] = (n32, f"{n32} account warnings found in Upwork rooms and chats (warnings sent by email need Gmail, set aside)")

# ---------------------------------------------------------------- categories (Telegram and Upwork) and dedupe
def categorise(con, c, up_rooms):
    """Categorise first: Telegram groups and Upwork rooms as lead, active client, old client or not a client.
    Code suggests; a person confirms the unknown ones. Telegram is only read in groups the bot is in."""
    con.execute("DELETE FROM v1_categories")
    def from_card(name):
        card = card_for(c, name)
        if not card: return None, None
        return {"active": "Active client", "lead": "Lead", "closed": "Old client"}[card["stage"]], f"CRM card “{card['content']}” in {card['section']}"
    for key, name, kind, auto, cat in con.execute("SELECT key, name, kind, auto_kind, category FROM places WHERE platform='telegram'").fetchall():
        k = kind or auto
        cc, why = from_card(name) if k == "client" else (None, None)
        if not cc:
            cc, why = (("Active client", "Client group (name says Client)") if k == "client" else
                       ("Not a client", f"Internal team group ({cat or 'internal'})"))
        con.execute("INSERT INTO v1_categories VALUES(?,?,?,?,?)", ("telegram", key, name, cc, why))
    a_stage = {"Active work": "Active client", "Closed / no action": "Old client", "Not moving forward": "Old client"}
    for room, info, active in up_rooms:
        cc, why = from_card(info["name"])
        if not cc:
            cc = a_stage.get(info["stage"] or "", "Lead")
            why = f"Upwork agent stage: {info['stage'] or 'none'}; no CRM card (sales rules apply until sorted)"
        con.execute("INSERT INTO v1_categories VALUES(?,?,?,?,?)", ("upwork", room, info["name"], cc, why))
    try:
        a = sqlite3.connect(f"file:{AGENT_DB}?mode=ro", uri=True, timeout=30)
        for room, name, contact in a.execute("SELECT room_id, name, contact FROM rooms"):
            con.execute("INSERT OR IGNORE INTO v1_categories VALUES(?,?,?,?,?)", ("upwork", room, contact or name, "Not a client", "Hiring room"))
    except Exception:
        pass

PRIORITY = {10: 0, 5: 0, 19: 0, 13: 1, 11: 2}
def dedupe(out):
    """Rules 8 and 57: the same item (one client, one waiting message) caught by two checks, or in both WhatsApp and Telegram, is one miss."""
    first = {}
    for x in sorted(out, key=lambda x: (PRIORITY.get(x["check_no"], 9), x["since"] or "")):
        x["dup_of"] = None
        if x["check_no"] not in PRIORITY or not x.get("client"): continue
        # 23 Dec audit (core-12): only the SAME item is merged: same client and the same waiting message, not just one first name
        k = (x["client"], (x["since"] or "")[:16])
        if k in first:
            x["dup_of"] = first[k]["id"]
            first[k]["detail"] += f" · Also: check {LABEL(x['check_no'])} on {x['place']} ({x['title']})"
        else:
            first[k] = x

# ---------------------------------------------------------------- stage 2 cost test (no AI call: measures what would be sent)
DROP = re.compile(r"^\W*(ok(ay)?|k|thanks?( you)?|thank u|ty|noted|sure|great|perfect|done|yes|no|👍|🙏|👌)?\W*$", re.I)
def cost_test(con, c, proj, sales):
    """'Use little AI' rules 4 to 6: one call a day with each client's new messages (emoji, ok, thanks, media and system messages
    dropped by code) plus that client's open card titles. Measured on the last 14 days; tokens ~ characters / 4."""
    days = []
    chats = list(proj) + [("whatsapp", k, n) for k, n in sales]
    titles = 0
    for name in {CLIENT_BOARDS.get(client_name(n)) for _, _, n in chats} - {None}:
        pid = c.boards.get(name)
        if pid:
            titles += sum(len(r[0] or "") + 4 for r in con.execute("SELECT content FROM td_items WHERE project_id=? AND checked=0 AND is_deleted=0", (pid,)))
    for d in range(14, 0, -1):
        day = (c.now.astimezone(IST) - timedelta(days=d)).date()
        start = datetime(day.year, day.month, day.day, tzinfo=IST)
        lo = start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        hi = (start + timedelta(days=1)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        chars = msgs = with_msgs = 0
        for p, k, n in chats:
            rows = (con.execute("SELECT text FROM wa_messages WHERE chat_id=? AND time>=? AND time<? AND COALESCE(mtype,'chat') IN ('chat','text')", (k, lo, hi))
                    if p == "whatsapp" else con.execute("SELECT text FROM tg_messages WHERE chat_id=? AND time>=? AND time<?", (k, lo, hi)))
            kept = [r[0] for r in rows if r[0] and not DROP.match(r[0]) and re.search(r"[A-Za-z0-9]", r[0])]
            if kept: with_msgs += 1
            msgs += len(kept); chars += sum(len(x) + 20 for x in kept)
        tin = 700 + (chars + titles) // 4 if msgs else 0          # 700 = the fixed, cached instructions
        tout = 150 + 60 * with_msgs if msgs else 0
        days.append({"day": day.isoformat(), "messages": msgs, "in": tin, "out": tout})
    tot_in = sum(x["in"] for x in days); tot_out = sum(x["out"] for x in days)
    month_in, month_out = tot_in * 30 / 14, tot_out * 30 / 14
    res = {"days": days, "msgs_per_day": round(sum(x["messages"] for x in days) / 14, 1), "tokens_month": int(month_in + month_out),
           "usd_month": round(month_in / 1e6 * 0.075 + month_out / 1e6 * 0.30, 4),
           "note": "Measured on the last 14 days of real client messages, without calling the AI (tokens ≈ characters ÷ 4). "
                   "Price: Groq gpt-oss-20b paid rates; on the free plan it is $0."}
    con.execute("INSERT OR REPLACE INTO state(k,v) VALUES('v1_cost_test',?)", (json.dumps(res),))
    return res

# ---------------------------------------------------------------- run
def main():
    PLOG.clear()
    con = db()
    try:
        S = settings(con); con.commit()
        boards = dict(con.execute("SELECT name, id FROM td_projects WHERE is_deleted=0 AND name IN (%s)" % ",".join("?" * len(BOARDS)), BOARDS).fetchall())
        note = ""
        if TOKEN:
            try: sync_activity(con, boards)
            except Exception as e: note = f"Todoist activity not refreshed this run ({str(e)[:60]}); using what we have"
        con.commit()
        if CONFIG_ERROR or not BOARDS:
            run(con, "v1", False, "FAULT: " + (CONFIG_ERROR or "no boards in the client list config") + "; nothing checked, open misses kept")
            con.commit(); return
        c = load(con, S)
        names = team_names(con) + [p for p in getattr(c, "team_people", []) if p not in team_names(con)]
        out, counted = [], {}
        proj, sales = chat_checks(con, c, names, out, counted)
        up_rooms = upwork(con, c, names, out, counted)
        crm_checks(con, c, out, counted, proj, sales, up_rooms)
        todoist_checks(con, c, out, counted)
        new_blueprint_checks(con, c, out, counted, proj, up_rooms)
        c.owner_of = lambda name, key=None: owner_of(c, name, key)
        c.client_boards_lower = {k.lower() for k in CLIENT_BOARDS}
        c.hiring_chats = [(k, n, wa_msgs(con, k)) for k, n in con.execute(
            "SELECT key, name FROM places WHERE platform='whatsapp' AND category IN ('Hiring','Hackathon')").fetchall()]
        c.hiring_chats = [x for x in c.hiring_chats if x[2]]
        if CFG.get("wa_labels"): c.hiring_chats = []        # 23 Dec: only Watched chats are read; hiring chats: build nothing yet (item 46)
        c.plog = plog
        bp.run(con, c, M, out, counted, names)
        # group B: the AI checks (once a day; preview until switched on)
        def rows_for(client):
            board = CLIENT_BOARDS.get(client)
            pids = [p for p in (c.boards.get(board) if board else None, c.boards.get("CRM Workflow")) if p]
            out_ = []
            for p in pids:
                for it in load_items(con, "project_id=? AND is_deleted=0", (p,)).values():
                    if p == c.boards.get("CRM Workflow") and client not in (it["content"] or "").lower(): continue
                    out_.append(it)
            return out_
        c.card_rows_for_client = rows_for
        c.cards_for_client = lambda client: [it["content"] for it in rows_for(client) if not it["checked"]]
        import ai_v1
        try:
            ai_note = ai_v1.run_ai(con, c)
        except Exception as e:
            ai_note = f"AI run failed: {str(e)[:80]}"
        con.commit()
        ai_v1.judge(con, c, M, out)
        categorise(con, c, up_rooms)
        dedupe(out)
        last = con.execute("SELECT v FROM state WHERE k='v1_cost_at'").fetchone()
        if not last or time.time() - float(last[0]) > 6 * 3600:
            cost_test(con, c, proj, sales)
            con.execute("INSERT OR REPLACE INTO state(k,v) VALUES('v1_cost_at',?)", (str(time.time()),))
        n = now_iso(); ids = set()
        for x in out:
            ids.add(x["id"])
            row = {k: x.get(k) for k in ("id", "check_no", "platform", "place", "title", "detail", "evidence", "owner", "owner_why", "since", "link", "kind", "dup_of")}
            row["n"] = n
            con.execute("INSERT INTO v1_misses(id,check_no,platform,place,title,detail,evidence,owner,owner_why,since,link,kind,dup_of,first_seen,last_seen) "
                        "VALUES(:id,:check_no,:platform,:place,:title,:detail,:evidence,:owner,:owner_why,:since,:link,:kind,:dup_of,:n,:n) ON CONFLICT(id) DO UPDATE SET "
                        "title=excluded.title, detail=excluded.detail, evidence=excluded.evidence, owner=excluded.owner, owner_why=excluded.owner_why, kind=excluded.kind, "
                        "dup_of=excluded.dup_of, last_seen=excluded.last_seen, closed_at=NULL", row)
        # a faulty source closes nothing: its open misses stay open until the source is read again (23 Dec audit core-13)
        keep_plat = set(c.faulty)
        keep_checks = {18, 19, 22} if "upwork" in c.faulty else set()
        for (i, plat_, no_) in con.execute("SELECT id, platform, check_no FROM v1_misses WHERE closed_at IS NULL").fetchall():
            if i not in ids and plat_ not in keep_plat and no_ not in keep_checks:
                con.execute("UPDATE v1_misses SET closed_at=? WHERE id=?", (n, i))
        # every miss has its line in the check log, even from checks that log only what they find (24 Dec: developer checks list)
        # each miss is tied to exactly one line, so the Why page and the Excel file point at the right item
        have = {p[7] for p in PLOG if p[7]}
        for x in out:
            if x["check_no"] == 23 or x["kind"] not in ("miss", "cleanup") or x["id"] in have: continue
            tid = re.search(r"/task/([A-Za-z0-9]+)", x.get("link") or "")
            tid = tid.group(1) if tid else x.get("item")
            res = "not done" if x["kind"] == "miss" else "old"
            row = next((p for p in PLOG if p[3] == x["check_no"] and not p[7] and p[4] == res and
                        ((tid and p[6] == tid) or (not tid and (p[2] == x["place"] or p[1] == x["place"])))), None)
            if row: row[7] = x["id"]
            else: PLOG.append([x["platform"], x["place"] or "", x["place"] or "", x["check_no"], res, f"{x['title']}. {x['detail'] or ''}", tid, x["id"]])
            have.add(x["id"])
        import commands, numbering
        commands.apply_wrong(con, out, PLOG)       # 28 Dec: flags a person marked as wrong
        numbering.number_all(con, PLOG, out)       # 27 Dec: W003, T0123 ... and one ID for every check on them
        con.execute("DELETE FROM v1_place_log")
        con.executemany("INSERT INTO v1_place_log(platform,key,place,check_no,result,detail,item,miss_id,num,nth,at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                        [tuple(p) + (n,) for p in PLOG])
        con.executemany("UPDATE v1_misses SET num=?, nth=? WHERE id=?", [(x["num"], x["nth"], x["id"]) for x in out])
        con.executemany("UPDATE v1_misses SET kind=? WHERE id=?", [(x["kind"], x["id"]) for x in out if x["kind"] == "wrong"])
        # the CRM card behind each client number, so "W045 date 5 Jan" finds it
        P = {("W", k): n_ for k, n_ in c.wa_names.items()} | {(numbering.KIND[r[0]], r[1]): r[2] for r in con.execute("SELECT platform, key, name FROM places WHERE platform IN ('telegram','upwork')")}
        for kind, no, key, nm in con.execute("SELECT kind, no, key, name FROM numbers WHERE kind IN ('W','G','U','C')").fetchall():
            if kind == "C" and not key.startswith("name:"): continue
            nm = P.get((kind, key), nm); cd = card_for(c, nm, key if kind == "W" else None, key if kind == "U" else None)
            con.execute("UPDATE numbers SET card_id=? WHERE kind=? AND no=?", (cd["id"] if cd else None, kind, no))
        con.execute("DELETE FROM v1_checked")
        for k, (cnt, d) in counted.items():
            con.execute("INSERT INTO v1_checked(check_no,checked,note,at) VALUES(?,?,?,?)", (k, cnt, d, n))
        con.execute("INSERT OR REPLACE INTO state(k,v) VALUES('v1_missing_chats',?)", (json.dumps(c.missing),))
        con.execute("INSERT OR REPLACE INTO state(k,v) VALUES('v1_needs_label',?)", (json.dumps(c.needs_label),))
        miss = sum(1 for x in out if x["kind"] == "miss" and not x["dup_of"])
        fault = "; ".join(f"FAULT {k}: {v}" for k, v in c.faulty.items())
        run(con, "v1", not c.faulty, (fault + "; " if fault else "") + f"AI: {ai_note}; {miss} misses counted; {sum(1 for x in out if x['kind'] == 'cleanup')} old cards for cleanup; "
                             f"{sum(1 for x in out if x['check_no'] == 23)} date changes" + (f"; {note}" if note else ""))
    except Exception as e:
        run(con, "v1", False, e); con.commit(); raise
    con.commit(); con.close()

if __name__ == "__main__":
    main()
