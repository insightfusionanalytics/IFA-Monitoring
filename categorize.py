"""Step 1 of categories: puts every chat, room and Todoist project into a category and a project.
Rules only, each with a reason the admin can see; the admin can change any of them and the change is kept."""
import json, os, re
from common import db

CATEGORIES = ["Project Management", "Sales", "Hiring", "Hackathon", "Product Development", "Management Tasks",
              "Finance & Legal", "Rest", "Unsorted"]
GENERIC = set("""ifa client clients int stock stocks cfd ftmo mt5 ea mt5/ea algo algotrading trading trader strategy strategies development dev
developmen project projects platform system bot audit software building the and for of a an with to in on by team ops claude int
optimisation optimization backtesting options option execution engine prediction market spread put copier screener sports
indicator us web website pdf extractor agentic workflow automation live research reverse engineer automated creation pilot
deployed draft template blueprint demo test new lead individual personal group global digital currency partners app
2025 2026 01 02 03 04 05 06 07 08 09 10 11 12 gex edge pulse silver bullet mnq signal entry copy maturity assessment quant
csharp c sharp sharp trade upwork crypto""".split())
try:   # extra generic words (product names) kept with the client lists on the server
    GENERIC |= set(json.load(open(os.environ.get("IFA_V1_CONFIG", "/etc/ifa-monitor-v1.json"), encoding="utf-8")).get("generic_words", []))
except (OSError, ValueError):
    pass
RULES = [  # (pattern on the name, category, reason)
    (r"\b(applicants?|shortlist(ed)?|interns?|trial|tutors?|hiring|candidates?|recruit\w*|interview\w*|skillquest)\b", "Hiring", "name says hiring"),
    (r"\b(hackathon|test task)\b", "Hackathon", "name says hackathon or test task"),
    (r"\b(upwork client pipeline|crm|sales|preactive|pre-active|leads?|money expo)\b", "Sales", "name says sales, CRM or pipeline"),
    (r"\b(accounts|compliance|finance|legal|loan|tax|gst|invoice)\b", "Finance & Legal", "name says accounts, finance or compliance"),
    (r"\bclient project audits?\b", "Project Management", "client audits group"),
    (r"\b(mistakes spotted|management|daily report|account access|recurring checks|ops hub|operations|overall tasks|"
     r"team guides|all projects|core team|internal projects|monitoring|checklist)\b", "Management Tasks", "name says management or team operations"),
    (r"\b(product dev\w*|strategy dev|client portal|code translator|admin dashboard|web development|fullstack|"
     r"strategy (research|notation|factory|confirmation)|automated strategy|reverse engineer|ai live trading|tiny agent|portfolio|"
     r"client journey|varun venture|website)\b", "Product Development", "name says product or internal build"),
]

def tokens(name):
    """Distinctive words in a name (people, companies), used to link the same client across platforms."""
    out = set()
    for w in re.findall(r"[A-Za-z][A-Za-z']+", name or ""):
        lw = w.lower()
        if lw not in GENERIC and len(lw) >= 3 and (w[0].isupper() or len(lw) >= 6):
            out.add(lw)
    return out

def client_segments(name):
    """'IFA - Client - EA optimisation - Alex - Stock' -> ['EA optimisation', 'Alex']"""
    segs = [s.strip() for s in re.split(r"\s+-\s+|\s+—\s+|<>", name or "") if s.strip()]
    return [s for s in segs if s.lower() not in ("ifa", "client", "int", "stock", "cfd", "ftmo", "ifa- client")]

def client_name(name):
    segs = client_segments(name)
    # the client is usually a segment of one or two proper words with no generic word
    best = [s for s in segs if tokens(s) and all(w.lower() not in GENERIC for w in re.findall(r"[A-Za-z']+", s))]
    return (best[-1] if best else (segs[-1] if segs else name)).strip()

def build_clients(con):
    """Client projects come from the client groups (WhatsApp, Telegram) and client-looking Todoist projects."""
    clients = {}
    skip = r"pipeline|audits|\bint\b|internal|blueprint|template|demo|\btest\b|\bbot\b|histor"
    for p, n, info in con.execute("SELECT platform, name, info FROM places WHERE platform IN ('whatsapp','telegram')"):
        is_group = p == "telegram" or '"is_group": true' in (info or "")
        if is_group and re.search(r"\bclient\b", n or "", re.I) and not re.search(skip, n or "", re.I):
            clients.setdefault(client_name(n), set()).update(tokens(client_name(n)))
    for (n,) in con.execute("SELECT name FROM td_projects WHERE is_deleted=0"):
        if re.search(r" — ", n or "") and not re.search(skip, n or "", re.I):
            c = n.split(" — ")[0].strip()
            clients.setdefault(c, set()).update(tokens(c))
    # merge clients that share a distinctive word (e.g. "Vikram Kumar" and "Vikram"); the shortest name is kept
    merged = {}
    for c, tk in sorted(clients.items(), key=lambda x: len(x[0])):
        hit = next((m for m, mt in merged.items() if tk & mt), None)
        if hit: merged[hit] |= tk
        elif tk: merged[c] = set(tk)
    return merged

def match_client(name, clients):
    """Same client only when the full name matches (first and last) or, for clients known by one name, the first name matches."""
    tk = tokens(name)
    words = [w.lower() for w in re.findall(r"[A-Za-z][A-Za-z']+", name or "") if w.lower() not in GENERIC]
    first = words[0] if words else None
    hits = []
    for c, ct in clients.items():
        common = tk & ct
        if len(ct) >= 2 and len(common) >= 2: hits.append((c, len(common)))
        elif len(ct) == 1 and common and (first in ct or not re.search(r"[A-Za-z]+\s+[A-Za-z]+", name or "") or " - " in name):
            hits.append((c, 1))
    return max(hits, key=lambda x: x[1])[0] if hits else None

HIRE_WORDS = r"(?i)^(ifa|insight fusion analytics|applicants?|shortlist(ed)?|interns?|selected|trial( round)?|test task done|hiring)$"

def hiring_project(name):
    segs = [s.strip() for s in re.split(r"\s+-\s+", name or "") if s.strip()]
    keep = [s for s in segs if not re.match(HIRE_WORDS, s)]
    return (keep[-1] if keep else "Hiring (general)")[:60]

def categorize(platform, name, info, kind, clients, team_names):
    n = name or ""
    is_direct = platform == "whatsapp" and not info.get("is_group", True)
    if is_direct and any(t in n.lower() for t in team_names):
        return "Management Tasks", "Team chats", "direct chat with an IFA person"
    if platform == "upwork":
        if kind == "hiring":
            topic = re.split(r"[:(]", info.get("topic") or "")[0].strip()
            return "Hiring", (topic or "Upwork applicants")[:60], "Upwork applicant room"
        c = match_client(n, clients)
        if c: return "Project Management", c, f"Upwork client room; same client as project {c}"
        return "Sales", n.split(",")[0][:60], "Upwork client room with no project yet: a lead"
    if platform == "todoist" and re.search(r"blueprint|template|\bdemo\b|\btest\b", n, re.I):
        return "Rest", "Templates and tests", "Todoist template, blueprint, demo or test"
    for pat, cat, why in RULES:
        if re.search(pat, n, re.I):
            if cat == "Product Development" and platform != "todoist" and re.search(r"\bclient\b", n, re.I) and "portal" not in n.lower():
                break
            if cat == "Project Management":
                return cat, "Client project audits", why
            return cat, hiring_project(n) if cat in ("Hiring", "Hackathon") and platform == "whatsapp" else re.sub(r"^\d{4}-\d{2}\s+", "", n)[:60], why
    is_client_group = re.search(r"\bclient\b", n, re.I) and not is_direct
    c = match_client(n, clients)
    if is_client_group or (c and platform in ("todoist", "whatsapp", "telegram")):
        c = c or client_name(n)
        return "Project Management", c, ("client group" if is_client_group else f"same client as project {c}")
    if is_direct:
        return "Unsorted", "Direct chats", "direct chat: no rule matched, admin to place"
    if re.search(r"\b(ifa\s*-\s*int|internal)\b", n, re.I):
        return "Management Tasks", re.sub(r"(?i)^ifa\s*-\s*int\s*-\s*", "", n)[:60], "internal IFA group"
    if platform == "todoist":
        return "Rest", re.sub(r"^\d{4}-\d{2}\s+", "", n)[:60], "Todoist project: no rule matched"
    return "Unsorted", n[:60], "no rule matched, admin to place"

def run(con=None):
    own = con is None
    con = con or db()
    import json, rules
    team = rules.team_names(con)
    clients = build_clients(con)
    n = 0
    for r in con.execute("SELECT platform, key, name, info, COALESCE(kind, auto_kind), cat_by FROM places").fetchall():
        if r[5] in ("admin", "list"): continue
        cat, proj, why = categorize(r[0], r[2], json.loads(r[3] or "{}"), r[4], clients, team)
        con.execute("UPDATE places SET category=?, project=?, cat_reason=?, cat_by='auto' WHERE platform=? AND key=?", (cat, proj, why, r[0], r[1]))
        n += 1
    n += apply_list_and_suggest(con)
    if own: con.commit(); con.close()
    return n

LIST_CATS = {"Project checks": ("Project Management", "Active client"), "Sales checks": ("Sales", "Lead"),
             "Follow up only (CRM card)": ("Project Management", "Inactive client")}

def apply_list_and_suggest(con):
    """Anmol's confirmed client list wins over the guess (cat_by='list'); admin decisions are never touched.
    Every chat still unsorted gets a suggestion the admin can accept with one click, and waits on the Categories page."""
    try:
        scope = json.load(open(os.environ.get("IFA_V1_CONFIG", "/etc/ifa-monitor-v1.json"), encoding="utf-8")).get("client_chats", [])
    except (OSError, ValueError):
        scope = []
    norm = lambda s: re.sub(r"[^a-z0-9]", "", (s or "").lower())
    digits = lambda s: re.sub(r"\D", "", s or "")
    places = con.execute("SELECT key, name, cat_by FROM places WHERE platform='whatsapp'").fetchall()
    by = {}
    for k, n, cb in places:
        by.setdefault(norm(n), (k, cb))
        if len(digits(n)) >= 8: by.setdefault("tel" + digits(n)[-10:], (k, cb))
    n = 0
    for name, typ, chk in scope:
        hit = by.get(norm(name)) or (by.get("tel" + digits(name)[-10:]) if len(digits(name)) >= 8 else None)
        if not hit or hit[1] == "admin" or chk not in LIST_CATS: continue
        cat, label = LIST_CATS[chk]
        con.execute("UPDATE places SET category=?, label=?, cat_reason=?, cat_by='list' WHERE platform='whatsapp' AND key=?",
                    (cat, label, f"Anmol's client list: {chk}", hit[0])); n += 1
    # suggestions: who writes in the one to one chat, and which groups that person writes in
    groups = {}
    for key, cat, name in con.execute("SELECT key, category, name FROM places WHERE platform='whatsapp' AND key LIKE '%@g.us' AND category NOT IN ('Unsorted')"):
        for (a,) in con.execute("SELECT DISTINCT lower(author) FROM wa_messages WHERE chat_id=? AND COALESCE(from_me,0)=0 AND author IS NOT NULL", (key,)):
            groups.setdefault(a, []).append((cat, name))
    for key, name, info in con.execute("SELECT key, name, info FROM places WHERE platform IN ('whatsapp','telegram') AND category='Unsorted' "
                                       "AND COALESCE(cat_by,'auto')!='admin'").fetchall():
        authors = [a for (a,) in con.execute("SELECT DISTINCT lower(author) FROM wa_messages WHERE chat_id=? AND COALESCE(from_me,0)=0 AND author IS NOT NULL", (key,))]
        seen = [g for a in authors for g in groups.get(a, [])]
        sug, why = None, None
        if seen:
            from collections import Counter
            cat, cnt = Counter(g[0] for g in seen).most_common(1)[0]
            sug, why = cat, f"writes in {', '.join(sorted({g[1] for g in seen if g[0] == cat})[:2])}"
        elif re.search(r"applicant|intern|hiring|resume|cv\b", name or "", re.I):
            sug, why = "Hiring", "name looks like hiring"
        else:
            text = " ".join((r[0] or "") for r in con.execute("SELECT text FROM wa_messages WHERE chat_id=? AND COALESCE(from_me,0)=0 ORDER BY time DESC LIMIT 15", (key,)))
            if re.search(r"\b(intern(ship)?|resume|cv|role|roles|job|vacanc|apply|applied|applicant|trial (project|task)|stipend|interview|fresher|hiring|position)\b", text, re.I):
                sug, why = "Hiring", "their messages ask about a role, trial or internship"
            elif not text.strip():
                sug, why = "Rest", "no messages from them since 1 Dec and not on the client list"
            elif re.search(r"\b(backtest|strategy|indicator|quote|price|budget|algo|trading bot|pine ?script|mt[45]|ninjatrader|project for|need (a|an) (developer|bot))\b", text, re.I):
                sug, why = "Sales", "their messages ask for trading or development work"
        con.execute("UPDATE places SET suggest=?, suggest_why=? WHERE platform IN ('whatsapp','telegram') AND key=?", (sug, why, key))
    return n
