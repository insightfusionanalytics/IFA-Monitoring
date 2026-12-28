"""IFA monitoring web app (step 1): WhatsApp intake, sign-in, and the coverage page.
Plain Python standard library; runs on 127.0.0.1 behind nginx."""
import hashlib, hmac, html, json, os, re, secrets, time, urllib.parse
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from common import db, run, mask, upsert_place, now_iso
import coverage, categorize

WA_KEY = os.environ["WHATSAPP_INGEST_KEY"]
SECRET = os.environ["COLLECTOR_SECRET"].encode()
HOST = os.environ.get("MONITORING_HOST", "monitoring.insightfusionanalytics.com")
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "1") == "1"
SESSION_DAYS = 14
OPEN_ACCESS = os.environ.get("OPEN_ACCESS", "0") == "1"      # no sign-in for now (asked 20 Dec); set to 0 to turn sign-in back on
MAX_BODY = 20 * 1024 * 1024
WA_KINDS = {"client", "hiring", "internal"}

# ---------- passwords and sessions ----------
def hash_pw(pw):
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1)
    return "scrypt$" + salt.hex() + "$" + h.hex()

def check_pw(pw, stored):
    try:
        _, salt, h = stored.split("$")
        return hmac.compare_digest(hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1).hex(), h)
    except Exception:
        return False

def make_session(user):
    exp = int(time.time()) + SESSION_DAYS * 86400
    msg = f"{user}|{exp}"
    return msg + "|" + hmac.new(SECRET, msg.encode(), hashlib.sha256).hexdigest()

def read_session(val):
    try:
        user, exp, sig = val.rsplit("|", 2)
        if int(exp) < time.time(): return None
        if hmac.compare_digest(sig, hmac.new(SECRET, f"{user}|{exp}".encode(), hashlib.sha256).hexdigest()):
            return user
    except Exception:
        pass
    return None

def new_invite(username, role="admin", hours=48):
    tok = secrets.token_urlsafe(24)
    con = db()
    con.execute("INSERT INTO invites(token_hash,username,role,expires_at) VALUES(?,?,?,?)",
                (hashlib.sha256(tok.encode()).hexdigest(), username, role,
                 (datetime.now(timezone.utc) + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")))
    con.commit(); con.close()
    return f"https://{HOST}/setup?t={tok}"

# ---------- WhatsApp intake ----------
def take_whatsapp(body):
    rows, places, bad = [], [], 0
    for line in body.decode("utf-8", "replace").splitlines():
        if not line.strip(): continue
        try:
            r = json.loads(line)
            if r.get("type") == "place":
                places.append(r); continue
            rows.append((str(r["id"]), r.get("group_name"), r.get("group"), r.get("kind"), r.get("time"), r.get("who"),
                         mask(r.get("text")), r.get("chat_id"), r.get("author"),
                         None if r.get("from_me") is None else int(bool(r.get("from_me"))), r.get("mtype"), r.get("quoted_id")))
        except Exception:
            bad += 1
    con = db()
    before = con.total_changes
    con.executemany("INSERT INTO wa_messages(id,group_name,grp,kind,time,who,text,chat_id,author,from_me,mtype,quoted_id) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET chat_id=COALESCE(excluded.chat_id,chat_id), "
                    "author=COALESCE(excluded.author,author), from_me=COALESCE(excluded.from_me,from_me), "
                    "mtype=COALESCE(excluded.mtype,mtype), quoted_id=COALESCE(excluded.quoted_id,quoted_id), "
                    "kind=excluded.kind, group_name=excluded.group_name, text=excluded.text", rows)
    new = con.total_changes - before
    for p in places:
        k = p.get("kind")
        auto = k if k in WA_KINDS else ("direct" if not p.get("is_group") else "other")
        last = datetime.fromtimestamp(p["last"], timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if p.get("last") else None
        upsert_place(con, "whatsapp", p["chat_id"], p.get("name") or p["chat_id"], auto, last,
                     {"is_group": bool(p.get("is_group")), "members": p.get("members"), "archived": bool(p.get("archived")),
                      "community": bool(p.get("community"))})
    if places:
        con.execute("INSERT OR REPLACE INTO state(k,v) VALUES('wa_places_at',?)", (now_iso(),))
    run(con, "whatsapp", True, f"{len(rows)} messages received ({new} new or updated), {len(places)} chats listed, {bad} unreadable")
    con.commit(); con.close()
    return {"ok": True, "received": len(rows), "places": len(places)}

# ---------- pages (same look as the IFA Upwork dashboard) ----------
E = html.escape
IST = timezone(timedelta(hours=5, minutes=30))
PLAT = {"whatsapp": "WhatsApp", "telegram": "Telegram", "todoist": "Todoist", "upwork": "Upwork", "crm": "CRM"}
PLAT_TONE = {"whatsapp": "t1", "telegram": "t2", "todoist": "t3", "upwork": "t0", "crm": "t4"}
SEV = {"Critical": 0, "High": 1, "Medium": 2, "Low": 3}
ICON = {
    "home": '<svg viewBox="0 0 24 24"><path d="M4 11l8-7 8 7v8a1 1 0 0 1-1 1h-4v-6H9v6H5a1 1 0 0 1-1-1z"/></svg>',
    "alert": '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="8.5"/><path d="M12 7.5v5M12 16h.01"/></svg>',
    "list": '<svg viewBox="0 0 24 24"><path d="M9 6.5h11M9 12h11M9 17.5h11"/><path d="M4.5 6.5l1 1 2-2M4.5 12l1 1 2-2M4.5 17.5l1 1 2-2"/></svg>',
    "eye": '<svg viewBox="0 0 24 24"><path d="M2.5 12s3.5-6.5 9.5-6.5S21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12z"/><circle cx="12" cy="12" r="2.8"/></svg>',
    "card": '<svg viewBox="0 0 24 24"><rect x="4" y="4" width="16" height="16" rx="3"/><path d="M8 15v-3M12 15V9M16 15v-5"/></svg>',
    "chat": '<svg viewBox="0 0 24 24"><path d="M5 18.5l-1 2 .2-4A7.5 7.5 0 1 1 7.5 19z"/><path d="M8.5 11h7M8.5 14h4"/></svg>',
    "menu": '<svg viewBox="0 0 24 24"><path d="M4 7h16M4 12h16M4 17h16"/></svg>',
    "clock": '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/></svg>',
    "send": '<svg viewBox="0 0 24 24"><path d="M21 3L10 14"/><path d="M21 3l-7 18-4-7-7-4z"/></svg>',
    "check": '<svg viewBox="0 0 24 24"><rect x="4" y="4" width="16" height="16" rx="3"/><path d="M8.5 12l2.5 2.5 4.5-5"/></svg>',
    "brief": '<svg viewBox="0 0 24 24"><rect x="3.5" y="7" width="17" height="12.5" rx="2"/><path d="M9 7V5.5A1.5 1.5 0 0 1 10.5 4h3A1.5 1.5 0 0 1 15 5.5V7M3.5 12.5h17"/></svg>',
    "crm": '<svg viewBox="0 0 24 24"><rect x="3.5" y="5" width="17" height="14" rx="2"/><circle cx="9" cy="11" r="2.2"/><path d="M5.8 16.2c.6-1.6 1.8-2.4 3.2-2.4s2.6.8 3.2 2.4M14.5 10h3.5M14.5 13.5h3.5"/></svg>',
    "ext": '<svg viewBox="0 0 24 24"><path d="M14 4h6v6M20 4l-9 9"/><path d="M18 14v4.5a1.5 1.5 0 0 1-1.5 1.5h-11A1.5 1.5 0 0 1 4 18.5v-11A1.5 1.5 0 0 1 5.5 6H10"/></svg>',
    "back": '<svg viewBox="0 0 24 24"><path d="M15 6l-6 6 6 6"/></svg>',
    "broom": '<svg viewBox="0 0 24 24"><path d="M4 20h16M7 20l1.5-6h7L17 20M12 14V4"/></svg>',
    "gear": '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="3"/><path d="M12 3v2.5M12 18.5V21M3 12h2.5M18.5 12H21M5.6 5.6l1.8 1.8M16.6 16.6l1.8 1.8M5.6 18.4l1.8-1.8M16.6 7.4l1.8-1.8"/></svg>',
    "tag": '<svg viewBox="0 0 24 24"><path d="M3.5 12.5V4.5a1 1 0 0 1 1-1h8l8 8-9 9z"/><circle cx="8" cy="8" r="1.4"/></svg>',
    "coin": '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="8.5"/><path d="M14.5 9.2c-.5-.8-1.4-1.2-2.5-1.2-1.4 0-2.5.8-2.5 2s1.1 1.6 2.5 2 2.5.8 2.5 2-1.1 2-2.5 2c-1.1 0-2-.4-2.5-1.2M12 6.5V8M12 16v1.5"/></svg>',
    "file": '<svg viewBox="0 0 24 24"><path d="M6 3.5h8l4 4v13H6z"/><path d="M14 3.5v4h4M9 12h6M9 15.5h6"/></svg>',
    "refresh": '<svg viewBox="0 0 24 24"><path d="M20 11a8 8 0 0 0-14.5-4.5L4 8M4 4v4h4M4 13a8 8 0 0 0 14.5 4.5L20 16M20 20v-4h-4"/></svg>',
}

JS_VER = hashlib.md5(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "board.js"), "rb").read()).hexdigest()[:10]
CSS_VER = hashlib.md5(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "style.css"), "rb").read()).hexdigest()[:10]

FAVICON = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect width="32" height="32" rx="7" fill="#16162a"/>'
           '<path d="M9 21V11M14 21l4-10 4 10M15.5 17.5h5" stroke="#fff" stroke-width="2.4" fill="none" stroke-linecap="round" stroke-linejoin="round"/></svg>')

# The side menu slides in and out on every page, like Todoist (button or the M key). Remembered in the browser; set before the first paint so it never jumps.
SIDE_HEAD = "<script>try{if(localStorage.getItem('ifaSide')=='0')document.documentElement.classList.add('ns')}catch(e){}</script>"
SIDE_BTN = ('<button class="side-tog" id="stog" type="button" aria-label="Open or close the menu" aria-controls="side" aria-expanded="true" title="Open or close the menu (M)">'
            '<svg viewBox="0 0 24 24"><rect x="3.5" y="4.5" width="17" height="15" rx="2.5"/><path d="M9.5 4.5v15"/></svg></button>')

KEEP_JS = """<script>
(function(){
 var h = document.documentElement, b = document.getElementById('stog'); if (!b) return;
 function mark(){ b.setAttribute('aria-expanded', !h.classList.contains('ns')); }
 function flip(){ h.classList.add('sa'); var shut = h.classList.toggle('ns'); mark(); try { localStorage.setItem('ifaSide', shut ? '0' : '1'); } catch(e) {} }
 mark(); b.addEventListener('click', flip);
 document.addEventListener('keydown', function(e){
  if (e.key.toLowerCase() != 'm' || e.ctrlKey || e.metaKey || e.altKey || e.repeat || window.innerWidth <= 760) return;
  if (/^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName) || e.target.isContentEditable || document.querySelector('dialog[open]')) return;
  flip(); });
})();
(function(){
 var S; try { S = window.localStorage; S.setItem('ifaT','1'); } catch(e) { S = null; }
 function get(k, d){ try { var v = S && S.getItem(k); return v ? JSON.parse(v) : d; } catch(e) { return d; } }
 function put(k, v){ try { S && S.setItem(k, JSON.stringify(v)); } catch(e) {} }
 var path = location.pathname + (location.pathname == '/group' ? location.search : '');
 function key(d){ var parts = [], x = d;
  while (x) { if (x.tagName == 'DETAILS') { var s = x.querySelector(':scope > summary'); var n = s && (s.querySelector('span') || s);
     parts.unshift((n ? n.textContent : '').replace(/\\s+/g, ' ').trim().slice(0, 80)); }
   x = x.parentElement; }
  return path + '|' + parts.join('>'); }
 var open = get('ifaOpen', {}), q = document.getElementById('q'), restoring = true;
 document.querySelectorAll('details:not(.bd-disp)').forEach(function(d){ var k = key(d); if (k in open) d.open = open[k]; });
 if (q) { var sq = get('ifaQ', {})[path]; if (sq) { q.value = sq; if (window.flt) flt(sq); } }
 restoring = false;
 document.addEventListener('toggle', function(e){ var d = e.target;
  if (restoring || d.tagName != 'DETAILS' || (q && q.value)) return;
  open[key(d)] = d.open; put('ifaOpen', open); }, true);
 if (q) q.addEventListener('input', function(){ var a = get('ifaQ', {}); a[path] = q.value; put('ifaQ', a); });
 var sk = 'ifaY:' + location.pathname + location.search, y = get(sk, null);
 if (y != null) window.scrollTo(0, y);
 window.addEventListener('pagehide', function(){ put(sk, window.scrollY); });
})();
</script>"""

def page(title, body, user=None, active="", counts=None):
    return clean(_page(title, body, user, active, counts))

def _page(title, body, user=None, active="", counts=None):
    """Sidebar shell like the old dashboard. Health of each source sits at the bottom of the sidebar."""
    if user is None:
        return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
                f'<meta name="robots" content="noindex"><title>{E(title)} · IFA Monitoring</title>'
                f'<link rel="preconnect" href="https://fonts.googleapis.com"><link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap" rel="stylesheet">'
                f'<link rel="icon" href="/favicon.svg" type="image/svg+xml"><link rel="stylesheet" href="/static/style.css?v={CSS_VER}"></head><body>{body}</body></html>')
    counts = counts or {}
    if "to_sort" not in counts:
        try:
            _c = db(); counts["to_sort"] = _c.execute("SELECT count(*) FROM places WHERE platform IN ('whatsapp','telegram') AND "
                                                      "COALESCE(category,'Unsorted')='Unsorted' AND COALESCE(cat_by,'auto')!='admin'").fetchone()[0]; _c.close()
        except Exception:
            pass
    try:
        h = coverage.health(db(), datetime.now(timezone.utc))
    except Exception:
        h = []
    nav = lambda href, key, icon, label, extra="": (f'<a href="{href}" class="{"on" if active == key else ""}">{ICON[icon]}{E(label)}{extra}</a>')
    nd = counts.get("not_done") if "not_done" in counts else not_done_count()
    side = (
        '<aside class="side" id="side"><div class="topbar"><div class="brand"><span class="wordmark">IFA</span><span class="app">Monitoring</span></div>'
        f'<button class="menu-btn" type="button" aria-label="Menu" onclick="document.getElementById(\'side\').classList.toggle(\'open\')">{ICON["menu"]}</button></div>'
        '<div class="brand"><span class="wordmark">IFA</span><span class="app">Monitoring</span></div><nav class="nav">'
        + nav("/", "notdone", "alert", "Not done", f'<span class="count">{nd}</span>' if nd else "")
        + nav("/v1", "v1", "card", "V1 checks")
        + nav("/sort", "sort", "tag", "Categories", f'<span class="count">{counts.get("to_sort")}</span>' if counts.get("to_sort") else "")
        + nav("/team", "team", "list", "Team today")
        + nav("/coverage", "coverage", "eye", "What we read")
        + nav("/wrong", "wrong", "alert", "Wrong flags")
        + '<div class="nav-label">Development</div>'
        + nav("/checks", "checks", "list", "Checks", '<span class="devtag">DEV</span>')
        + '</nav><div class="side-foot"><div class="health">'
        + "".join(f'<span title="{E(x["why"] or x["detail"] or "")}"><i class="{"" if x["ok"] else "bad"}"></i>{E(x["label"])} · {E(x["ago"])}</span>' for x in h)
        + '</div>' + (f'<div style="margin-top:8px">Signed in as <b style="color:var(--ink)">{E(user)}</b> · <a href="/logout">Log out</a></div>' if user != "open access" else "")
        + '</div></aside>')
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<meta name="robots" content="noindex"><meta name="theme-color" content="#ffffff"><title>{E(title)} · IFA Monitoring</title>'
            f'<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>'
            f'<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap" rel="stylesheet">'
            f'<link rel="icon" href="/favicon.svg" type="image/svg+xml"><link rel="stylesheet" href="/static/style.css?v={CSS_VER}">{SIDE_HEAD}</head><body><div class="shell">{side}{SIDE_BTN}<main class="main{" big" if len(body) > 400_000 and active != "notdone" else ""}">{body}</main></div>' + KEEP_JS + '</body></html>')

def login_page(err=""):
    e = f'<div class="alert">{E(err)}</div>' if err else ""
    return page("Sign in", f'<div class="login-wrap"><div class="card login"><span class="wordmark">IFA</span><h1>Sign in</h1>'
                f'<p class="mut">Monitoring</p>{e}<form method="post" action="/login"><div class="field"><label>User name</label>'
                '<input type="text" name="u" autocomplete="username" required></div><div class="field"><label>Password</label>'
                '<input type="password" name="p" autocomplete="current-password" required></div><button class="btn" style="width:100%">Sign in</button></form></div></div>')

def setup_page(tok, user, err=""):
    e = f'<div class="alert">{E(err)}</div>' if err else ""
    return page("Set password", f'<div class="login-wrap"><div class="card login"><span class="wordmark">IFA</span><h1>Set your password</h1>'
                f'<p class="mut">User name: <b>{E(user)}</b></p>{e}<form method="post" action="/setup"><input type="hidden" name="t" value="{E(tok)}">'
                '<div class="field"><label>New password (10 or more characters)</label><input type="password" name="p" minlength="10" autocomplete="new-password" required></div>'
                '<div class="field"><label>Same again</label><input type="password" name="p2" minlength="10" autocomplete="new-password" required></div>'
                '<button class="btn" style="width:100%">Save and sign in</button></form></div></div>')

def cat_lookup(con):
    """(platform, key) -> (category, project). Todoist tasks map to their project."""
    places = {(r[0], r[1]): (r[2] or "Unsorted", r[3] or r[4] or "") for r in
              con.execute("SELECT platform, key, category, project, name FROM places")}
    task_proj = dict(con.execute("SELECT id, project_id FROM td_items").fetchall())
    def get(platform, key):
        if (platform, key) in places: return places[(platform, key)]
        if platform == "todoist" and task_proj.get(key) and ("todoist", task_proj[key]) in places:
            return places[("todoist", task_proj[key])]
        return ("Unsorted", "")
    return get

def stat(big, label, sub="", cls="", href=None):
    inner = f'<div class="big {cls}">{big}</div><div class="lbl">{E(label)}</div>' + (f'<div class="sub">{E(sub)}</div>' if sub else "")
    return f'<a class="card stat" href="{href}" style="color:inherit;text-decoration:none">{inner}</a>' if href else f'<div class="card stat">{inner}</div>'

def age_text(since):
    if not since: return ""
    h = (datetime.now(timezone.utc) - since).total_seconds() / 3600
    return f"{int(h)} h" if h < 48 else f"{int(h // 24)} days"

def item_html(m):
    since = coverage._t(m["since"])
    when = since.astimezone(IST).strftime("%d %b, %H:%M") if since else ""
    ai = ' <span class="chip brand">AI</span>' if (m["rule"] or "").startswith("ai_") else ""
    who = (f'Assigned to <b>{E(m["assignee"])}</b>' if m["assignee"] else ("<b>Unassigned</b>" if m["platform"] == "todoist" else ""))
    ev = f'<div class="quote">“{E(m["evidence"])}”</div>' if m["evidence"] else ""
    link = f'<a class="btn sm ghost" href="{E(m["link"])}" target="_blank" rel="noopener">Open</a>' if m["link"] else ""
    where = E(m["place_name"] or "")
    return (f'<div class="row"><div class="av {PLAT_TONE.get(m["platform"], "t0")}">{E(PLAT.get(m["platform"], "?")[0])}</div>'
            f'<div><div class="who"><span>{E(m["title"])}</span>{ai}</div>'
            f'<div class="line2">{where} · since {E(when)} IST{(" · " + who) if who else ""}</div>'
            f'<div class="line2 small">{E(m["detail"] or "")}</div>{ev}</div>'
            f'<div class="side-r"><span class="chip {E(m["severity"])}">{E(m["severity"])}</span>'
            f'<span class="chip grey">{E(age_text(since))}</span>{link}</div></div>')

def v1_category(con):
    """(platform, name) -> category, for the home page category tabs."""
    cat = {}; rooms = {}
    for p, n, c, k in con.execute("SELECT platform, name, category, key FROM places"):
        cat[(p, (n or "").strip())] = c or "Unsorted"
        if p == "upwork": rooms[k] = c or "Unsorted"
    def get(m):
        if m["platform"] == "crm": return "Sales"
        if m["platform"] == "upwork":            # 28 Dec: the room itself, not its name (one room can be written in two ways)
            r = re.search(r"/rooms/(room_\w+)", (m["link"] if "link" in m.keys() else "") or "")
            if r and r.group(1) in rooms: return rooms[r.group(1)]
        return cat.get((m["platform"], (m["place"] or "").strip()), "Unsorted")
    return get

import threading
REQ = threading.local()

def why_btn(m):
    if getattr(REQ, "role", None) != "admin" or not m.get("id"): return ""
    return f'<a class="btn sm ghost why" href="/why?id={urllib.parse.quote(m["id"])}" title="Which check, what it read, how it decided, why this owner">Why?</a>'

def v1_item(m, show_open=True, cls="row"):
    since = coverage._t(m["since"])
    when = since.astimezone(IST).strftime("%d %b, %H:%M") if since else ""
    ev = f'<div class="quote">{E(m["evidence"])}</div>' if m["evidence"] else ""
    lnk = (f'<a class="btn sm ghost" href="{E(m["link"])}" target="_blank" rel="noopener">{ICON["ext"]}Open</a>' if m["link"] and show_open else "")
    dup = ' <span class="chip grey">counted once with the same client</span>' if m.get("dup_of") else ""
    import v1
    return (f'<div class="{cls}"><div class="av pl">{ICON[PICON.get(m["platform"], "file")]}</div>'
            f'<div><div class="who"><span>{E(m["title"])}</span>{dup}</div>'
            f'<div class="line2"><a class="plink" href="/group?name={urllib.parse.quote(m["place"] or "")}">{E(m["place"])}</a> · whose miss: <b>{E(m["owner"] or "")}</b></div>'
            f'<div class="line2 small">{E(m["detail"] or "")}</div>{ev}</div>'
            f'<div class="side-r">{rid_chip(m, full=True)}'
            f'<span class="chip grey">{E(age_text(since))}</span>{lnk}{why_btn(m)}</div></div>')

FLAG = {24: "f-red", 31: "f-orange", 26: "f-blue", 32: "f-purple", 25: "f-pink", 901: "f-teal", 1400: "f-amber", 1395: "f-red", 1402: "f-blue"}
CARD_TITLE = re.compile(r"^.*?:\s+(?=\S)")

def card_key(m):
    mm = re.search(r"/task/([A-Za-z0-9]+)", m.get("link") or "")
    return ("todoist", mm.group(1)) if mm else None

def items_html(ms, dupcards=None, by_task=False):
    """Rule from 22 Dec: one task caught by several checks is shown once, with every check as a coloured flag. Counts stay per check.
    by_task (27 Dec, Not done page): one row per task, exactly the cards of the board and of Todoist; its misses open inside."""
    import v1
    groups, order = {}, []
    for m in ms:
        k = ("task", board_key(m)) if by_task else card_key(m) or ("one", m["id"])
        if k not in groups: order.append(k)
        groups.setdefault(k, []).append(m)
    html = []
    for k in order:
        g = groups[k]
        tid = (card_key(g[0]) or (0, 0))[1] if g[0]["platform"] == "todoist" or not by_task else None
        dup_card = dupcards and tid in dupcards
        if len(g) == 1 and not dup_card:
            html.append(v1_item(g[0])); continue
        g.sort(key=lambda m: (m["check_no"] != 24, m["check_no"], m["since"] or ""))
        title = (g[0]["place"] if by_task and g[0]["platform"] != "todoist" else CARD_TITLE.sub("", g[0]["title"], count=1)) or g[0]["title"]
        same = {"todoist": "task", "crm": "client", "upwork": "room"}.get(g[0]["platform"], "chat") if by_task else "task"
        nos = [m["check_no"] for m in g]; first_ = {m["check_no"]: m for m in reversed(g)}
        flags = (f'<span class="flag f-ink">Same {same} · {len(g)} misses</span>' if len(g) > 1 else "")
        flags += (f'<span class="flag f-red">Date moved ×{nos.count(24)}</span>' if nos.count(24) > 1 else "")
        flags += (f'<span class="flag f-pink" title="{E(dupcards[tid])}">Duplicate card on this board</span>' if dup_card else "")
        flags += "".join(rid_chip(first_[n], f'flag {FLAG.get(n, "f-grey")}')
                         for n in sorted(set(nos)))
        owners = sorted({m["owner"] or "" for m in g} - {""})
        first = min((coverage._t(m["since"]) for m in g if m["since"]), default=None)
        lnk = next((m["link"] for m in g if m.get("link")), "")
        sub = "".join(v1_item(m, show_open=False, cls="row sub" if by_task else "row") for m in g)        # each miss stays its own row: counts stay per check
        html.append(f'<div class="grpbox"><div class="{"row" if by_task else "grp-head"}"><div class="av pl">{ICON[PICON.get(g[0]["platform"], "file")]}</div>'
                    f'<div><div class="grp-title">{E(title)}</div><div class="flags">{flags}</div>'
                    f'<div class="grp-line"><a class="plink" href="/group?name={urllib.parse.quote(g[0]["place"] or "")}">{E(g[0]["place"])}</a>'
                    f' · whose miss: <b>{E(", ".join(owners))}</b></div></div>'
                    f'<div class="side-r"><span class="chip grey">{E(age_text(first))}</span>'
                    + (f'<a class="btn sm ghost" href="{E(lnk)}" target="_blank" rel="noopener">{ICON["ext"]}Open</a>' if lnk else "")
                    + f'</div></div><details class="subs"><summary>Show all {len(g)}</summary><div class="subrows">{sub}</div></details></div>')
    return "".join(html)

def duplicate_cards(con):
    """Open Todoist cards with the same title on the same board: flagged so an admin can merge or close one."""
    out = {}
    for pid, title, ids in con.execute("SELECT project_id, lower(trim(content)), group_concat(id) FROM td_items WHERE checked=0 AND is_deleted=0 "
                                       "AND COALESCE(is_recurring,0)=0 AND trim(content)!='' GROUP BY project_id, lower(trim(content)) HAVING count(*)>1"):
        for i in (ids or "").split(","):
            out[i] = f"{len(ids.split(','))} open cards on this board have this same title"
    return out

def nd_tasks(ms):
    """27 Dec: THE number, everywhere. One task = one card: a Todoist task, or a chat, room or client. The same cards are on Todoist."""
    return len({board_key(m) for m in ms})

def nmiss(n): return f"{n:,} miss" + ("" if n == 1 else "es")

def nd_numbers(d):
    """The numbers on top of the Not done page. One place, so the list and the board can never disagree."""
    con = db(); getcat = v1_category(con)
    closed = con.execute("SELECT count(*) FROM v1_misses WHERE closed_at >= ? AND COALESCE(kind,'miss')='miss' AND check_no!=23",
                         ((datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),)).fetchone()[0]
    con.close()
    allmain = not_done_rows(d); back = [m for m in d.rows if m.get("kind") == "cleanup"]
    for m in allmain + back: m["category"] = getcat(m)
    one = {}                                              # 28 Dec: one card has one category, so the list, the board and Todoist count it once
    for m in allmain + back:
        if m["category"] != "Unsorted": one.setdefault(board_key(m), m["category"])
    for m in allmain + back: m["category"] = one.get(board_key(m), "Unsorted")
    waiting = len({m["place"] for m in allmain if m["check_no"] in (5, 10, 13, 19)})
    mins = int((datetime.now(timezone.utc) - coverage._t(d.rr["at"])).total_seconds() // 60) if d.rr else None
    return allmain, back, waiting, closed, "never" if mins is None else f"{mins} min ago" if mins < 120 else f"{mins // 60} h ago"

def nd_alerts(d):
    out = []
    if d.health:
        out.append(f'<div class="alert">{ICON["alert"]}<div><b>System fault, not a person\'s miss.</b> Silent feeds: '
                   + ", ".join(f'{E(h["label"])} ({E(h["ago"])})' for h in d.health) + '. The list may be incomplete. <a href="/coverage">What we read</a></div></div>')
    if d.rr and not d.rr["ok"]:
        out.append(f'<div class="alert">{ICON["alert"]}<div><b>System fault in the last check run.</b> {E(d.rr["detail"][:300])}. '
                   'Misses from a faulty source are kept open, not closed.</div></div>')
    return out

def view_switch(on):
    """List or board. The choice is remembered in this browser only."""
    ic = {"list": '<svg viewBox="0 0 24 24"><path d="M5 7h14M5 12h14M5 17h14"/></svg>',
          "board": '<svg viewBox="0 0 24 24"><rect x="4" y="5" width="4.5" height="14" rx="1.2"/><rect x="10" y="5" width="4.5" height="9" rx="1.2"/><rect x="16" y="5" width="4.5" height="11.5" rx="1.2"/></svg>'}
    return ('<div class="cv-seg vw" role="group" aria-label="View">' + "".join(
        f'<a class="{"on" if k == on else ""}"{" aria-current=page" if k == on else ""} href="/?view={k}" '
        f'onclick="document.cookie=\'nd_view={k};path=/;max-age=31536000;SameSite=Lax\'">{ic[k]}{t}</a>' for k, t in (("list", "List"), ("board", "Board"))) + '</div>')

def board_key(m):
    """One card per Todoist task, and one per chat, room or client on the other platforms."""
    k = card_key(m)
    return ("t" + k[1]) if k and m["platform"] == "todoist" else m["platform"] + "|" + (m["place"] or "Other")

def tidy(x):
    """Plain quotes and dashes, and no Todoist mention codes: the same clean-up page() does for HTML, for text sent as data."""
    x = MENTION.sub("", str(x or ""))
    for a, b in ((" \u2014 ", " - "), ("\u2014", "-"), ("\u2013", "-"), ("\u201c", '"'), ("\u201d", '"'), ("\u2019", "'")): x = x.replace(a, b)
    return x

def set_persons(rows):
    """m["person"] = one name per person: a short name ("Rhea") joins the one full Todoist name it starts ("Rhea Doer"), and the shared login has one name.
    Used by the board and by the Todoist by-person boards, so both always show the same people."""
    import v1
    short_ = lambda o: "Shared login" if "shared login" in (o or "").lower() else (o or "").strip()
    fulls = {short_(m["owner"]) for m in rows if m.get("kind") != "cleanup" and " " in short_(m["owner"])}
    for m in rows:
        o = short_(m["owner"]) or v1.NO_OWNER
        if o == "Insight Fusion Analytics": o = "Shared login"       # the shared login's own name, without the "(shared login)" tag
        elif o != v1.NO_OWNER and " " not in o:
            hit = [f for f in fulls if f.lower().startswith(o.lower() + " ")]
            o = hit[0] if len(hit) == 1 else o
        m["person"] = o
    return rows

_catof = [0, None]
def rid(m):
    """The rule ID of a miss, the same as in the Todoist blueprint (blueprint.py)."""
    import blueprint
    cat = m.get("category")
    if not cat:
        if time.time() - _catof[0] > 30: con = db(); _catof[:] = [time.time(), v1_category(con)]; con.close()
        cat = _catof[1](m)
    return blueprint.rule(m["check_no"], cat)

def cid(m):
    """The unique ID of this one check: the number of the group, client or task, then the rule (numbering.py)."""
    import numbering
    return numbering.check_id(m.get("num"), rid(m)["id"], m.get("nth") or 1)

def rid_chip(m, cls="chip cno", full=False):
    r = rid(m); tip = " · ".join(x for x in (r["text"], r["check"], r["note"]) if x)
    if full: r = {**r, "id": cid(m)}
    return (f'<a class="{cls} rl" href="{E(r["url"])}" target="_blank" rel="noopener" title="{E(tip)}. Open the rule in Todoist">{E(r["id"])}</a>' if r["url"] else f'<span class="{cls}" title="{E(tip)}">{E(r["id"])}</span>')

def rule_line(m):
    r = rid(m)
    return (f'<b>{E(r["id"])}</b> · {E(r["text"])}<br><span class="mut">{E(r["where"])}{" · time limit: " + E(r["limit"]) if r["limit"] else ""}{" · " + E(r["check"]) + " in the V1 sheet" if r["check"] else ""}</span> '
            f'<a href="{E(r["url"])}" target="_blank" rel="noopener">Open the rule in Todoist</a>' + (f'<br><span class="mut">{E(r["note"])}</span>' if r["note"] else "")) if r["url"] else E(r["id"])

def todoist_match(cards):
    """Is Todoist the same as this page right now? todoist_push.py compares every card after each update and leaves the result here."""
    import todoist_push
    con = db(); row = con.execute("SELECT v FROM state WHERE k='td_match'").fetchone(); con.close()
    if not row: return ""
    x = json.loads(row[0]); mins = int((datetime.now(timezone.utc) - datetime.fromisoformat(x["at"])).total_seconds() // 60)
    if x["ok"] and x["sig"] == todoist_push.signature(cards): return f'<i>·</i><span class="td-same" title="Every card was compared with Todoist {mins} min ago: same cards, columns, order, people and text">same on Todoist</span>'
    return f'<i>·</i><span class="td-wait" title="The dashboard changed a moment ago. Todoist follows within 5 minutes. Last compared {mins} min ago">{"Todoist is updating" if mins < 20 else "Todoist is behind"}</span>'

def board_cards(ms, dupcards, old=False):
    """Everything the list view shows for these misses, grouped into cards."""
    import v1
    ALL = {**v1.CHECKS, **v1.BP_CHECKS}
    con = db()
    td = {r["id"]: dict(r) for r in con.execute("SELECT i.id, i.content, i.due_date, i.is_recurring, p.name AS board, s.name AS section, u.name AS assignee FROM td_items i "
          "LEFT JOIN td_projects p ON p.id=i.project_id LEFT JOIN td_sections s ON s.id=i.section_id LEFT JOIN td_users u ON u.id=i.responsible_uid")}
    lab = {(r[0], r[1]): r[2] for r in con.execute("SELECT platform, name, label FROM places WHERE COALESCE(label,'')!=''")}
    con.close()
    groups = {}
    for m in ms: groups.setdefault(board_key(m), []).append(m)
    now, out = datetime.now(timezone.utc), []
    for k, g in groups.items():
        g.sort(key=lambda m: (m["check_no"] != 24, m["check_no"], m["since"] or ""))
        a = g[0]; tids = {ck[1] for ck in map(card_key, g) if ck}
        tid = next(iter(tids)) if len(tids) == 1 else None
        card = td.get(tid) or {}
        name = (card.get("content") or CARD_TITLE.sub("", a["title"], count=1)) if a["platform"] == "todoist" else a["place"] or "Other"
        rows = []
        for m in g:
            s_ = coverage._t(m["since"]); n = m["check_no"]; title = tidy(m["title"])
            if tidy(name): title = title.replace(": " + tidy(name), "", 1)
            rows.append({"id": m["id"], "c": (R := rid(m))["id"], "id2": cid(m), "n": R["check"], "ru": R["url"], "rw": R["where"], "rn": R["note"], "rl": R["limit"],
                         "rule": R["text"] or tidy((ALL.get(n) or ("", ""))[1]), "t": title, "num": m.get("num") or "", "s": int(s_.timestamp()) if s_ else 0,
                         "d": tidy(m["detail"]), "e": tidy(m["evidence"]), "o": m["owner"] or "", "p": m["person"], "w": tidy(m.get("owner_why")),
                         "at": s_.astimezone(IST).strftime("%d %b, %H:%M IST").lstrip("0") if s_ else "", "age": age_text(s_), "h": int((now - s_).total_seconds() // 3600) if s_ else 0,
                         "l": m.get("link") or "", "mv": n == 24})
        out.append({"k": ("old|" if old else "") + k, "name": tidy(name), "p": a["platform"], "place": a["place"] or "", "pn": tidy(a["place"]), "cat": a["category"], "lab": lab.get((a["platform"], a["place"])) or "",
                    "due": (card.get("due_date") or "")[:10], "rec": bool(card.get("is_recurring")), "col": card.get("section") or "", "asg": v1.TIDY.get((card.get("assignee") or "").strip().lower(), card.get("assignee") or ""), "tid": bool(tid),
                    "dup": tidy(dupcards.get(tid)) if tid and a["platform"] == "todoist" else "", "link": next((m["link"] for m in g if m.get("link")), "") or "", "old": old, "m": rows})
    return out

def not_done_board(user, role):
    d = v1_data(); con = db(); dupcards = duplicate_cards(con)
    checked = [r[0] for r in con.execute("SELECT DISTINCT p.category FROM v1_place_log l JOIN places p ON p.platform=l.platform AND p.key=l.key")]; con.close()
    allmain, back, waiting, closed, when = nd_numbers(d)
    set_persons(allmain + back)
    cards = board_cards(allmain, dupcards) + board_cards(back, dupcards, old=True)
    data = {"cards": cards, "cats": list(categorize.CATEGORIES), "checked": checked, "plat": PLAT, "admin": role == "admin", "team": TEAM_NAMES, "none": __import__("v1").NO_OWNER}
    js = json.dumps(data, separators=(",", ":")).replace("<", "\\u003c").replace("&", "\\u0026")
    opt = lambda vs: "".join(f'<option value="{E(v)}">{E(t)}</option>' for v, t in vs)
    cats = [c for c in dict.fromkeys(data["cats"] + sorted({m["category"] for m in allmain})) if any(m["category"] == c for m in allmain + back)]
    svg = lambda d_: f'<svg viewBox="0 0 24 24" aria-hidden="true">{d_}</svg>'
    out = [f'<div class="head bd-head"><div><h1>Not done</h1><p title="Rules checked {E(when)}, refreshed every 30 min"><b>{nd_tasks(allmain)}</b> not done<i>·</i>{nmiss(len(allmain))} in them<i>·</i>{waiting} {"client" if waiting == 1 else "clients"} waiting<i>·</i>{closed}\u00a0closed\u00a0in\u00a024\u00a0h<i>·</i>checked\u00a0{E(when).replace(" ", "\u00a0")}{todoist_match(cards)}</p></div>'
           f'<div class="bd-tools"><label class="bd-find">{svg('<circle cx="11" cy="11" r="6.5"/><path d="M16 16l4 4"/>')}<input id="bq" type="search" placeholder="Search" aria-label="Search client, card, person or check"></label>'
           f'<details class="bd-disp" id="bdisp"><summary>{svg('<path d="M4 7h9M17 7h3M4 17h3M11 17h9"/><circle cx="15" cy="7" r="2"/><circle cx="9" cy="17" r="2"/>')}<span id="bdlab">Group: Category</span></summary><div class="bd-pop">'
           '<h3>Group by</h3><div class="bd-opts" role="group" aria-label="Group by">'
           + "".join(f'<button type="button" data-by="{k}">{t}</button>' for k, t in (("cat", "Category (as in Todoist)"), ("cp", "Category and platform"), ("who", "Person"), ("plat", "Platform"), ("age", "Age")))
           + f'</div><h3>Show only</h3><select id="bcat" aria-label="Category">{opt([("", "All categories")] + [(c, c) for c in cats])}</select>'
           f'<select id="bplat" aria-label="Platform">{opt([("", "All platforms")] + list(PLAT.items()))}</select></div></details>'
           f'{view_switch("board")}<a class="bd-ic" href="/v1/report.pdf" title="Daily report (PDF)" aria-label="Daily report (PDF)">{ICON["file"]}</a></div></div>'] + nd_alerts(d)
    out.append('<div class="bd-wrap" id="bwrap"><div class="board" id="board"></div>'
               '<button type="button" class="bd-go l" aria-label="Move the board left" title="Left"><svg viewBox="0 0 24 24"><path d="M14.5 6l-6 6 6 6"/></svg></button>'
               '<button type="button" class="bd-go r" aria-label="Move the board right" title="Right"><svg viewBox="0 0 24 24"><path d="M9.5 6l6 6-6 6"/></svg></button></div>')
    out.append('<div class="bd-toast" id="btoast" role="status"></div>')
    out.append('<dialog class="cd" id="cd" aria-labelledby="cd-t"><div class="cd-scrim" data-x="close"></div><div class="cd-box"><div class="cd-top"><span id="cd-where"></span><span class="cd-nav">'
               '<span class="mut small" id="cd-pos"></span>'
               '<button type="button" data-x="prev" aria-label="Previous card" title="Previous card (left arrow)"><svg viewBox="0 0 24 24"><path d="M6 15l6-6 6 6"/></svg></button>'
               '<button type="button" data-x="next" aria-label="Next card" title="Next card (right arrow)"><svg viewBox="0 0 24 24"><path d="M6 9l6 6 6-6"/></svg></button>'
               '<button type="button" data-x="close" aria-label="Close" title="Close (Esc)"><svg viewBox="0 0 24 24"><path d="M6 6l12 12M18 6L6 18"/></svg></button></span></div>'
               '<div class="cd-body" id="cd-body" tabindex="-1"></div></div></dialog>'
               '<noscript>The board needs JavaScript. <a href="/?view=list">Open the list view</a>.</noscript>')
    out.append(f'<script type="application/json" id="bdata">{js}</script><script src="/static/board.js?v={JS_VER}"></script>')
    return page("Not done", "".join(out), user, "notdone", {"not_done": nd_tasks(allmain)}).replace('<main class="main">', '<main class="main bd-main">', 1)

def card_trail(mid):
    """The rest of a board popup: messages the checks read, card activity, and every check run. Admins only, like the Why page."""
    con = db()
    m = con.execute("SELECT * FROM v1_misses WHERE id=?", (mid,)).fetchone()
    if not m: con.close(); return '<p class="mut">This item was closed since the page was opened. Refresh to update the board.</p>'
    m = dict(m); key = board_key(m)
    sib = [r for r in map(dict, con.execute("SELECT * FROM v1_misses WHERE closed_at IS NULL AND platform=? AND COALESCE(kind,'miss')=?",
                                            (m["platform"], m.get("kind") or "miss"))) if board_key(r) == key] or [m]
    seen, logs, acts, notes, src, title, users = set(), [], [], [], [], "", {}
    for r in sib:
        t = (card_key(r) or (0, r["place"]))[1]
        if t in seen: continue
        seen.add(t); w = why_parts(con, r); users = w["users"]
        logs += [x for x in w["logs"] if x not in logs]; acts += w["acts"]; notes += w["notes"]
        if w["src_rows"] and not src: src, title = w["src_rows"], w["src_title"]
    con.close()
    acts = sorted(set(acts), key=lambda a: a[0] or "", reverse=True)[:12]; notes = sorted(set(notes), key=lambda n: n[0] or "", reverse=True)[:8]
    logs.sort(key=lambda x: (x[1] != "not done", x[0]))
    sec = lambda h, hint, body: f'<section><h3>{E(h)} <span class="mut small">{E(hint)}</span></h3>{body}</section>' if body else ""
    return clean(sec(title, "newest first, since 1 Dec", src_table(src)) + sec("What happened on the Todoist card", "activity and comments, newest first", act_table(acts, notes, users))
                 + sec("Every check run on this", "last run, done and not done", log_table(logs)))

def misses_page(user, role, tab, catf="all"):
    d = v1_data(); v1 = d.v1
    con = db(); dupcards = duplicate_cards(con); labels = get_labels(con)
    pname_rows = {}
    for r in con.execute("SELECT platform, key, name, category, label FROM places"): pname_rows.setdefault((r[0], r[2]), dict(r))
    con.close()
    allmain, back, waiting, closed, when = nd_numbers(d)
    main = allmain if catf == "all" else [m for m in allmain if m["category"] == catf]
    out = [f'<div class="head"><div><h1>Not done</h1><p>Every task that is not done, on every platform. One task can have several misses. Rules checked {E(when)}. '
           f'Data from 1 Dec 2026. Refreshes every 30 min.</p></div><div class="tools"><a class="btn ghost" href="/v1/report.pdf">{ICON["file"]}Daily report (PDF)</a>{view_switch("list")}</div></div>'] + nd_alerts(d)
    out.append('<div class="grid g4">')
    out.append(stat(nd_tasks(allmain), "Not done", f"tasks, with {nmiss(len(allmain))} in them", "late" if allmain else "ok"))
    out.append(stat(waiting, "Clients waiting", "chats and rooms with no real reply"))
    out.append(stat(nd_tasks(back), "Old backlog", "tasks late before 1 Dec or before switch-on, not counted", href="/v1?c=cleanup"))
    out.append(stat(closed, "Closed in 24 h", "replied, done or moved", "ok" if closed else ""))
    out.append('</div>')
    qc = "&cat=" + urllib.parse.quote(catf)
    ptabs = [("all", f"All ({nd_tasks(main)})")] + [(p, f"{n} ({nd_tasks([m for m in main if m['platform'] == p])})") for p, n in PLAT.items()]
    order = list(categorize.CATEGORIES) + [c for c in sorted({m["category"] for m in allmain}) if c not in categorize.CATEGORIES]
    cats = [("all", f"All categories ({nd_tasks(allmain)})")] + [(c, f"{c} ({nd_tasks([m for m in allmain if m['category'] == c])})") for c in order
                                                            if any(m["category"] == c for m in allmain)]
    sp = lambda v: E(v)              # the count stays in brackets in the link text: Anmol's test pack reads "WhatsApp (8)"
    out.append('<div class="card nd-filters"><div class="nd-frow"><span class="nd-flab">Platform</span><div class="cv-seg">' +
               "".join(f'<a class="{"on" if k == tab else ""}" href="/?tab={k}{qc}">{sp(v)}</a>' for k, v in ptabs) + '</div></div>'
               '<div class="nd-frow"><span class="nd-flab">Category</span><div class="cv-seg">' +
               "".join(f'<a class="{"on" if k == catf else ""}" href="/?tab={tab}&cat={urllib.parse.quote(k)}">{sp(v)}</a>' for k, v in cats) + '</div></div>'
               '<div class="nd-frow"><input id="q" type="search" placeholder="Search: client, card, person or check" oninput="flt(this.value)">'
               '<button class="btn sm ghost" type="button" onclick="tog(true)">Expand all</button>'
               '<button class="btn sm ghost" type="button" onclick="tog(false)">Collapse all</button></div></div>')
    import v1 as _v1
    if tab == "all":
        nb = nd_tasks(back if catf == "all" else [m for m in back if m["category"] == catf])
        tl = [(p, n_, nd_tasks([m for m in main if m["platform"] == p])) for p, n_ in PLAT.items()]
        out.append('<div class="ck-tiles nd-tiles">' + "".join(
            f'<a class="ck-tile" href="#pl-{p}" onclick="ndo(\'pl-{p}\')"><span class="ck-tile-t">{E(n_)}</span><b class="{"tm-red" if c_ else "mut"}">{c_}</b>'
            f'<span class="mut small">not done</span></a>' for p, n_, c_ in tl)
            + f'<a class="ck-tile" href="#pl-backlog" onclick="ndo(\'pl-backlog\')"><span class="ck-tile-t">Old backlog</span><b class="mut">{nb}</b>'
              f'<span class="mut small">not counted</span></a></div>')
    single = tab != "all"
    for p, pname in PLAT.items():
        if tab not in ("all", p): continue
        mine = sorted([m for m in main if m["platform"] == p], key=lambda m: (m["category"], m["place"] or "", m["check_no"], m["since"] or ""))
        cats = [(c, [m for m in mine if m["category"] == c]) for c in order]
        cats = [(c, inc) for c, inc in cats if inc]
        chips = "".join(f'<span class="cv-cat {CAT_CLS.get(c, "c8")}">{E(c)} <b>{nd_tasks(inc)}</b></span>' for c, inc in cats)
        out.append(f'<details class="card plat nd-plat" id="pl-{p}"{" open" if single and mine else ""}><summary class="sec-head"><span class="ck-caret"></span><span class="cv-ico">{ICON[PICON.get(p, "file")]}</span><h2>{E(pname)}</h2>'
                   f'<span class="pill">{nd_tasks(mine)}</span><span class="hint">not done · {nmiss(len(mine))}</span><span class="chips-r">{chips}</span>'
                   f'<span class="caret"></span></summary>')
        if not mine:
            out.append('<div class="empty">Nothing missed here.</div></details>'); continue
        def place_block(place, ms, cat=None):
            checks = sorted({_v1.LABEL(m["check_no"]) for m in ms}, key=str)
            pr = pname_rows.get((p, place))
            lab = label_chip(pr.get("label"), labels) if pr and pr.get("label") else ""
            tasks = nd_tasks(ms)
            frm = (f'<div class="lblbar">{label_form(pr, labels, "/?tab=" + tab + "&cat=" + urllib.parse.quote(catf))}</div>'
                   if pr and role == "admin" and (cat is None) else "")
            return (f'<details class="plc"><summary class="plc-head"><span class="plc-name">{E(place)}</span>{lab}'
                    f'<span class="mini" title="tasks not done">{tasks}</span>'
                    + (f'<span class="muted-r" style="margin-left:0">{nmiss(len(ms))}</span>' if tasks != len(ms) else "")
                    + (f'<span class="cv-cat {CAT_CLS.get(cat, "c8")}">{E(cat)}</span>' if cat else "")
                    + f'<span class="muted-r">checks {E(", ".join(checks[:6]))}</span><span class="caret"></span></summary>'
                    + frm + '<div class="rows">' + items_html(ms, dupcards, by_task=True) + '</div></details>')
        sorted_, unsorted_ = {}, {}
        for m in mine:
            (unsorted_ if m["category"] == "Unsorted" else sorted_).setdefault(m["place"] or "Other", []).append(m)
        unit = {"whatsapp": "groups and chats", "telegram": "groups", "todoist": "projects", "upwork": "rooms", "crm": "clients"}.get(p, "places")
        if sorted_:
            out.append(f'<div class="cat-head">{len(sorted_)} {unit} <span class="muted-r">open one to see its items</span></div>')
            for place, ms in sorted(sorted_.items(), key=lambda x: -len(x[1])):
                out.append(place_block(place, ms, ms[0]["category"]))
        if unsorted_:
            n_u = nd_tasks([m for v in unsorted_.values() for m in v])
            out.append(f'<details class="cat unsorted"><summary class="cat-head">Unsorted <span class="pill">{n_u}</span>'
                       f'<span class="muted-r">{len(unsorted_)} {unit} not sorted yet: <a href="/sort">sort them</a></span><span class="caret"></span></summary>'
                       + "".join(place_block(pl_, ms) for pl_, ms in sorted(unsorted_.items(), key=lambda x: -len(x[1]))) + '</details>')
        out.append('</details>')
    if tab == "all":
        lst = sorted(back if catf == "all" else [m for m in back if m["category"] == catf], key=lambda m: m["since"] or "")
        if lst:
            bp_ = {}
            for m in lst: bp_.setdefault(m["place"] or "Other", []).append(m)
            out.append(f'<details class="card plat nd-plat" id="pl-backlog"><summary class="sec-head"><span class="ck-caret"></span><span class="cv-ico">{ICON["broom"]}</span><h2>Old backlog</h2>'
                       f'<span class="pill">{nd_tasks(lst)}</span><span class="hint">listed once for cleanup, not counted</span><span class="caret"></span></summary>'
                       + "".join(f'<details class="plc"><summary class="plc-head"><span class="plc-name">{E(pl_)}</span><span class="mini">{nd_tasks(ms)}</span>'
                                 f'<span class="caret"></span></summary><div class="rows">' + items_html(ms, dupcards, by_task=True) + '</div></details>'
                                 for pl_, ms in sorted(bp_.items(), key=lambda x: -len(x[1])))
                       + '</details>')
    out.append('<p class="mut small" style="margin-top:18px">Items close by themselves when the reply is sent, the card is done or moved. '
               'Plain rules only: the AI checks are off until approved.</p>')
    out.append("<script>\nfunction tog(o){document.querySelectorAll('details.plat,details.cat,details.plc').forEach(d=>d.open=o)}\nfunction ndo(id){const d=document.getElementById(id);if(d)d.open=true}\nfunction flt(q){q=q.trim().toLowerCase();\n document.querySelectorAll('.rows > .row').forEach(r=>{r.style.display=(!q||r.textContent.toLowerCase().includes(q))?'':'none'});\n document.querySelectorAll('.grpbox').forEach(g=>{const hit=!q||g.textContent.toLowerCase().includes(q); g.style.display=hit?'':'none'; g.querySelectorAll('.row').forEach(r=>r.style.display='');});\n document.querySelectorAll('details.plc,details.cat,details.plat').forEach(d=>{\n  const vis=[...d.querySelectorAll('.rows > .row, .rows > .grpbox')].some(r=>r.style.display!=='none');\n  if(q){d.style.display=vis?'':'none'; if(vis) d.open=true}else{d.style.display=''}});}\n</script>")
    return page("Not done", "".join(out), user, "notdone", {"not_done": nd_tasks(allmain)})

RES = {"done": ("ok", "Done"), "ok": ("ok", "Fine"), "not_done": ("late", "Not done"), "review": ("warn", "Review"),
       "at_risk": ("warn", "At risk"), "skipped": ("grey", "Skipped")}

def not_done_rows(d=None):
    """THE Not done number (23 Dec audit APP-03): every counted miss of every live check (V1, 31 and 32, extras, blueprint),
    once per item (same client counted once), on the five platforms. Home, V1 page, daily report and the menu badge all use it."""
    d = d or v1_data(); v1 = d.v1
    nos = [no for no in list(v1.CHECKS) + list(v1.BP_CHECKS) if no != 23]
    return [m for no in nos for m in d.counted(no) if m["platform"] in PLAT]

def not_done_count():
    try: return nd_tasks(not_done_rows())
    except Exception: return None

def v1_data():
    import v1
    con = db()
    rows = [dict(r) for r in con.execute("SELECT * FROM v1_misses WHERE closed_at IS NULL ORDER BY since")]
    checked = {r[0]: (r[1], r[2]) for r in con.execute("SELECT check_no, checked, note FROM v1_checked")}
    rr = con.execute("SELECT at, ok, detail FROM runs WHERE source='v1'").fetchone()
    st = dict(con.execute("SELECT k, v FROM state WHERE k IN ('v1_missing_chats','v1_cost_test')").fetchall())
    cats = [dict(r) for r in con.execute("SELECT * FROM v1_categories ORDER BY platform, category, name")]
    sets = [dict(r) for r in con.execute("SELECT * FROM v1_settings")]
    try:
        health = [h for h in coverage.health(con, datetime.now(timezone.utc)) if not h["ok"]]
    except Exception:
        health = []
    con.close()
    day_ago = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    d = type("D", (), {})()
    d.v1, d.rows, d.checked, d.rr, d.cats, d.sets, d.health, d.day_ago = v1, rows, checked, rr, cats, sets, health, day_ago
    d.miss = json.loads(st.get("v1_missing_chats") or "[]"); d.cost = json.loads(st.get("v1_cost_test") or "null")
    d.counted = lambda no: [m for m in rows if m["check_no"] == no and not m.get("dup_of") and
                            ((m.get("kind") or "miss") == "miss" or (no == 23 and m["since"] >= day_ago))]
    return d

PICON = {"whatsapp": "chat", "telegram": "send", "todoist": "check", "upwork": "brief", "crm": "crm", "team": "list", "monitor": "eye"}
GROUPS = [("Client chats", (5, 10, 11, 13)), ("CRM", (4, 14, 15, 16, 17, 18)), ("Upwork", (19, 22)), ("Todoist", (23, 24, 25, 26, 31, 32))]
REFRESH = [("WhatsApp", "every 30 min, while the IFA WhatsApp Web tab is open in Chrome"), ("Telegram", "every 5 min"),
           ("Todoist", "every 10 min (full read every 6 h, completed tasks hourly)"), ("Upwork", "every 10 min"),
           ("V1 checks", "every 30 min"), ("AI checks", "off until approved")]

def clean(s):
    return (s or "").replace(" \u2014 ", " - ").replace("\u2014", "-").replace("\u2013", "-").replace("\u201c", "&quot;").replace("\u201d", "&quot;").replace("\u2019", "'")

ROLE_NAME = {"pm": "PM", "founder": "Founder", "hiring": "Hiring owner", "tech": "Tech owner", "owner": "Client's owner"}

def v1_page(user, c):
    d = v1_data(); v1 = d.v1
    tabs = [("all", "Checks", "card"), ("map", "By source", "list"), ("cleanup", "Cleanup list", "broom"), ("cats", "Categories", "tag"),
            ("cost", "AI cost test", "coin"), ("settings", "Settings", "gear")]
    c = {"107": "31", "119": "32"}.get(c, c)                                        # old rule 7 and 19 links
    cur = "all" if c.isdigit() else c
    nav = ('<div class="seg">' + "".join(f'<a class="{"on" if cur == k else ""}" href="/v1?c={k}">{ICON[i]}<span>{E(l)}</span></a>' for k, l, i in tabs) + '</div>')
    faults = "".join(f'<div class="alert">{ICON["alert"]}<b>System fault, not a person\'s miss.</b> {E(h["label"])} feed silent for {E(h["ago"])}.</div>'
                     for h in d.health)
    if d.rr and not d.rr["ok"]:
        faults += f'<div class="alert">{ICON["alert"]}<b>System fault in the last check run.</b> {E(d.rr["detail"][:300])}</div>'
    back = f'<a class="crumb" href="/v1">← All checks</a>'
    ALL = {**v1.CHECKS, **{k: (v[0], v[1], v[2]) for k, v in v1.BP_CHECKS.items()}}
    if c.isdigit() and int(c) in ALL:
        no = int(c)
        items = [m for m in d.rows if m["check_no"] == no and (m.get("kind") or "miss") != "cleanup"]
        items.sort(key=lambda m: (bool(m.get("dup_of")), m["since"] or ""))
        if no == 23: items.sort(key=lambda m: m["since"] or "", reverse=True)
        n = len(d.counted(no))
        whose = ROLE_NAME.get(ALL[no][2], ALL[no][2])
        body = (f'{back}<div class="card"><div class="sec-head"><h2>{E(v1.LABEL(no))}. {E(ALL[no][1])}</h2>'
                f'<span class="pill">{n}</span><span class="hint">{"changed in 24 h" if no == 23 else "counted"}</span></div>'
                f'<p class="mut small pad">{n} counted. Checked: {E(d.checked.get(no, (0, "not run yet"))[1])}. Whose miss: {E(whose)}. '
                f'Area: {E(ALL[no][0])}.' + (' From the Monitoring Blueprint in Todoist (checklist number ' + str(no - 1000) + ').' if no > 1000 else '')
                + '</p><div class="rows">'
                + ("".join(v1_item(m) for m in items) or '<div class="empty">Nothing open.</div>') + '</div></div>')
    elif c.isdigit() and int(c) in v1.NOT_LIVE:
        no = int(c)
        body = (f'{back}<div class="card"><div class="sec-head"><h2>{no}. Not live</h2><span class="pill">0</span></div>'
                f'<p class="pad">{E(v1.NOT_LIVE[no])}</p></div>')
    elif c == "cleanup":
        items = sorted([m for m in d.rows if m.get("kind") == "cleanup"], key=lambda m: m["since"] or "")
        body = (f'<div class="card"><div class="sec-head">{ICON["broom"]}<h2>Cleanup list</h2><span class="pill">{len(items)}</span>'
                f'<span class="hint">not counted</span></div><p class="mut small pad">Cards late before 1 Dec, and cards with no owner or date '
                f'added before switch-on (rule 55). Listed once for the team to tidy up. The home page calls this the old backlog: same list, same number.</p>'
                f'<div class="rows">' + ("".join(v1_item(m) for m in items) or '<div class="empty">Nothing to clean up.</div>') + '</div></div>')
    elif c == "cats":
        from collections import Counter
        cnt = Counter((x["platform"], x["category"]) for x in d.cats)
        summ = "".join(f'<span class="chip grey">{E(p.title())}: {E(k)} {n}</span>' for (p, k), n in sorted(cnt.items()))
        rows = "".join(f'<tr><td><span class="pcell">{ICON[PICON.get(x["platform"], "file")]}{E(x["platform"].title())}</span></td><td>{E(x["name"])}</td>'
                       f'<td><span class="chip {"ok" if x["category"] == "Active client" else "info" if x["category"] == "Lead" else "grey"}">{E(x["category"])}</span></td>'
                       f'<td class="mut small">{E(x["reason"])}</td></tr>' for x in d.cats)
        body = (f'<div class="card"><div class="sec-head">{ICON["tag"]}<h2>Categories</h2><span class="pill">{len(d.cats)}</span></div>'
                f'<p class="mut small pad">Telegram groups and Upwork rooms. Suggested from the CRM card, the group name and the Upwork stage; '
                f'unsorted rooms get the sales rules until confirmed.</p><div class="chips pad">{summ}</div>'
                f'<div class="tblwrap"><table class="dt"><thead><tr><th>Platform</th><th>Name</th><th>Category</th><th>Basis</th></tr></thead><tbody>{rows}</tbody></table></div></div>')
    elif c == "cost":
        con = db()
        ailog = con.execute("SELECT * FROM v1_ai_log ORDER BY at DESC LIMIT 7").fetchall()
        mode = (con.execute("SELECT v FROM v1_settings WHERE k='ai_mode'").fetchone() or ["off"])[0]
        con.close()
        prev = [m for m in d.rows if m.get("kind") == "ai_preview"]
        lr = "".join(f'<tr><td>{E(r["at"][:16].replace("T", " "))} UTC</td><td>{E(r["mode"])}</td><td class="r">{r["calls"]}</td>'
                     f'<td class="r">{(r["tokens_in"] or 0) + (r["tokens_out"] or 0):,}</td><td class="r">{r["chats"]}</td><td class="r">{r["items"]}</td>'
                     f'<td class="r">{r["dropped"]}</td></tr>' for r in ailog)
        ai_block = (f'<div class="card"><div class="sec-head">{ICON["alert"]}<h2>AI checks: {E(mode)}</h2><span class="pill">{len(prev)}</span>'
                    f'<span class="hint">{"found, not counted until switched on" if mode != "on" else "counted with the other checks"}</span></div>'
                    f'<p class="mut small pad">Checks 1, 2, 6, 7 and 8, plus blueprint 41, 365 and 369. Once a day, confirmed client chats only, new messages only, '
                    f'one call. Every item quotes a real message. Switch on in Settings (ai_mode = on) after Anmol approves.</p>'
                    + (f'<div class="tblwrap"><table class="dt"><thead><tr><th>Run</th><th>Mode</th><th class="r">Calls</th><th class="r">Tokens</th>'
                       f'<th class="r">Chats</th><th class="r">Items</th><th class="r">Dropped</th></tr></thead><tbody>{lr}</tbody></table></div>' if lr else
                       '<p class="pad mut small">No AI run yet: it runs once a day.</p>')
                    + '<div class="rows">' + "".join(v1_item(m) for m in prev) + '</div></div>')
        x = d.cost
        if not x:
            body = '<div class="card"><div class="empty">Not measured yet.</div></div>'
        else:
            rows = "".join(f'<tr><td>{E(y["day"])}</td><td class="r">{y["messages"]}</td><td class="r">{y["in"]:,}</td><td class="r">{y["out"]:,}</td></tr>' for y in x["days"])
            body = ('<div class="grid g3">' + stat(x["msgs_per_day"], "Client messages a day", "after removing emoji, ok, thanks, media")
                    + stat("{:,}".format(x["tokens_month"]), "AI tokens a month", "one call a day; estimate 150,000 to 300,000")
                    + stat("$" + str(x["usd_month"]), "Cost a month", "paid plan; $0 on the Groq free plan") + '</div>'
                    f'<div class="card"><div class="sec-head">{ICON["coin"]}<h2>AI cost test, last 14 days</h2></div>'
                    f'<p class="mut small pad">{E(x["note"])} Stage 2 stays off until Anmol approves it.</p>'
                    f'<div class="tblwrap"><table class="dt"><thead><tr><th>Day</th><th class="r">Messages kept</th><th class="r">Tokens in</th><th class="r">Tokens out</th></tr></thead><tbody>{rows}</tbody></table></div></div>')
        body = ai_block + body
    elif c == "map":
        ALL = {**v1.CHECKS, **v1.BP_CHECKS}
        def name(no):
            if no in ALL: return ALL[no][1]
            import ai_v1
            return next((w for n_, w, _ in ai_v1.TYPES.values() if n_ == no), "AI check")
        rows, tot_live, tot_read, tot_miss = "", 0, 0, 0
        for src, unit, live, off, why in v1.CHECK_MAP:
            read = sum(d.checked.get(n, (0, ""))[0] or 0 for n in live)
            miss = sum(len(d.counted(n)) for n in live if n != 23)
            tot_live += len(live); tot_read += read; tot_miss += miss
            lst = "".join(f'<div class="mrow"><span class="chip cno">{E(v1.LABEL(n))}</span><span>{E(name(n))}</span>'
                          f'<span class="mut small">{E(str(d.checked.get(n, (0, ""))[0] or 0))} read · {len(d.counted(n)) if n != 23 else 0} counted</span></div>' for n in live)
            lst += "".join(f'<div class="mrow off"><span class="chip grey">{E(v1.LABEL(n))}</span><span>{E(name(n))}</span><span class="mut small">off</span></div>' for n in off)
            rows += (f'<div class="card"><div class="sec-head"><h2>{E(src)}</h2><span class="pill">{len(live)}</span>'
                     f'<span class="hint">checks live · one item = {E(unit)}</span></div><div class="pad">{lst}'
                     + (f'<p class="mut small">{E(why)}</p>' if why else "") + '</div></div>')
        body = ('<div class="grid g3">' + stat(tot_live, "Checks per source, live", "fixed in advance; none come from comments")
                + stat(tot_read, "Items checked today", "sum of what each live check read") + stat(tot_miss, "Misses counted", "from these checks today", "late" if tot_miss else "")
                + '</div><p class="mut small">Agreed 22 Dec: every source has a known, fixed set of checks, so the number of checks made each day can be audited. '
                'Read = items that check looked at today; counted = misses it found.</p>' + rows)
    elif c == "settings":
        rows = "".join(f'<div class="srow"><label for="s_{E(s["k"])}">{E(s["note"])}</label><input id="s_{E(s["k"])}" type="text" name="{E(s["k"])}" value="{E(s["v"])}"></div>' for s in d.sets)
        ref = "".join(f'<div class="srow ro"><span>{E(k)}</span><span class="mut">{E(v)}</span></div>' for k, v in REFRESH)
        body = (f'<div class="card"><div class="sec-head">{ICON["gear"]}<h2>Settings</h2></div><p class="mut small pad">Limits used by the checks (rule 43). '
                f'Changes apply on the next run.</p><form method="post" action="/v1/settings" class="sform">{rows}'
                f'<div class="srow"><label for="s_reason">Reason for the change (required)</label><input id="s_reason" type="text" name="reason" required></div><div class="sact"><button class="btn">Save changes</button></div></form></div>'
                f'<div class="card"><div class="sec-head">{ICON["refresh"]}<h2>Data refresh</h2></div>{ref}</div>')
    else:
        live = [no for no in v1.CHECKS if no <= 32]
        total = sum(len(d.counted(no)) for no in live if no != 23)
        nd_all = len(not_done_rows(d))
        rules_n = sum(len(d.counted(no)) for no in v1.CHECKS if no > 32)
        cleanup = nd_tasks([m for m in d.rows if m.get("kind") == "cleanup"])
        import blueprint
        ids_of = lambda no: " · rule " + " / ".join(blueprint.CHECK[no]) if no in blueprint.CHECK else ""
        def trow(no, what, area, whose, v1row=True):
            n = len(d.counted(no))
            ch = d.checked.get(no, (0, "not run yet"))[1]
            cls = "late" if n and no != 23 else "info" if n else "grey"
            lab = f'{n} {"changed in 24 h" if no == 23 else "counted"}'
            return (f'<a class="{"row" if v1row else "row x"}" href="/v1?c={no}" data-n="{n}">'
                    f'<span class="ck-no">{E(v1.LABEL(no))}</span>'
                    f'<div class="ck-what"><div class="who"><span>{E(clean(what))}</span></div><div class="line2">{E(area)} · whose miss: {E(whose)}{E(ids_of(no))}</div></div>'
                    f'<div class="line2 small ck-read hide-sm" title="{E(ch)}">{E(ch)}</div>'
                    f'<span class="ck-cnt"><span class="chip {cls}">{E(lab)}</span></span><span class="ck-go">›</span></a>')
        def tcard(gid, title, hint, rows_, n, total_checks, hit):
            return (f'<details class="card ck-card" id="{gid}"{" open" if gid == "g0" else ""}><summary class="sec-head"><span class="ck-caret"></span><h2>{E(title)}</h2><span class="pill">{n}</span>'
                    f'<span class="hint">{E(hint)}</span><span class="ck-meta">{hit} of {total_checks} checks with misses</span></summary>'
                    '<div class="ck-list"><div class="ck-h"><span>Check</span><span>What it looks for</span><span class="hide-sm">What it read today</span>'
                    f'<span class="ck-cnt">Today</span><span></span></div>{rows_}</div></details>')
        sections, tiles = [], []
        for gi, (g, nos) in enumerate(GROUPS):
            nos = [x for x in nos if x < 100]
            n = sum(len(d.counted(x)) for x in nos if x != 23)
            hit = sum(1 for x in nos if d.counted(x) and x != 23)
            sections.append(tcard(f"g{gi}", g, "V1 checks", "".join(trow(x, v1.CHECKS[x][1], v1.CHECKS[x][0], v1.CHECKS[x][2]) for x in nos), n, len(nos), hit))
            tiles.append((f"g{gi}", g, n, len(nos)))
        ext = [x for x in v1.CHECKS if 900 < x < 1000]
        newbp_n = sum(len(d.counted(x)) for x in ext)
        sections.append(tcard("gx", "Extra checks (old blueprint)", "not in the V1 list; kept until Anmol decides",
                              "".join(trow(x, v1.CHECKS[x][1], v1.CHECKS[x][0], v1.CHECKS[x][2], False) for x in ext), newbp_n, len(ext), sum(1 for x in ext if d.counted(x))))
        tiles.append(("gx", "Extra checks", newbp_n, len(ext)))
        bp_n = sum(len(d.counted(x)) for x in v1.BP_CHECKS)
        sections.append(tcard("gb", "Monitoring Blueprint checks", "plain rules on data already read",
                              "".join(trow(x, v1.BP_CHECKS[x][1], v1.BP_CHECKS[x][0], ROLE_NAME.get(v1.BP_CHECKS[x][2], v1.BP_CHECKS[x][2]), False) for x in v1.BP_CHECKS),
                              bp_n, len(v1.BP_CHECKS), sum(1 for x in v1.BP_CHECKS if d.counted(x))))
        tiles.append(("gb", "Blueprint", bp_n, len(v1.BP_CHECKS)))
        notlive = "".join(f'<a class="ck-nl" href="/v1?c={no}"><span class="ck-no grey">{no}</span><span>{E(v1.NOT_LIVE[no])}</span></a>' for no in sorted(v1.NOT_LIVE))
        tiles.append(("gn", "Not live", None, len(v1.NOT_LIVE)))
        body = ('<div class="grid g4 g5">' + stat(nd_tasks(not_done_rows(d)), "Not done tasks", "the one number: the same on the home page and on Todoist", "late", href="/")
                + stat(total, "Misses counted today", "the V1 checks below (1 to 32); each repeats daily", "late" if total else "")
                + stat(len(live), "Checks live", f"of the {len(v1.STAGE1)} stage-1 checks; plain rules, no AI")
                + stat(rules_n + bp_n, "Rule and blueprint misses", "the extra and blueprint checks below")
                + stat(cleanup, "Old cards to clean up", "listed once, not counted", href="/v1?c=cleanup") + '</div>'
                f'<div class="ck-info">{ICON["alert"]}<div><b>Not done: {nd_tasks(not_done_rows(d))} tasks</b> is the one number on the home page, in the menu, in the daily report and on Todoist. This page counts misses, check by check: those tasks have {nd_all} misses in them. '
                f'That is different from Misses counted today only because it adds the extra and blueprint misses on the five platforms '
                f'({nd_all - total:+d}); team and monitor items are listed here only.</div></div>'
                '<div class="ck-tiles">' + "".join(
                    f'<a class="ck-tile" href="#{gid}" onclick="cko(\'{gid}\')"><span class="ck-tile-t">{E(t)}</span>'
                    + (f'<b class="{"tm-red" if n_ else ""}">{n_}</b><span class="mut small">{k_} checks</span>' if n_ is not None else
                       f'<b class="mut">{k_}</b><span class="mut small">waiting on data or a decision</span>') + '</a>' for gid, t, n_, k_ in tiles) + '</div>'
                '<div class="cv-bar ck-bar card"><div class="ck-oc"><button type="button" class="btn sm ghost" onclick="cka(true)">Expand all</button><button type="button" class="btn sm ghost" onclick="cka(false)">Collapse all</button></div><div class="cv-seg"><a class="on" href="#" onclick="ckf(\'all\',this);return false">All checks</a>'
                '<a href="#" onclick="ckf(\'hit\',this);return false">With misses</a><a href="#" onclick="ckf(\'zero\',this);return false">Nothing found</a></div>'
                '<input id="ckq" type="search" placeholder="Search a check: number, words, area or person" oninput="ckq(this.value)"></div>'
                + "".join(sections)
                + f'<details class="card ck-card" id="gn"><summary class="sec-head"><span class="ck-caret"></span><h2>Not live</h2><span class="pill">{len(v1.NOT_LIVE)}</span>'
                  f'<span class="hint">on the V1 list, not switched on yet</span></summary><div class="ck-nls">{notlive}</div>'
                + (f'<p class="mut small pad">On the client list but not found in WhatsApp: {E(", ".join(d.miss))}.</p>' if d.miss else "") + '</details>'
                + "<script>let ckm='all';function ckapply(){const q=(document.getElementById('ckq').value||'').trim().toLowerCase();"
                  "document.querySelectorAll('.ck-list a.row').forEach(r=>{const n=+r.dataset.n;const okm=ckm=='all'||(ckm=='hit'?n>0:n==0);"
                  "r.style.display=(okm&&(!q||r.textContent.toLowerCase().includes(q)))?'':'none'});"
                  "document.querySelectorAll('.ck-card').forEach(c=>{const rs=c.querySelectorAll('.ck-list a.row');if(!rs.length)return;"
                  "const any=[...rs].some(r=>r.style.display!=='none');c.style.display=any?'':'none';if((q||ckm!='all')&&any)c.open=true})}"
                  "function cko(id){const d=document.getElementById(id);if(d)d.open=true}"
                  "function cka(o){document.querySelectorAll('details.ck-card').forEach(d=>d.open=o)}"
                  "function ckf(m,a){ckm=m;a.parentNode.querySelectorAll('a').forEach(x=>x.classList.remove('on'));a.classList.add('on');ckapply()}"
                  "function ckq(){ckapply()}</script>")
    when = (coverage._t(d.rr["at"]).astimezone(IST).strftime("%d %b, %H:%M") + " IST") if d.rr else "not yet"
    head = (f'<div class="head"><div><h1>V1 checks</h1><p class="ref">{ICON["refresh"]}Updated {E(when)}. Refreshes every 30 min. Read only.</p></div>'
            f'<div class="tools"><a class="btn ghost" href="/v1/checks.pdf">{ICON["file"]}All items (PDF)</a>'
            f'<a class="btn ghost" href="/v1/checks.pdf?what=summary">{ICON["file"]}Per check (PDF)</a>'
            f'<a class="btn ghost" href="/v1/report.pdf">{ICON["file"]}Daily report (PDF)</a></div></div>')
    return page("V1 checks", head + faults + nav + body, user, "v1")


LABELS = ["", "Active client", "Inactive client", "Lead", "Team", "Vendor", "Ignore"]
LABEL_COLORS = {"blue": "info", "green": "ok", "orange": "warn", "red": "late", "purple": "brand", "grey": "grey"}
SEED_COLORS = {"Active client": "green", "Inactive client": "grey", "Lead": "blue", "Team": "purple", "Vendor": "orange", "Ignore": "grey"}

def get_labels(con):
    """Admin-made labels (dashboard only: nothing is written to Todoist or WhatsApp). The first time, the old fixed list is copied in."""
    rows = con.execute("SELECT name, color FROM v1_labels ORDER BY name COLLATE NOCASE").fetchall()
    if not rows and not con.execute("SELECT 1 FROM state WHERE k='labels_seeded'").fetchone():
        for n in LABELS[1:]:
            con.execute("INSERT OR IGNORE INTO v1_labels(name,color,added_by,added_at) VALUES(?,?,?,?)", (n, SEED_COLORS.get(n, "grey"), "system", now_iso()))
        con.execute("INSERT OR REPLACE INTO state(k,v) VALUES('labels_seeded','1')"); con.commit()
        rows = con.execute("SELECT name, color FROM v1_labels ORDER BY name COLLATE NOCASE").fetchall()
    return {r[0]: r[1] or "grey" for r in rows}

def label_chip(name, labels):
    return f'<span class="chip {LABEL_COLORS.get(labels.get(name, "grey"), "grey")}">{E(name)}</span>' if name else ""

def label_form(r, labels, back, cat=True):
    """Category and label for one chat, room or board (admin)."""
    opts = "".join(f'<option{" selected" if c == (r.get("category") or "Unsorted") else ""}>{E(c)}</option>' for c in categorize.CATEGORIES)
    lopts = '<option value="">No label</option>' + "".join(f'<option value="{E(l)}"{" selected" if l == (r.get("label") or "") else ""}>{E(l)}</option>' for l in labels)
    return (f'<form method="post" action="/sort" class="inl"><input type="hidden" name="platform" value="{E(r["platform"])}">'
            f'<input type="hidden" name="key" value="{E(r["key"])}"><input type="hidden" name="back" value="{E(back)}">'
            + (f'<select name="category">{opts}</select>' if cat else f'<input type="hidden" name="category" value="{E(r.get("category") or "Unsorted")}">')
            + f'<select name="label">{lopts}</select><button class="btn sm">Save</button></form>')

def labels_card(labels, counts, back):
    rows = "".join(f'<div class="sr-lab"><div class="sr-lab-top">{label_chip(n, labels)}<span class="mut small">used on {counts.get(n, 0)}</span>'
                   f'<button type="button" class="linkbtn small" onclick="this.closest(\'.sr-lab\').classList.toggle(\'open\')">Edit</button></div>'
                   f'<form method="post" action="/labels" class="sr-lab-form">'
                   f'<input type="hidden" name="old" value="{E(n)}"><input type="hidden" name="back" value="{E(back)}">'
                   f'<input type="text" name="name" value="{E(n)}" maxlength="40" required><select name="color">'
                   + "".join(f'<option{" selected" if k == col else ""}>{k}</option>' for k in LABEL_COLORS)
                   + f'</select><button class="btn sm" name="do" value="save">Save</button>'
                   f'<button class="btn sm danger" name="do" value="delete" onclick="return confirm(\'Delete this label? It is taken off every chat that has it.\')">Delete</button>'
                   f'</form></div>' for n, col in labels.items())
    add = (f'<form method="post" action="/labels" class="sr-add"><input type="hidden" name="do" value="add">'
           f'<input type="hidden" name="back" value="{E(back)}"><input type="text" name="name" placeholder="New label" maxlength="40" required>'
           '<select name="color">' + "".join(f'<option>{k}</option>' for k in LABEL_COLORS) + '</select><button class="btn sm">Add</button></form>')
    return (f'<div class="card"><div class="sec-head">{ICON["tag"]}<h2>Labels</h2><span class="pill">{len(labels)}</span></div>'
            f'<p class="mut small sr-note">Shown on the dashboard only, never written to Todoist or WhatsApp. Admins can add, rename, recolour or delete.</p>'
            f'<div class="sr-labs">{rows or "<div class=empty>No labels yet.</div>"}</div>{add}</div>')

def sort_page(user, role, tab):
    numb = all_numbers()
    con = db()
    rows = [dict(r) for r in con.execute("SELECT platform, key, name, category, label, cat_by, cat_reason, last_activity, project "
                                         "FROM places ORDER BY name")]
    last = {}
    for r in con.execute("SELECT chat_id, group_concat(text, ' | ') FROM (SELECT chat_id, text FROM wa_messages ORDER BY time DESC) GROUP BY chat_id"):
        last[r[0]] = (r[1] or "")[:220]
    labels = get_labels(con)
    con.close()
    admin = role == "admin"
    todo = [r for r in rows if (r["category"] or "Unsorted") == "Unsorted" and r["platform"] in ("whatsapp", "telegram")]
    opts = lambda cur: "".join(f'<option{" selected" if c == cur else ""}>{E(c)}</option>' for c in categorize.CATEGORIES)
    lopts = lambda cur: '<option value="">No label</option>' + "".join(f'<option value="{E(l)}"{" selected" if l == (cur or "") else ""}>{E(l)}</option>' for l in labels)
    def form(r, btn="Save", cls="sr-form"):
        return (f'<form method="post" action="/sort" class="{cls}"><input type="hidden" name="platform" value="{E(r["platform"])}">'
                f'<input type="hidden" name="key" value="{E(r["key"])}"><input type="hidden" name="tab" value="{E(tab)}">'
                f'<select name="category" title="Category">{opts(r["category"] or "Unsorted")}</select><select name="label" title="Label">{lopts(r["label"])}</select>'
                f'<button class="btn sm">{btn}</button></form>')
    gl = lambda r: f'/group?p={E(r["platform"])}&k={urllib.parse.quote(r["key"])}'
    plat = lambda p: f'<span class="cv-plat">{ICON[PICON.get(p, "file")]}{E(PLAT.get(p, p))}</span>'
    by_p = {}
    for r in rows: by_p.setdefault(r["platform"], []).append(r)
    plats = [p for p in ("whatsapp", "upwork", "todoist", "telegram") if p in by_p]
    tab = tab if tab in plats else plats[0]
    src = lambda r: {"admin": "Set by an admin", "list": "Anmol's client list"}.get(r["cat_by"] or "", r["cat_reason"] or "Automatic")
    n_auto = sum(1 for r in rows if (r["cat_by"] or "auto") == "auto" and r["category"] not in (None, "Unsorted"))
    n_list = sum(1 for r in rows if r["cat_by"] == "list"); n_admin = sum(1 for r in rows if r["cat_by"] == "admin")
    out = [f'<div class="head"><div><h1>Categories</h1><p>Every chat, room and Todoist board is sorted automatically from its name, its messages '
           f'and Anmol\'s client list. Only the ones the system is not sure about wait for you; your answer is saved and never asked again.</p></div></div>'
           + '<div class="grid g4">' + stat(len(rows), "Places", "chats, rooms and boards")
           + stat(n_auto, "Sorted automatically", "from names and messages", "ok") + stat(n_list + n_admin, "Confirmed", f"{n_list} from Anmol's list, {n_admin} by an admin")
           + stat(len(todo), "Waiting for you", "not clear enough to sort", "late" if todo else "ok", "#wait") + '</div>']
    # waiting + labels side by side
    out.append(f'<div class="sr-two{"" if admin else " one"}"><div class="card" id="wait"><div class="sec-head">{ICON["alert"]}<h2>Waiting for your decision</h2>'
               f'<span class="pill">{len(todo)}</span><span class="hint">the system was not sure: pick a category and save</span></div>')
    if todo:
        out.append('<div class="sr-wait"><table class="cv-tbl"><thead><tr><th>Place</th><th>' + ("Category and label" if admin else "") + '</th></tr></thead><tbody>')
        for r in todo:
            msg = last.get(r["key"], "") or "No messages since 1 Dec"
            out.append(f'<tr><td><div class="sr-pl">{plat(r["platform"])}</div>{numb_tag(numb.get((r["platform"], r["key"])))}<a class="cv-name plink" href="{gl(r)}">{E(r["name"])}</a><div class="cv-sub" title="{E(msg)}">{E(msg)}</div></td>'
                       f'<td class="r">{form(r) if admin else ""}</td></tr>')
        out.append('</tbody></table></div>')
    else:
        out.append('<div class="empty">Nothing waiting: every place is sorted.</div>')
    out.append('</div>')
    if admin:
        out.append(labels_card(labels, {l: sum(1 for r in rows if r.get("label") == l) for l in labels}, f"/sort?tab={tab}"))
    out.append('</div>')
    # sorted places for the chosen platform
    shown = [r for r in by_p.get(tab, []) if (r["category"] or "Unsorted") != "Unsorted"]
    cats = [(c, [r for r in shown if r["category"] == c]) for c in categorize.CATEGORIES]
    cats = [(c, inc) for c, inc in cats if inc]
    out.append(f'<div class="card cv-places"><div class="sec-head">{ICON["tag"]}<h2>Sorted places</h2><span class="pill">{len(shown)}</span>'
               f'<span class="hint">{E(PLAT.get(tab, tab))}: every sorted chat, room or board by category</span></div>')
    out.append('<div class="cv-bar"><div class="cv-seg">' + "".join(
        f'<a class="{"on" if p == tab else ""}" href="/sort?tab={p}">{E(PLAT.get(p, p))}<span>{len(by_p[p])}</span></a>' for p in plats)
        + '</div><input id="cvq" type="search" placeholder="Search name, label or category" oninput="srf(this.value)"></div>')
    out.append('<div class="sr-cats">' + "".join(f'<a class="cv-cat {CAT_CLS.get(c, "c8")}" href="#cat{i}" onclick="srg({i},1)">{E(c)} <b>{len(inc)}</b></a>'
                                                 for i, (c, inc) in enumerate(cats)) + '</div>')
    ncol = 4 if admin else 3
    out.append('<div class="tbl-wrap"><table class="cv-tbl"><thead><tr><th>Place</th><th>Label</th><th>Sorted by</th>' + ("<th></th>" if admin else "") + '</tr></thead><tbody>')
    k = 0
    for i, (c, inc) in enumerate(cats):
        shut = len(inc) > 25
        out.append(f'<tr class="cv-grp sr-g{" shut" if shut else ""}" id="cat{i}" onclick="srg({i})"><td colspan="{ncol}"><div class="cv-grp-in"><span class="caret"></span><span class="cv-cat {CAT_CLS.get(c, "c8")}">{E(c)}</span>'
                   f'<span class="mut small">{len(inc)} {"place" if len(inc) == 1 else "places"}</span><span class="sr-show">{"show" if shut else "hide"}</span></div></td></tr>')
        for r in inc:
            k += 1
            edit = (f'<td class="r"><button type="button" class="btn sm ghost" onclick="cve({k})">Change</button></td>' if admin else "")
            out.append(f'<tr class="cv-row" data-i="{k}" data-c="{E(c)}" data-g="{i}"{" hidden" if shut else ""}><td>{numb_tag(numb.get((r["platform"], r["key"])))}<a class="cv-name plink" href="{gl(r)}">{E(r["name"])}</a>'
                       + (f'<div class="cv-sub">{E(r["project"])}</div>' if r.get("project") else "") + '</td>'
                       f'<td>{label_chip(r["label"], labels) if r.get("label") else "<span class=mut>–</span>"}</td>'
                       f'<td class="small mut"><div class="cv-sub" style="max-width:420px" title="{E(src(r))}">{E(src(r))}</div></td>{edit}</tr>')
            if admin:
                out.append(f'<tr class="cv-edit" id="cve{k}" hidden><td colspan="{ncol}"><div class="cv-edit-box">{form(r, "Save", "sr-form wide")}</div></td></tr>')
    if not cats:
        out.append(f'<tr><td colspan="{ncol}"><div class="empty">Nothing sorted on {E(PLAT.get(tab, tab))} yet.</div></td></tr>')
    out.append('</tbody></table></div></div>')
    out.append("<script>function cve(i){const e=document.getElementById('cve'+i);e.hidden=!e.hidden;"
               "document.querySelector('.cv-row[data-i=\"'+i+'\"]').classList.toggle('open',!e.hidden)}\n"
               "function srf(q){q=q.trim().toLowerCase();document.querySelectorAll('.cv-row').forEach(r=>{const h=!q||(r.textContent+' '+r.dataset.c).toLowerCase().includes(q);"
               "r.style.display=h?'':'none';const e=document.getElementById('cve'+r.dataset.i);if(e&&!h)e.hidden=true});"
               "document.querySelectorAll('.cv-grp').forEach(g=>g.style.display=q?'none':'')}\n"
               "function srg(i,o){const g=document.getElementById('cat'+i);const shut=o?false:!g.classList.contains('shut');g.classList.toggle('shut',shut);"
               "g.querySelector('.sr-show').textContent=shut?'show':'hide';document.querySelectorAll('.cv-row[data-g=\"'+i+'\"]').forEach(r=>{r.hidden=shut;"
               "if(shut){const e=document.getElementById('cve'+r.dataset.i);if(e)e.hidden=true}})}</script>")
    return page("Categories", "".join(out), user, "sort", {"to_sort": len(todo)})

def board_page(user, pl):
    """One Todoist project: every card and every check made on it, with the result."""
    import v1
    con = db()
    logs = con.execute("SELECT item, check_no, result, detail, num, nth FROM v1_place_log WHERE platform='todoist' AND key=? ORDER BY item, check_no, nth",
                       (pl["key"],)).fetchall()
    when = (con.execute("SELECT at FROM runs WHERE source='v1'").fetchone() or [""])[0]
    con.close()
    ALL = {**v1.CHECKS, **v1.BP_CHECKS, 0: ("Todoist", "Card moved to the Completed column", "")}
    cards = {}
    for item, no, res, det, num, nth in logs:
        title, _, why = (det or "").partition("|")
        cards.setdefault(item, {"title": title, "num": num, "checks": []})["checks"].append((no, res, why, {"check_no": no, "num": num, "nth": nth, "category": pl["category"] or "Unsorted"}))
    state = lambda cs: ("done" if any(n == 0 for n, *_ in cs) else "late" if any(r == "not done" for _, r, *_ in cs) else
                        "old" if any(r == "old" for _, r, *_ in cs) else "ok")
    order = {"late": 0, "old": 1, "ok": 2, "done": 3}
    lst = sorted(cards.items(), key=lambda kv: (order[state(kv[1]["checks"])], kv[1]["title"].lower()))
    cnt = {s: sum(1 for _, cd in lst if state(cd["checks"]) == s) for s in order}
    TAG = {"late": ("late", "Not done"), "old": ("warn", "Old backlog"), "ok": ("ok", "All checks passed"), "done": ("grey", "Completed")}
    RES = {"ok": ("ok", "Done"), "not done": ("late", "Not done"), "old": ("warn", "Old backlog"), "done": ("grey", "Completed")}
    rows = []
    for item, cd in lst:
        s = state(cd["checks"])
        chips = "".join(f'<span class="chip {RES.get(r, ("grey", r))[0]}" title="{E(why)}">{E(rid(k_)["id"] if n else "Completed")}</span>' for n, r, why, k_ in cd["checks"])
        det = "".join(f'<tr><td>{rid_chip(k_, full=True) if n else "-"}</td><td>{E(ALL.get(n, ("", "?"))[1])}</td>'
                      f'<td><span class="chip {RES.get(r, ("grey", r))[0]}">{E(RES.get(r, ("", r))[1])}</span></td><td class="mut small">{E(why)}</td></tr>'
                      for n, r, why, k_ in cd["checks"])
        rows.append(f'<details class="plc card-row" data-s="{s}"><summary class="plc-head"><span class="chip {TAG[s][0]}">{TAG[s][1]}</span>'
                    f'<span class="plc-name">{numb_tag(cd["num"])}{E(cd["title"])}</span><span class="muted-r">{chips}</span>'
                    f'<a class="iconlink" href="https://app.todoist.com/app/task/{E(item)}" target="_blank" rel="noopener" title="Open in Todoist">{ICON["ext"]}</a>'
                    f'<span class="caret"></span></summary><div class="tblwrap"><table class="dt"><thead><tr><th>Check</th><th>What</th><th>Result</th><th>Why</th></tr></thead>'
                    f'<tbody>{det}</tbody></table></div></details>')
    filt = "".join(f'<a class="{"on" if k == "all" else ""}" href="#" onclick="bf(\'{k}\',this);return false">{E(l)} ({n})</a>'
                   for k, l, n in [("all", "All cards", len(lst)), ("late", "Not done", cnt["late"]), ("old", "Old backlog", cnt["old"]),
                                   ("ok", "All checks passed", cnt["ok"]), ("done", "Completed", cnt["done"])])
    body = (f'<a class="crumb" href="/sort?tab=todoist">← Todoist projects</a><div class="head"><div><h1>{E(pl["name"])}</h1>'
            f'<p>{numb_tag(all_numbers().get(("todoist", pl["key"])))}Todoist project · {E(pl["category"] or "Unsorted")} · every card and every check made on it. A card in the Completed column counts as done; '
            f'comments are read only for check 25 (a tagged person must answer). Checked {E(when[:16].replace("T", " "))} UTC.</p></div>'
            f'<div class="tools"><a class="btn ghost" href="https://app.todoist.com/app/project/{E(pl["key"])}" target="_blank" rel="noopener">{ICON["ext"]}Open in Todoist</a></div></div>'
            + '<div class="grid g4">' + stat(len(lst), "Cards checked", "open cards and cards in Completed")
            + stat(cnt["late"], "Not done", "at least one check failed", "late" if cnt["late"] else "ok")
            + stat(cnt["ok"], "All checks passed", "on time, owner and date set", "ok") + stat(cnt["done"], "Completed", "in the Completed column") + '</div>'
            f'<div class="tabs" style="margin-bottom:12px">{filt}</div>'
            f'<div class="card">{"".join(rows) or "<div class=empty>No cards checked on this project.</div>"}</div>'
            '<p class="mut small">Checks on each card: 31 past its due date or deadline · 32 owner and date (not needed in Backlog) · 24 date moved after it was due · '
            '26 In Review over 24 h · 25 tagged person answered. Open a card to see why each check passed or failed.</p>'
            '<script>function bf(s,a){document.querySelectorAll(".card-row").forEach(d=>d.style.display=(s=="all"||d.dataset.s==s)?"":"none");'
            'a.parentNode.querySelectorAll("a").forEach(x=>x.classList.remove("on"));a.classList.add("on")}</script>')
    return page(pl["name"], body, user, "sort")

def group_page(user, p, k, name):
    import v1
    con = db()
    pl = (con.execute("SELECT * FROM places WHERE platform=? AND key=?", (p, k)).fetchone() if k else
          con.execute("SELECT * FROM places WHERE name=? ORDER BY last_activity DESC", (name,)).fetchone())
    if not pl:
        con.close(); return page("Not found", "<p>Not found.</p>", user)
    pl = dict(pl)
    if pl["platform"] == "todoist":
        con.close(); return board_page(user, pl)
    pnum = all_numbers().get((pl["platform"], pl["key"]), "")
    logs = con.execute("SELECT check_no, result, detail, num, nth FROM v1_place_log WHERE (platform=? AND key=?) OR (num!='' AND num=?) ORDER BY check_no, nth", (pl["platform"], pl["key"], pnum)).fetchall()
    misses = [dict(r) for r in con.execute("SELECT * FROM v1_misses WHERE closed_at IS NULL AND place=? AND COALESCE(kind,'miss') IN ('miss','ai_preview')",
                                           (pl["name"],))]
    ai = con.execute("SELECT type, quote, quote_time, closed_at, close_reason FROM v1_ai_items WHERE chat_key=? ORDER BY quote_time DESC", (pl["key"],)).fetchall()
    board = v1.CLIENT_BOARDS.get(v1.client_name(pl["name"]))
    bmiss = [dict(r) for r in con.execute("SELECT * FROM v1_misses WHERE closed_at IS NULL AND place=? AND COALESCE(kind,'miss')='miss' AND check_no!=23", (board,))] if board else []
    nmsg = con.execute("SELECT count(*), max(time) FROM wa_messages WHERE chat_id=?", (pl["key"],)).fetchone()
    con.close()
    ALL = {**v1.CHECKS, **v1.BP_CHECKS}
    rows = "".join(f'<tr><td>{rid_chip({"check_no": n, "num": num, "nth": nth, "category": pl["category"] or "Unsorted"}, full=True)}</td><td>{E(ALL.get(n, ("", "?"))[1])}</td>'
                   f'<td><span class="chip {"ok" if res == "ok" else "late"}">{"Done" if res == "ok" else "Not done"}</span></td><td class="mut small">{E(det or "")}</td></tr>'
                   for n, res, det, num, nth in logs)
    airows = "".join(f'<tr><td>{E(t_)}</td><td>{E(q)}</td><td class="mut small">{E((qt or "")[:16].replace("T", " "))}</td>'
                     f'<td><span class="chip {"ok" if cl else "warn"}">{"Has a card" if cl else "No card yet"}</span> <span class="mut small">{E(cr or "")}</span></td></tr>'
                     for t_, q, qt, cl, cr in ai)
    body = (f'<a class="crumb" href="/sort">← Categories</a><div class="head"><div><h1>{E(pl["name"])}</h1>'
            f'<p>{numb_tag(pnum)}{E(PLAT.get(pl["platform"], pl["platform"]))} · {E(pl["category"] or "Unsorted")}{(" · " + E(pl["label"])) if pl.get("label") else ""} · '
            f'{E(pl.get("cat_reason") or "")} · {nmsg[0] or 0} messages since 1 Dec</p></div></div>'
            + '<div class="grid g3">' + stat(sum(1 for x in logs if x[1] == "ok"), "Checks done", "passed on the last run", "ok")
            + stat(sum(1 for x in logs if x[1] != "ok"), "Checks not done", "open misses for this chat", "late" if any(x[1] != "ok" for x in logs) else "")
            + stat(len(bmiss), "Todoist misses", f"on the board {board}" if board else "no Todoist board linked") + '</div>'
            f'<div class="card"><div class="sec-head">{ICON["list"]}<h2>Every check on this chat</h2><span class="pill">{len(logs)}</span></div>'
            + (f'<div class="tblwrap"><table class="dt"><thead><tr><th>Check</th><th>What</th><th>Result</th><th>Why</th></tr></thead><tbody>{rows}</tbody></table></div>'
               if rows else '<p class="pad mut">This chat is not checked: it is not a client or lead chat (see its category).</p>') + '</div>'
            + (f'<div class="card"><div class="sec-head">{ICON["alert"]}<h2>Open misses</h2><span class="pill">{len(misses)}</span></div><div class="rows">'
               + "".join(v1_item(m) for m in misses) + '</div></div>' if misses else "")
            + (f'<div class="card"><div class="sec-head">{ICON["coin"]}<h2>AI: things that must be in Todoist</h2><span class="pill">{len(ai)}</span></div>'
               f'<div class="tblwrap"><table class="dt"><thead><tr><th>Type</th><th>Message</th><th>When</th><th>Todoist</th></tr></thead><tbody>{airows}</tbody></table></div></div>' if ai else "")
            + (f'<div class="card"><div class="sec-head">{ICON["check"]}<h2>Todoist board: {E(board)}</h2><span class="pill">{len(bmiss)}</span></div><div class="rows">'
               + ("".join(v1_item(m) for m in bmiss) or '<div class="empty">Nothing open on the board.</div>') + '</div></div>' if board else ""))
    return page(pl["name"], body, user, "sort")

def why_parts(con, m):
    """What stands behind one miss: its Todoist card or chat, every check run on it, the messages and the card activity. Used by the Why page and the board popup."""
    import v1
    mid = m["id"]
    tid = (re.search(r"/task/([A-Za-z0-9]+)", m.get("link") or "") or [None, None])[1]
    pl = con.execute("SELECT * FROM places WHERE name=? AND platform IN ('whatsapp','telegram','upwork') ORDER BY last_activity DESC", (m["place"],)).fetchone()
    pl = dict(pl) if pl else None
    # every check run on the same place (or the same Todoist card)
    keys = {tid or m["place"]} | ({pl["key"]} if pl and not tid else set())
    if m["platform"] != "todoist":      # CRM lines are stored under the card id, the client's name or the chat the lead came from
        keys |= {m["place"]} | {r[0] for r in con.execute("SELECT key FROM v1_place_log WHERE miss_id=?", (mid,)) if r[0]}
    keys = sorted(k for k in keys if k); q_ = ",".join("?" * len(keys))
    logs = con.execute(f"SELECT DISTINCT check_no, result, detail, place FROM v1_place_log WHERE item IN ({q_}) OR miss_id=?"
                       + (f" OR key IN ({q_})" if m["platform"] != "todoist" else "") + (" OR place=?" if not tid else "") + " ORDER BY check_no",
                       keys + [mid] + (keys if m["platform"] != "todoist" else []) + ([m["place"]] if not tid else [])).fetchall()
    others = [dict(r) for r in con.execute("SELECT id, check_no, title, owner FROM v1_misses WHERE closed_at IS NULL AND id!=? AND "
                                           + ("link LIKE ?" if tid else "place=?") + " AND COALESCE(kind,'miss')='miss' ORDER BY check_no",
                                           (mid, f"%/task/{tid}%" if tid else m["place"]))]
    # the source itself
    src_rows, src_title = [], ""
    if m["platform"] in ("whatsapp", "telegram") or (pl and m["platform"] == "crm" and pl["platform"] in ("whatsapp", "telegram")):
        pk = pl["key"] if pl else None
        team = [n.lower() for n in v1.team_names(con)]
        if pl and pl["platform"] == "whatsapp":
            src_title = "Last messages in this WhatsApp chat (what the check read)"
            src_rows = [(r[0], r[1] or ("us" if r[3] else "?"), r[2], r[3] or r[4] == "team") for r in con.execute(
                "SELECT time, author, text, from_me, who FROM wa_messages WHERE chat_id=? AND time>=? ORDER BY time DESC LIMIT 15", (pk, v1.MONITOR_START))]
        elif pl and pl["platform"] == "telegram":
            src_title = "Last messages in this Telegram group (what the check read)"
            src_rows = [(r[0], r[1] or "?", r[2], bool(r[3]) or any(t_ in (r[1] or "").lower() for t_ in team)) for r in con.execute(
                "SELECT time, from_name, text, is_bot FROM tg_messages WHERE chat_id=? AND time>=? ORDER BY time DESC LIMIT 15", (pk, v1.MONITOR_START))]
    card = con.execute("SELECT i.*, p.name AS board, s.name AS section, u.name AS assignee, a.name AS adder FROM td_items i "
                       "LEFT JOIN td_projects p ON p.id=i.project_id LEFT JOIN td_sections s ON s.id=i.section_id "
                       "LEFT JOIN td_users u ON u.id=i.responsible_uid LEFT JOIN td_users a ON a.id=i.added_by_uid WHERE i.id=?", (tid,)).fetchone() if tid else None
    acts = con.execute("SELECT event_date, event_type, initiator, extra FROM td_activity WHERE item_id=? ORDER BY event_date DESC LIMIT 12", (tid,)).fetchall() if tid else []
    notes = con.execute("SELECT posted_at, posted_uid, content FROM td_notes WHERE item_id=? AND is_deleted=0 ORDER BY posted_at DESC LIMIT 8", (tid,)).fetchall() if tid else []
    users = {k: v1.TIDY.get((v or "").strip().lower(), v) for k, v in con.execute("SELECT id, name FROM td_users")}
    if card: card = dict(card); card["assignee"], card["adder"] = (v1.TIDY.get((card[k] or "").strip().lower(), card[k]) for k in ("assignee", "adder"))
    return dict(tid=tid, pl=pl, logs=[tuple(r) for r in logs], others=others, src_rows=src_rows, src_title=src_title, card=card,
                acts=[tuple(a) for a in acts], notes=[tuple(n) for n in notes], users=users)

def ist(x):
    return coverage._t(x).astimezone(IST).strftime("%d %b %Y, %H:%M IST") if x and coverage._t(x) else "–"

def src_table(rows):
    trs = "".join(f'<tr><td class="nowrap small mut">{E(ist(t_))}</td><td class="nowrap"><span class="chip {"info" if us else "grey"}">{"Team" if us else "Client"}</span> '
                  f'{E(who_)}</td><td>{E((txt or "")[:400])}</td></tr>' for t_, who_, txt, us in rows)
    return f'<div class="tbl-wrap"><table class="cv-tbl"><thead><tr><th>When</th><th>Who</th><th>Message</th></tr></thead><tbody>{trs}</tbody></table></div>' if trs else ""

def act_table(acts, notes, users):
    trs = "".join(f'<tr><td class="nowrap small mut">{E(ist(a[0]))}</td><td>{E(a[1])}</td><td>{E(users.get(str(a[2]), str(a[2] or "")))}</td>'
                  f'<td class="small mut">{E(_act_text(a[3]))}</td></tr>' for a in acts)
    trs += "".join(f'<tr><td class="nowrap small mut">{E(ist(n_[0]))}</td><td>comment</td><td>{E(users.get(str(n_[1]), str(n_[1])))}</td>'
                   f'<td class="small">{E(MENTION.sub("", n_[2] or "")[:300])}</td></tr>' for n_ in notes)
    return f'<div class="tbl-wrap"><table class="cv-tbl"><thead><tr><th>When</th><th>What</th><th>Who</th><th>Details</th></tr></thead><tbody>{trs}</tbody></table></div>' if trs else ""

def log_table(logs):
    import v1
    ALL = {**v1.CHECKS, **v1.BP_CHECKS}
    rows_ = "".join(f'<tr><td><span class="chip cno">{E(("Check " if n < 100 else "") + v1.LABEL(n))}</span></td><td>{E(clean((ALL.get(n) or ("", "?"))[1]))}</td>'
                    f'<td><span class="chip {"ok" if r_ in ("ok", "done") else "late" if r_ == "not done" else "grey"}">'
                    f'{"Done" if r_ in ("ok", "done") else "Not done" if r_ == "not done" else "Old backlog" if r_ == "old" else E(r_)}</span></td>'
                    f'<td class="small mut">{E((d_ or "").split("|", 1)[-1])}</td></tr>' for n, r_, d_, _p in logs)
    return (f'<div class="tbl-wrap"><table class="cv-tbl"><thead><tr><th>Check</th><th>The rule</th><th>Result</th><th>Why</th></tr></thead><tbody>{rows_}</tbody></table></div>'
            if rows_ else '<div class="empty">No other checks logged for this place on the last run.</div>')

def why_page(user, mid):
    """24 Dec meeting: for every not-done item, the full trail. Which check, what it read, why it decided "not done", why that owner,
    and every other check run on the same place. Admins only."""
    import v1
    con = db()
    m = con.execute("SELECT * FROM v1_misses WHERE id=?", (mid,)).fetchone()
    if not m:
        con.close(); return page("Not found", '<p>This item is not in the list any more (it was closed or the id is wrong).</p>', user)
    m = dict(m)
    ALL = {**v1.CHECKS, **v1.BP_CHECKS}
    area, rule, whose_rule = (ALL.get(m["check_no"]) or ("", "", ""))[:3]
    whose_rule = ROLE_NAME.get(whose_rule, whose_rule) if m["check_no"] > 1000 else whose_rule
    checked = con.execute("SELECT checked, note, at FROM v1_checked WHERE check_no=?", (m["check_no"],)).fetchone()
    run_ = con.execute("SELECT at, ok, detail FROM runs WHERE source='v1'").fetchone()
    w = why_parts(con, m)
    tid, pl, logs, others, src_rows, src_title, card, acts, notes, users = (w[k] for k in (
        "tid", "pl", "logs", "others", "src_rows", "src_title", "card", "acts", "notes", "users"))
    con.close()
    f = ist
    lab = ("Check " if m["check_no"] < 100 else "") + v1.LABEL(m["check_no"])
    kind = m.get("kind") or "miss"
    status = ("Counted as not done" if kind == "miss" and not m.get("dup_of") else
              "Not counted: the same client is already counted by another check" if m.get("dup_of") else
              {"cleanup": "Not counted: old backlog (late before 1 Dec or before switch-on), listed once for cleanup",
               "info": "Not counted: listed for the report only", "wrong": "Not counted: a person marked this flag as wrong"}.get(kind, kind))
    step = lambda n, t_, body: (f'<div class="wy-step"><div class="wy-n">{n}</div><div class="wy-b"><h3>{t_}</h3>{body}</div></div>')
    kv = lambda rows_: '<dl class="wy-kv">' + "".join(f'<dt>{E(k)}</dt><dd>{v}</dd>' for k, v in rows_ if v not in (None, "")) + '</dl>'
    srclink = (f'<a href="{E(m["link"])}" target="_blank" rel="noopener">{E(m["link"])}</a>' if m.get("link") else "")
    place_link = f'<a class="plink" href="/group?name={urllib.parse.quote(m["place"] or "")}">{E(m["place"])}</a>'
    body = [f'<a class="crumb" href="javascript:history.back()">← Back</a><div class="head"><div><h1>Why is this not done?</h1>'
            f'<p>The full trail for one item: where it came from, which check, what the system read, how it decided, and why this owner.</p></div></div>',
            f'<div class="card wy-top"><div class="wy-top-in">{rid_chip(m, full=True)}'
            f'<span class="chip {"late" if kind == "miss" and not m.get("dup_of") else "grey"}">{E(status)}</span></div>'
            f'<div class="wy-title">{E(m["title"])}</div><div class="mut">{E(PLAT.get(m["platform"], m["platform"]))} · {place_link} · whose miss: <b>{E(m["owner"] or "")}</b></div></div>']
    body.append('<div class="card wy-steps">')
    body.append(step(1, "Where it came from", kv([
        ("Platform", E(PLAT.get(m["platform"], m["platform"]))), ("Group, project or client", place_link),
        ("Category", E((pl or {}).get("category") or "")), ("Source link", srclink),
        ("Todoist card", (f'{E(card["content"])} · board {E(card["board"] or "")} · column {E(card["section"] or "none")} · assignee '
                          f'{E(card["assignee"] or "nobody")} · due {E((card["due_date"] or "none")[:10])} · added by {E(card["adder"] or "?")}') if card else "")])))
    body.append(step(2, "The check that found it", kv([
        ("Check ID", f"<b>{E(cid(m))}</b>"), ("Rule in the blueprint", rule_line(m)), ("Check", E(lab)), ("What it looks for", E(clean(rule))), ("Area", E(area)), ("Whose miss, by the rule", E(whose_rule)),
        ("What this check read on the last run", E(checked[1]) if checked else "not run yet"),
        ("Last run", f'{f(run_[0])}{"" if run_[1] else " (with a fault: " + E(str(run_[2])[:160]) + ")"}' if run_ else "")])))
    ev = (f'<div class="quote">{E(m["evidence"])}</div>' if m.get("evidence") else "")
    body.append(step(3, "What the system found", kv([("Finding", E(m["title"])), ("Details", E(m["detail"] or "")),
                                                    ("Evidence", ev)])))
    body.append(step(4, "The decision", kv([
        ("Result", f'<b>{E(status)}</b>'), ("Counts from", E(f(m["since"]))), ("First seen by the monitor", E(f(m.get("first_seen")))),
        ("Last confirmed", E(f(m.get("last_seen")))),
        ("What closes it", "It closes by itself on the next run (every 30 min) once the rule is met: the reply is sent, the card is done or dated, "
                           "or the missing card or line is added.")])))
    body.append(step(5, "Whose miss, and why", kv([("Whose miss", f'<b>{E(m["owner"] or "")}</b>'),
        ("Why this person", E(m.get("owner_why") or "Recorded before 24 Dec; the next run (within 30 min) adds the reason."))])))
    body.append('</div>')
    if src_rows:
        body.append(f'<div class="card"><div class="sec-head">{ICON["chat"] if "chat" in ICON else ICON["list"]}<h2>{E(src_title)}</h2>'
                    f'<span class="pill">{len(src_rows)}</span><span class="hint">newest first, since 1 Dec</span></div>'
                    f'{src_table(src_rows)}</div>')
    if card:
        trs = act_table(acts, notes, users)
        if trs:
            body.append(f'<div class="card"><div class="sec-head">{ICON["check"]}<h2>What happened on the Todoist card</h2><span class="hint">activity and comments, newest first</span></div>'
                        f'{trs}</div>')
    body.append(f'<div class="card"><div class="sec-head">{ICON["list"]}<h2>Every check run on this {"card" if tid else "place"}</h2><span class="pill">{len(logs)}</span>'
                f'<span class="hint">the last run, done and not done</span></div>'
                + log_table(logs) + '</div>')
    if others:
        body.append(f'<div class="card"><div class="sec-head">{ICON["alert"]}<h2>Other open misses on the same {"card" if tid else "place"}</h2><span class="pill">{len(others)}</span></div>'
                    '<div class="tbl-wrap"><table class="cv-tbl"><tbody>' + "".join(
                        f'<tr><td><span class="chip cno">{E(("Check " if o["check_no"] < 100 else "") + v1.LABEL(o["check_no"]))}</span></td><td>{E(o["title"])}</td>'
                        f'<td class="small">whose miss: {E(o["owner"] or "")}</td><td class="r"><a class="btn sm ghost" href="/why?id={urllib.parse.quote(o["id"])}">Why?</a></td></tr>'
                        for o in others) + '</tbody></table></div></div>')
    body.append(f'<p class="mut small">Item id {E(mid)} · read only.</p>')
    return page("Why is this not done?", "".join(body), user, "home")

MENTION = re.compile(r"\(todoist-mention://[^)]*\)")

def _act_text(extra):
    try: x = json.loads(extra or "{}")
    except Exception: return ""
    bits = []
    if "last_due_date" in x or "due_date" in x: bits.append(f'due {(x.get("last_due_date") or "none")[:10]} → {(x.get("due_date") or "none")[:10]}')
    if "last_responsible_uid" in x or "responsible_uid" in x: bits.append("assignee changed")
    if x.get("content"): bits.append(f'“{str(x["content"])[:80]}”')
    if x.get("section_id"): bits.append("moved to another column")
    return "; ".join(bits)

def v1_csv(what="items"):
    """Today's checks as a spreadsheet file: every open item (default), or one line per check with what was read."""
    import csv, io
    d = v1_data(); v1 = d.v1
    ALL = {**v1.CHECKS, **v1.BP_CHECKS}
    buf = io.StringIO(); w = csv.writer(buf)
    if what == "summary":
        w.writerow(["Check", "Area", "The miss", "Whose miss", "Counted today", "Read today", "What was read"])
        for no, (area, miss, whose) in ALL.items():
            ch = d.checked.get(no, (None, ""))
            w.writerow([v1.LABEL(no), area, miss, whose, len(d.counted(no)) if no != 23 else "", ch[0] if ch[0] is not None else "", ch[1] or ""])
    else:
        w.writerow(["Check", "The miss", "Counted", "Platform", "Group or project", "Item", "Whose miss", "Since (IST)", "Detail", "Link"])
        for m in sorted(d.rows, key=lambda m: (m["check_no"], m["place"] or "", m["since"] or "")):
            kind = m.get("kind") or "miss"
            counted = ("yes" if kind == "miss" and not m.get("dup_of") else "no, same client already counted" if m.get("dup_of")
                       else {"cleanup": "no, old backlog", "info": "no, for the report", "ai_preview": "no, AI preview", "wrong": "no, marked as wrong"}.get(kind, "no"))
            since = coverage._t(m["since"])
            w.writerow([v1.LABEL(m["check_no"]), ALL.get(m["check_no"], ("", ""))[1], counted, PLAT.get(m["platform"], m["platform"]),
                        m["place"], m["title"], m["owner"], since.astimezone(IST).strftime("%Y-%m-%d %H:%M") if since else "",
                        m["detail"], m["link"] or ""])
    return "\ufeff" + buf.getvalue()

def team_data():
    """Per person, from Todoist only: open cards assigned to them that are overdue, due today, and the rest (22 Dec meeting)."""
    import v1
    con = db()
    users = {str(k): v for k, v in con.execute("SELECT id, name FROM td_users")}
    TIDY = {"chiragp": "Chirag Pandya", "oresanyatemi": "Temi Oresanya"}
    done = {r[0] for r in con.execute("SELECT id FROM td_sections WHERE lower(trim(name)) IN ('completed','complete','done')")}
    proj = dict(con.execute("SELECT id, name FROM td_projects"))
    today = datetime.now(IST).strftime("%Y-%m-%d")
    people = {}
    for r in con.execute("SELECT id, project_id, section_id, content, responsible_uid, due_date, deadline FROM td_items "
                         "WHERE checked=0 AND is_deleted=0 AND responsible_uid IS NOT NULL AND responsible_uid!=''"):
        if r["section_id"] in done: continue
        who = TIDY.get((users.get(str(r["responsible_uid"])) or "").lower(), users.get(str(r["responsible_uid"])) or str(r["responsible_uid"]))
        if str(r["responsible_uid"]) == v1.SHARED_UID: who = "Insight Fusion Analytics (shared login)"
        p = people.setdefault(who, {"overdue": [], "today": [], "later": [], "nodate": [], "projects": {}})
        due = (r["due_date"] or r["deadline"] or "")[:10]
        item = (r["content"] or "", proj.get(r["project_id"], ""), due, r["id"])
        p["projects"][item[1]] = p["projects"].get(item[1], 0) + 1
        (p["overdue"] if due and due < today else p["today"] if due == today else p["later"] if due else p["nodate"]).append(item)
    con.close()
    by_ = {}                    # tasks not done per person, the same people and numbers as the board grouped by person
    for m in set_persons(not_done_rows()): by_.setdefault(m["person"], []).append(m)
    misses = {("Insight Fusion Analytics (shared login)" if o == "Shared login" else o): nd_tasks(ms) for o, ms in by_.items()}
    for p in people.values():
        for k in ("overdue", "today", "later"): p[k].sort(key=lambda x: x[2])
    return today, people, misses

def team_text(only=None):
    today, people, misses = team_data()
    out = []
    for who, p in sorted(people.items(), key=lambda kv: (-len(kv[1]["overdue"]), kv[0])):
        if only and only.lower() not in who.lower(): continue
        out.append(f"{who}: {len(p['overdue'])} overdue, {len(p['today'])} due today, {len(p['later']) + len(p['nodate'])} later or no date. "
                   f"Tasks not done on the dashboard: {misses.get(who, 0)}")
        for lab, k in (("Overdue", "overdue"), ("Due today", "today")):
            for t, pr, due, _ in p[k][:25]:
                out.append(f"  {lab}: {t} ({pr}{', due ' + due if k == 'overdue' else ''})")
        out.append("")
    return f"IFA daily summary, {today}. From Todoist: cards assigned to each person, not done.\n\n" + "\n".join(out)

def team_page(user):
    today, people, misses = team_data()
    order = sorted(people.items(), key=lambda kv: (-len(kv[1]["overdue"]), kv[0]))
    td = datetime.strptime(today, "%Y-%m-%d").date()
    def initials(n):
        w = [x for x in re.sub(r"\(.*?\)", "", n).split() if x[:1].isalpha()]
        return ((w[0][0] + (w[1][0] if len(w) > 1 else "")) if w else "?").upper()
    def late(due):
        try: d_ = (td - datetime.strptime(due, "%Y-%m-%d").date()).days
        except Exception: return ""
        return f"{d_} day{'s' if d_ != 1 else ''} late" if d_ > 0 else "today" if d_ == 0 else f"in {-d_} day{'s' if d_ != -1 else ''}"
    def fmt(due):
        try: return datetime.strptime(due, "%Y-%m-%d").strftime("%d %b")
        except Exception: return "No date"
    tot = lambda k: sum(len(p[k]) for p in people.values())
    tmis = not_done_count()
    mx = max([len(p["overdue"]) + len(p["today"]) + len(p["later"]) + len(p["nodate"]) for p in people.values()] or [1])
    body = [f'<div class="head"><div><h1>Team today</h1><p>Each person\'s open Todoist cards, by who they are assigned to: overdue first, then due today '
            f'(the two views agreed on 22 Dec). Cards in a Completed column are left out. {E(datetime.strptime(today, "%Y-%m-%d").strftime("%d %b %Y"))}.</p></div>'
            f'<div class="tools"><a class="btn ghost" href="/team.pdf">{ICON["file"]}Team summary (PDF)</a></div></div>']
    body.append('<div class="grid g4">' + stat(len(people), "People with open cards", "from Todoist assignees")
                + stat(tot("overdue"), "Overdue cards", "highest priority", "late" if tot("overdue") else "ok")
                + stat(tot("today"), "Due today", "next priority")
                + stat(tmis, "Tasks not done", "everyone, as on the Not done page", href="/") + '</div>')
    # workload overview
    body.append(f'<div class="card tm-card"><div class="sec-head">{ICON["list"]}<h2>Workload</h2><span class="pill">{len(people)} people</span>'
                '<span class="tm-legend"><i class="l"></i>Overdue<i class="t"></i>Due today<i class="g"></i>Later or no date</span></div>'
                '<div class="tbl-wrap"><table class="tm-tbl"><thead><tr><th>Person</th><th style="width:30%">Open cards</th><th class="r">Overdue</th>'
                '<th class="r">Due today</th><th class="r">Later</th><th class="r">Not done</th><th class="hide-sm">Most cards in</th><th></th></tr></thead><tbody>')
    for i, (who, p) in enumerate(order):
        o, t_, l_ = len(p["overdue"]), len(p["today"]), len(p["later"]) + len(p["nodate"])
        allc = o + t_ + l_
        w = lambda n: f"{100 * n / mx:.1f}%"
        top = sorted(p["projects"].items(), key=lambda x: -x[1])[:2]
        body.append(f'<tr><td><a class="tm-who" href="#p{i}" onclick="tmo({i})"><span class="tm-av">{E(initials(who))}</span><span>{E(who)}</span></a></td>'
                    f'<td><div class="tm-bar" title="{o} overdue, {t_} due today, {l_} later"><span class="l" style="width:{w(o)}"></span>'
                    f'<span class="t" style="width:{w(t_)}"></span><span class="g" style="width:{w(l_)}"></span></div><div class="tm-bar-n">{allc} open</div></td>'
                    f'<td class="r num"><b class="{"tm-red" if o else "mut"}">{o}</b></td><td class="r num"><b class="{"tm-amber" if t_ else "mut"}">{t_}</b></td>'
                    f'<td class="r num mut">{l_}</td><td class="r num"><span class="chip info">{misses.get(who, 0)}</span></td>'
                    f'<td class="hide-sm"><div class="tm-top">' + "".join(f'<span class="cv-tag" title="{E(k or "No project")}">{E(k or "No project")} <b>{v}</b></span>' for k, v in top) + '</div></td>'
                    f'<td class="r"><a class="btn sm ghost" href="/team.pdf?p={urllib.parse.quote(who)}">PDF</a></td></tr>')
    body.append('</tbody></table></div></div>')
    # one section per person
    def table(items, cls):
        if not items: return ""
        rows_ = "".join(f'<tr><td><div class="tm-task">{E(t)}</div></td><td class="small mut">{E(pr or "No project")}</td>'
                        f'<td class="nowrap">{E(fmt(due))}</td><td class="nowrap"><span class="chip {cls}">{E(late(due) or "No date")}</span></td>'
                        f'<td class="r"><a class="iconlink" href="https://app.todoist.com/app/task/{E(i_)}" target="_blank" rel="noopener" title="Open in Todoist">{ICON["ext"]}</a></td></tr>'
                        for t, pr, due, i_ in items)
        return (f'<table class="tm-list"><thead><tr><th>Card</th><th>Project</th><th>Due</th><th></th><th></th></tr></thead><tbody>{rows_}</tbody></table>')
    for i, (who, p) in enumerate(order):
        o, t_, l_ = len(p["overdue"]), len(p["today"]), len(p["later"]) + len(p["nodate"])
        projs = "".join(f'<span class="cv-tag">{E(k or "No project")} <b>{v}</b></span>' for k, v in sorted(p["projects"].items(), key=lambda x: -x[1])[:10])
        later = p["later"] + p["nodate"]
        body.append(f'<details class="card tm-person" id="p{i}"><summary class="tm-head"><span class="tm-av big">{E(initials(who))}</span>'
                    f'<div class="tm-head-name"><b>{E(who)}</b><span class="mut small">{o + t_ + l_} open cards · {misses.get(who, 0)} not done on the dashboard</span></div>'
                    f'<span class="tm-pills"><span class="chip late">{o} overdue</span><span class="chip warn">{t_} due today</span><span class="chip grey">{l_} later</span></span>'
                    f'<span class="caret"></span></summary><div class="tm-body">'
                    f'<div class="tm-projs"><span class="mut small">Working on</span>{projs or "<span class=mut>nothing assigned</span>"}'
                    f'<a class="tm-txt" href="/team.pdf?p={urllib.parse.quote(who)}">{ICON["file"]}Download PDF</a></div>'
                    + (f'<div class="tm-sec"><h3><i class="tm-dot l"></i>Overdue <span>{o}</span></h3>{table(p["overdue"], "late")}</div>' if o else "")
                    + (f'<div class="tm-sec"><h3><i class="tm-dot t"></i>Due today <span>{t_}</span></h3>{table(p["today"], "warn")}</div>' if t_ else "")
                    + (f'<details class="tm-sec tm-later"><summary><h3><i class="tm-dot g"></i>Later or no date <span>{l_}</span></h3></summary>{table(later, "grey")}</details>' if l_ else "")
                    + ('<div class="empty">Nothing overdue or due today.</div>' if not o and not t_ else "")
                    + '</div></details>')
    body.append("<script>function tmo(i){const d=document.getElementById('p'+i);if(d)d.open=true}</script>")
    return page("Team today", "".join(body), user, "team")

def v1_report():
    d = v1_data(); v1 = d.v1
    now = datetime.now(timezone.utc).astimezone(IST)
    out = [f"IFA daily misses report, {now.strftime('%d %b %Y')} (read only)", ""]
    for h in d.health:
        out.append(f"SYSTEM FAULT (not a person's miss): {h['label']} feed silent for {h['ago']}")
    if d.health: out.append("")
    nd_ = not_done_rows(d)
    out.append(f"Not done today: {nd_tasks(nd_)} tasks with {len(nd_)} misses (same number as the dashboard and Todoist)"); out.append("")
    for no, (area, what, whose) in v1.CHECKS.items():
        items = d.counted(no)
        out.append(f"{v1.LABEL(no)}. {clean(what)} [{area}]: {len(items)}")
        for m in items[:30]:
            out.append(f"   - {clean(m['place'])}: {clean(m['title'])} (whose miss: {m['owner']})")
        if len(items) > 30: out.append(f"   … and {len(items) - 30} more on the dashboard")
    out += ["", "Monitoring Blueprint checks (plain rules):"]
    for no, (area, what, rl) in v1.BP_CHECKS.items():
        items = d.counted(no)
        if not items: continue
        out.append(f"{v1.LABEL(no)}. {what} [{area}]: {len(items)}")
        for m in items[:15]:
            out.append(f"   - {m['place']}: {m['title']} (whose miss: {m['owner']})")
    cl = nd_tasks([m for m in d.rows if m.get("kind") == "cleanup"])
    if cl: out += ["", f"Cleanup list (not counted, rule 55): {cl} old cards. https://monitoring.insightfusionanalytics.com/v1?c=cleanup"]
    out += ["", "Dashboard: https://monitoring.insightfusionanalytics.com/v1"]
    return "\n".join(out)

def checks_page(user, plat, res, q):
    con = db()
    rr = con.execute("SELECT at FROM runs WHERE source='rules'").fetchone()
    summ = {}
    for r in con.execute("SELECT platform, result, count(*) FROM check_log GROUP BY 1, 2"):
        summ.setdefault(r[0], {})[r[1]] = r[2]
    where, args = ["1=1"], []
    if plat != "all": where.append("platform=?"); args.append(plat)
    if res != "all": where.append("result=?"); args.append(res)
    if q: where.append("(place_name LIKE ? OR detail LIKE ?)"); args += [f"%{q}%", f"%{q}%"]
    rows = con.execute(f"SELECT * FROM check_log WHERE {' AND '.join(where)} ORDER BY CASE result WHEN 'not_done' THEN 0 WHEN 'review' THEN 1 "
                       f"WHEN 'at_risk' THEN 2 WHEN 'ok' THEN 3 WHEN 'done' THEN 4 ELSE 5 END, platform, place_name LIMIT 2000", args).fetchall()
    total = con.execute(f"SELECT count(*) FROM check_log WHERE {' AND '.join(where)}", args).fetchone()[0]
    get = cat_lookup(con)
    nd = not_done_count()
    con.close()
    tot = {k: sum(s.get(k, 0) for s in summ.values()) for k in ("done", "ok", "not_done", "review", "at_risk", "skipped")}
    out = ['<div class="head"><div><h1>Checks</h1><p>Every check the system ran on its last run '
           f'({coverage.ago(rr["at"]) if rr else "never"}) and its result, so any number can be traced back. '
           'Development only: hidden once approved.</p></div></div>']
    out.append('<div class="grid g4">')
    out.append(stat(f'{sum(tot.values()):,}', "Checks run", "one per chat or task, per check"))
    out.append(stat(f'{tot["done"] + tot["ok"]:,}', "Done or fine", "answered, completed or not due yet", "ok"))
    out.append(stat(f'{tot["not_done"]:,}', "Not done", "includes old backlog", "late"))
    out.append(stat(f'{tot["review"] + tot["at_risk"]:,}', "Review or at risk"))
    out.append('</div>')
    out.append(f'<div class="card"><div class="sec-head">{ICON["card"]}<h2>By platform</h2></div><div class="tbl-wrap"><table>'
               '<thead><tr><th>Platform</th><th class="r">Checked</th><th class="r">Done / fine</th><th class="r">Not done</th>'
               '<th class="r">Review</th><th class="r">At risk</th><th class="r">Skipped</th></tr></thead><tbody>')
    for p, pname in PLAT.items():
        s = summ.get(p, {}); n = sum(s.values())
        out.append(f'<tr><td><a href="/checks?p={p}"><b>{pname}</b></a></td><td class="r num">{n:,}</td><td class="r num">{s.get("done", 0) + s.get("ok", 0):,}</td>'
                   f'<td class="r num"><a href="/checks?p={p}&r=not_done">{s.get("not_done", 0):,}</a></td><td class="r num">{s.get("review", 0):,}</td>'
                   f'<td class="r num">{s.get("at_risk", 0):,}</td><td class="r num">{s.get("skipped", 0):,}</td></tr>')
    out.append('</tbody></table></div></div>')
    opt = lambda cur, vals: "".join(f'<option value="{k}"{" selected" if k == cur else ""}>{E(v)}</option>' for k, v in vals)
    out.append(f'<div class="card"><div class="sec-head">{ICON["list"]}<h2>Every check</h2><span class="pill">{total:,}</span>'
               f'<span class="hint">{"showing the first 2,000" if total > 2000 else ""}</span></div>'
               f'<form method="get" action="/checks" class="filters pad" style="padding-bottom:0">'
               f'<select name="p">{opt(plat, [("all", "All platforms")] + list(PLAT.items()))}</select>'
               f'<select name="r">{opt(res, [("all", "All results")] + [(k, v[1]) for k, v in RES.items()])}</select>'
               f'<input type="text" name="q" value="{E(q)}" placeholder="Search chat, task or text" style="max-width:280px">'
               f'<button class="btn sm">Show</button></form>'
               '<div class="tbl-wrap" style="margin-top:12px"><table><thead><tr><th>Platform</th><th>Category › project</th><th>Chat or task</th>'
               '<th>Check</th><th>Result</th><th class="hide-sm">Why</th></tr></thead><tbody>')
    for r in rows:
        cls, lab = RES.get(r["result"], ("grey", r["result"]))
        cat, proj = get(r["platform"], r["place_key"])
        out.append(f'<tr><td>{E(PLAT.get(r["platform"], r["platform"]))}</td><td class="small">{E(cat)}{"<br><span class=mut>" + E(proj) + "</span>" if proj else ""}</td>'
                   f'<td>{E(r["place_name"] or r["place_key"])}</td><td class="small mut">{E(r["check_name"])}</td>'
                   f'<td><span class="chip {cls}">{E(lab)}</span></td><td class="small mut hide-sm">{E(r["detail"])}</td></tr>')
    out.append('</tbody></table></div></div>')
    return page("Checks", "".join(out), user, "checks", {"not_done": nd})

def dev_rows(plat="all", no="all", res="all", cat="all", q=""):
    """24 Dec meeting: every individual check of the last run (check x place or card), done or not done, with the reason,
    and for a not-done line the item it made, whose miss and why. One function for the page and the Excel file."""
    import v1, blueprint
    con = db()
    getcat = v1_category(con)
    names = dict(con.execute("SELECT id, name FROM td_projects").fetchall())
    titles = dict(con.execute("SELECT id, content FROM td_items").fetchall())
    run_ = con.execute("SELECT at FROM runs WHERE source='v1'").fetchone()
    miss_by = {m["id"]: dict(m) for m in con.execute("SELECT id, owner, owner_why FROM v1_misses WHERE closed_at IS NULL")}
    rows = []
    ALL = {**v1.CHECKS, **v1.BP_CHECKS}
    for r in con.execute("SELECT platform, key, place, check_no, result, detail, item, miss_id, num, nth FROM v1_place_log ORDER BY platform, place, check_no"):
        place = r["place"] or ""
        cat_ = getcat({"platform": r["platform"], "place": place})
        item_title, why = (r["detail"] or "").split("|", 1) if r["item"] and "|" in (r["detail"] or "") else ("", r["detail"] or "")
        if r["item"] and not item_title: item_title = titles.get(r["item"], "")
        result = {"ok": "Done", "done": "Done (in Completed)", "not done": "Not done", "old": "Old backlog", "wrong flag": "Wrong flag (marked by a person)"}.get(r["result"], r["result"])
        m = miss_by.get(r["miss_id"]) if r["miss_id"] else None
        rows.append({"num": r["num"] or "", "nth": r["nth"] or 1, "platform": r["platform"], "plat_name": PLAT.get(r["platform"], r["platform"]), "category": cat_, "place": place,
                     "item": item_title, "item_id": r["item"] or "", "check_no": r["check_no"],
                     "check": ("Check " if r["check_no"] < 100 else "") + v1.LABEL(r["check_no"]) if r["check_no"] else "Completed",
                     "rid": (R := blueprint.rule(r["check_no"], cat_))["id"] if r["check_no"] else "", "rurl": R["url"] if r["check_no"] else "", "rtext": R["text"] if r["check_no"] else "", "rnote": R["note"] if r["check_no"] else "",
                     "rule": clean((ALL.get(r["check_no"]) or ("", "Card in a Completed column: no checks needed"))[1]),
                     "result": result, "raw": r["result"], "why": why,
                     "owner": (m or {}).get("owner") or "", "owner_why": (m or {}).get("owner_why") or "", "miss_id": (m or {}).get("id") or "",
                     "link": f"https://app.todoist.com/app/task/{r['item']}" if r["item"] else ""})
    con.close()
    import numbering
    for x in rows: x["cid"] = numbering.check_id(x["num"], x["rid"], x["nth"]) if x["rid"] else x["num"]
    ql = q.lower()
    sel = [x for x in rows if (plat == "all" or x["platform"] == plat) and (no == "all" or str(x["check_no"]) == no)
           and (res == "all" or (res == "done" and x["raw"] in ("ok", "done")) or x["raw"] == res)
           and (cat == "all" or x["category"] == cat)
           and (not ql or ql in (x["place"] + " " + x["item"] + " " + x["why"] + " " + x["owner"] + " " + x["check"] + " " + x["cid"]).lower())]
    return rows, sel, (run_[0] if run_ else None)

def devchecks_page(user, plat, no, res, cat, q):
    import v1
    rows, sel, at = dev_rows(plat, no, res, cat, q)
    qs = urllib.parse.urlencode({"p": plat, "c": no, "r": res, "cat": cat, "q": q})
    n_done = sum(1 for x in rows if x["raw"] in ("ok", "done")); n_nd = sum(1 for x in rows if x["raw"] == "not done")
    n_old = sum(1 for x in rows if x["raw"] == "old")
    when = coverage._t(at).astimezone(IST).strftime("%d %b %Y, %H:%M IST") if at and coverage._t(at) else "never"
    out = [f'<div class="head"><div><h1>Developer checks</h1><p>Every individual check of the last run ({E(when)}): each check on each chat, '
           f'room, CRM card and Todoist card, done or not done, with the reason. For auditing and for finding a wrong result.</p></div>'
           f'<div class="tools"><a class="btn" href="/checks.xlsx?{qs}">{ICON["file"]}Download Excel</a>'
           f'<a class="btn ghost" href="/checks.xlsx">{ICON["file"]}Excel: everything</a></div></div>']
    out.append('<div class="grid g4">' + stat(f"{len(rows):,}", "Checks run", "one line per check per place or card")
               + stat(f"{n_done:,}", "Done", "the rule was met", "ok")
               + stat(f"{n_nd:,}", "Misses", f"{sum(1 for x in rows if x['raw'] == 'not done' and x['platform'] in PLAT):,} of them are in the {nd_tasks(not_done_rows(v1_data()))} tasks of the Not done page and Todoist, "
                      f"the rest team and monitor items", "late" if n_nd else "")
               + stat(f"{n_old:,}", "Old backlog misses", f"in the {nd_tasks([m for m in v1_data().rows if m.get('kind') == 'cleanup'])} old tasks shown on the Not done page and Todoist; not counted") + '</div>')
    # by check
    by = {}
    for x in rows: by.setdefault(x["check_no"], [x["check"], x["rule"], 0, 0, 0])
    for x in rows:
        b = by[x["check_no"]]; b[2 if x["raw"] in ("ok", "done") else 3 if x["raw"] == "not done" else 4] += 1
    trs = "".join(f'<tr class="ck-row" onclick="location.href=\'/checks?c={k}\'"><td><span class="ck-no">{E(b[0])}</span></td><td>{E(b[1])}</td>'
                  f'<td class="r num">{b[2] + b[3] + b[4]}</td><td class="r num" style="color:var(--ok)">{b[2]}</td>'
                  f'<td class="r num"><b class="{"tm-red" if b[3] else "mut"}">{b[3]}</b></td><td class="r num mut">{b[4]}</td></tr>'
                  for k, b in sorted(by.items()))
    out.append(f'<details class="card ck-card" {"open" if no == "all" and not q else ""}><summary class="sec-head"><span class="ck-caret"></span><h2>By check</h2>'
               f'<span class="pill">{len(by)}</span><span class="hint">click a check to see its lines</span></summary>'
               '<div class="tbl-wrap"><table class="cv-tbl ck-tbl"><thead><tr><th style="width:80px">Check</th><th>The rule</th><th class="r" style="width:80px">Run</th>'
               f'<th class="r" style="width:80px">Done</th><th class="r" style="width:90px">Not done</th><th class="r" style="width:90px">Old</th></tr></thead><tbody>{trs}</tbody></table></div></details>')
    opt = lambda cur, vals: "".join(f'<option value="{E(str(k))}"{" selected" if str(k) == str(cur) else ""}>{E(v)}</option>' for k, v in vals)
    cats = sorted({x["category"] for x in rows})
    out.append(f'<div class="card cv-places"><div class="sec-head">{ICON["list"]}<h2>Every check</h2><span class="pill">{len(sel):,}</span>'
               f'<span class="hint">{"showing the first 3,000; the Excel file has all" if len(sel) > 3000 else "of the last run"}</span></div>'
               f'<form method="get" action="/checks" class="cv-bar dv-form">'
               f'<select name="p">{opt(plat, [("all", "All platforms")] + list(PLAT.items()))}</select>'
               f'<select name="cat">{opt(cat, [("all", "All categories")] + [(c_, c_) for c_ in cats])}</select>'
               f'<select name="c">{opt(no, [("all", "All checks")] + [(k, f"{b[0]}: {b[1][:50]}") for k, b in sorted(by.items())])}</select>'
               f'<select name="r">{opt(res, [("all", "All results"), ("done", "Done"), ("not done", "Not done"), ("old", "Old backlog")])}</select>'
               f'<input type="search" name="q" value="{E(q)}" placeholder="Search a check ID (W002-PM-WA-07), place, card, reason or person">'
               f'<button class="btn sm">Show</button><a class="btn sm ghost" href="/checks">Clear</a></form>'
               '<div class="tbl-wrap"><table class="cv-tbl dv-tbl"><thead><tr><th>Platform</th><th>Group, project or client</th><th>Check</th><th>Result</th>'
               '<th>Why</th><th>Whose miss</th><th></th></tr></thead><tbody>')
    chip = {"ok": "ok", "done": "ok", "not done": "late", "old": "grey"}
    for x in sel[:3000]:
        out.append(f'<tr><td class="nowrap">{E(x["plat_name"])}<div class="cv-sub">{E(x["category"])}</div></td>'
                   f'<td><div class="cv-name" style="font-weight:500">{E(x["place"])}</div>' + (f'<div class="cv-sub" style="max-width:320px">{E(x["item"])}</div>' if x["item"] else "") + '</td>'
                   f'<td class="nowrap"><span class="ck-no">{E(x["cid"])}</span><div class="cv-sub">{E(x["check"])}</div></td><td class="nowrap"><span class="chip {chip.get(x["raw"], "grey")}">{E(x["result"])}</span></td>'
                   f'<td class="small mut">{E(x["why"][:300])}</td><td class="small">{E(x["owner"])}</td>'
                   f'<td class="r nowrap">' + (f'<a class="btn sm ghost why" href="/why?id={urllib.parse.quote(x["miss_id"])}">Why?</a>' if x["miss_id"] else "") + '</td></tr>')
    if not sel: out.append('<tr><td colspan="7"><div class="empty">No checks match.</div></td></tr>')
    out.append('</tbody></table></div></div><p class="mut small">The older rule log (before the V1 checks) is still at <a href="/checks?src=rules">/checks?src=rules</a>.</p>')
    return page("Developer checks", "".join(out), user, "checks")

TEAM_NAMES = ["Mohanapriya Balachandran", "Sambhavi Sabesan", "Anmol Pathak", "Ajinkya Dhumal", "Chirag Pandya", "Temi Oresanya"]

def wrong_page(user, role, note=""):
    """28 Dec: every flag a person marked as wrong, with who and why, and a way back. Nothing disappears without a trace."""
    import commands
    con = db(); commands.setup(con); con.commit()
    rows = [dict(r) for r in con.execute("SELECT w.*, m.closed_at, m.kind AS now_ FROM v1_wrong w LEFT JOIN v1_misses m ON m.id=w.miss_id ORDER BY w.at DESC")]
    hist = [dict(r) for r in con.execute("SELECT * FROM cmd_log ORDER BY id DESC LIMIT 60")]; con.close()
    opts = '<option value="">Your name</option>' + "".join(f"<option>{E(n)}</option>" for n in TEAM_NAMES)
    f = lambda t_: coverage._t(t_.replace(" ", "T") + "Z").astimezone(IST).strftime("%d %b, %H:%M")
    live = [r for r in rows if not r["undone_at"]]
    out = [f'<div class="head"><div><h1>Wrong flags</h1><p>Flags a person marked as wrong. They are not counted on the dashboard or on Todoist. If a different problem is found on the same place, it counts again.</p></div></div>']
    if note: out.append(f'<div class="ck-info">{ICON["alert"]}<div>{E(note)}</div></div>')
    out.append(f'<section class="card wr-c"><h2 class="wr-h">Marked as wrong <span class="count">{len(live)}</span></h2>')
    if live:
        out.append('<div class="cv-scroll"><table class="cv-tbl"><thead><tr><th>Check</th><th>The flag</th><th>Reason</th><th>Marked by</th><th></th></tr></thead><tbody>' + "".join(
            f'<tr><td class="nowrap"><b>{E(r["cid"])}</b></td><td>{E(r["title"])}<div class="cv-sub">{E(r["place"])}</div></td><td>{E(r["reason"])}</td><td>{E(r["who"])}<div class="cv-sub">{f(r["at"])}, {E(r["via"])}</div></td>'
            f'<td>' + (f'<form method="post" action="/wrong" class="wr-f"><input type="hidden" name="undo" value="{E(r["miss_id"])}"><select name="by" required aria-label="Your name">{opts}</select><button class="btn sm ghost">Count it again</button></form>' if r["now_"] == "wrong" and not r["closed_at"] else '<span class="mut small">no longer found</span>') + '</td></tr>' for r in live) + '</tbody></table></div>')
    else: out.append('<p class="mut">None. On a card, press “Wrong flag” next to a miss, or send it to the Telegram bot.</p>')
    out.append('</section><section class="card wr-c"><h2 class="wr-h">Changes made from Telegram</h2>')
    out.append('<div class="cv-scroll"><table class="cv-tbl"><thead><tr><th>When</th><th>Who</th><th>What</th></tr></thead><tbody>' + "".join(
        f'<tr><td class="nowrap">{f(h["at"])}</td><td class="nowrap">{E(h["who"])}</td><td>{E(html.unescape(re.sub(r"<[^>]+>", "", h["what"])))}{" <span class=mut>(taken back)</span>" if h["undone_at"] else ""}</td></tr>' for h in hist) + '</tbody></table></div>' if hist else '<p class="mut">None yet.</p>')
    return page("Wrong flags", "".join(out) + "</section>", user, "wrong")

def number_rows(rows):
    """Every numbered group, client, room and task, with what is checked on it."""
    import numbering
    con = db(); by = {}
    info = {(r["platform"], r["key"]): dict(r) for r in con.execute("SELECT platform, key, name, category, label FROM places")}
    titles = dict(con.execute("SELECT id, content FROM td_items").fetchall())
    plat = {v: k for k, v in numbering.KIND.items()}
    nums = con.execute("SELECT kind, no, key, name FROM numbers").fetchall(); con.close()
    for x in rows: by.setdefault(x["num"], []).append(x)
    out, order = [], "WGUCPTM"
    for kind, no, key, name in sorted(nums, key=lambda r: (order.index(r[0]), r[1])):
        num = numbering.show(kind, no); xs = [x for x in by.get(num, []) if x["rid"]]; p = info.get((plat.get(kind), key), {})
        res = [x["raw"] for x in xs]; any_ = (by.get(num) or [{}])[0]
        out.append([num, numbering.NAME[kind], numbering.tidy(p.get("name") or titles.get(key) or name or any_.get("item") or any_.get("place")) or "(card deleted in Todoist)", p.get("category") or any_.get("category") or "", p.get("label") or "",
                    "Yes" if xs else "Completed" if by.get(num) else "No", len(xs), sum(r in ("ok", "done") for r in res), res.count("not done"), res.count("old"), ", ".join(sorted({x["rid"] for x in xs}))])
    return out

def all_numbers():
    """{(platform, key): "W003"} for every numbered group, room and project."""
    import numbering
    con = db(); back = {v: k for k, v in numbering.KIND.items()}
    try: out = {(back[r[0]], r[1]): numbering.show(r[0], r[2]) for r in con.execute("SELECT kind, key, no FROM numbers") if r[0] in back}
    except Exception: out = {}
    con.close()
    return out

def numb_tag(n): return f'<b class="numb">{E(n)}</b> ' if n else ""

def rule_rows():
    """Every rule, one per row: the 43 of the new blueprint, then the old-blueprint ones that still run."""
    import v1, blueprint as B
    new, old = B.cards(); d = v1_data(); back = {}
    for no, ids in B.CHECK.items():
        for i in ids: back.setdefault(i, []).append(no)
    getcat_ = {}
    for m in not_done_rows(d): getcat_[rid(m)["id"]] = getcat_.get(rid(m)["id"], 0) + 1
    out = []
    for i in B.CARD:
        c = new.get(i, {}); nos = [n for n in back[i] if n in v1.CHECKS]
        why = "" if nos else next((v1.NOT_LIVE[n] for n in back[i] if n in v1.NOT_LIVE), "Not running yet.")
        out.append([i, c.get("section") or B.SECTION[i[:2]], c.get("source") or B.SRC[i[3:5]], c.get("text", ""), c.get("limit", ""), "Running" if nos else "Not running", why,
                    ", ".join("Extra %d" % (n - 900) if n > 900 else str(n) for n in back[i]), getcat_.get(i, 0), c.get("url", "")])
    for no, v in v1.BP_CHECKS.items():
        c = old.get(no - 1000, {})
        out.append([f"BP {no - 1000}", c.get("section", ""), c.get("source", ""), clean(v[1]), c.get("limit", ""), "Running", "From the old blueprint; not in the new one yet.", "", getcat_.get(f"BP {no - 1000}", 0), c.get("url", "")])
    return out

def devchecks_xlsx(plat, no, res, cat, q):
    import io
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    rows, sel, at = dev_rows(plat, no, res, cat, q)
    wb = Workbook(); s1 = wb.active; s1.title = "All rules"; s2 = wb.create_sheet("Groups and places"); ws = wb.create_sheet("Every check")
    s2.append(["Number", "Type", "Name", "Category", "Label", "Checked now", "Checks run", "Done", "Not done", "Old backlog", "Rules checked on it"])
    for r_ in number_rows(rows): s2.append(r_)
    s1.append(["Rule ID", "Blueprint section", "Where to look", "The rule", "Time limit", "Status", "Note", "Check in V1 sheet", "Misses now", "Rule in Todoist"])
    for r_ in rule_rows(): s1.append(r_)
    ws.append(["Check ID", "Number", "Rule ID", "Run at (IST)", "Platform", "Category", "Group, project or client", "Todoist card", "The rule", "Result", "Why", "Whose miss", "Why that person",
               "Check in V1 sheet", "Rule note", "Rule in Todoist", "Card link", "Why page"])
    when = coverage._t(at).astimezone(IST).strftime("%Y-%m-%d %H:%M") if at and coverage._t(at) else ""
    for x in sel:
        ws.append([x["cid"], x["num"], x["rid"] or "completed", when, x["plat_name"], x["category"], x["place"], x["item"], x["rtext"] or x["rule"], x["result"], x["why"], x["owner"], x["owner_why"],
                   x["check"].replace("Check ", "") if x["check_no"] and x["check_no"] < 1000 else "", x["rnote"], x["rurl"], x["link"],
                   f"https://monitoring.insightfusionanalytics.com/why?id={x['miss_id']}" if x["miss_id"] else ""])
    bold, fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="4F35C9")
    red = PatternFill("solid", fgColor="FDECEC"); green = PatternFill("solid", fgColor="EAF7EE")
    for sh, widths in ((s1, [11, 20, 28, 72, 26, 13, 52, 12, 11, 48]), (s2, [10, 26, 60, 22, 18, 13, 12, 9, 10, 12, 70]), (ws, [24, 10, 12, 16, 11, 18, 40, 44, 60, 14, 60, 22, 50, 12, 40, 44, 44, 44])):
        for c_ in sh[1]: c_.font, c_.fill = bold, fill
        for i, w in enumerate(widths): sh.column_dimensions[chr(65 + i)].width = w
        sh.freeze_panes = "B2"; sh.auto_filter.ref = sh.dimensions
    for r_ in s1.iter_rows(min_row=2): r_[5].fill = green if r_[5].value == "Running" else red
    for r_ in ws.iter_rows(min_row=2):
        if r_[9].value == "Not done": r_[9].fill = red
        elif (r_[9].value or "").startswith("Done"): r_[9].fill = green
    for sh in (s1, s2, ws):
        for r_ in sh.iter_rows(min_row=2):
            for c_ in r_:
                if isinstance(c_.value, str) and c_.value[:1] in "=+@": c_.data_type = "s"       # a card title is text, never a formula
    buf = io.BytesIO(); wb.save(buf)
    return buf.getvalue()

CAT_CLS = {"Project Management": "c1", "Sales": "c2", "Hiring": "c3", "Hackathon": "c4", "Product Development": "c5",
           "Management Tasks": "c6", "Finance & Legal": "c7", "Rest": "c8", "Unsorted": "c0"}

def coverage_page(user, role, tab):
    s = coverage.summary(); numb = all_numbers()
    con2 = db()
    catmap = {(x[0], x[1]): (x[2], x[3], x[4], x[5]) for x in con2.execute("SELECT platform, key, category, project, cat_reason, cat_by FROM places")}
    nd = not_done_count()
    con2.close()
    t, rows = s["tot"], s["rows"]
    upd = s["now"].astimezone(IST).strftime("%d %b, %H:%M")
    out = [f'<div class="head"><div><h1>What we read</h1><p>Every platform, group, chat and project the system reads, its category and its health. '
           f'Updated {upd} IST.</p></div></div>']
    out.append('<div class="grid g4">')
    out.append(stat(f'{t["sources_ok"]} of {t["sources"]}', "Sources sending data", "WhatsApp, Telegram, Todoist, Upwork", "ok" if t["sources_ok"] == t["sources"] else "late"))
    out.append(stat(f'{t["expected_ok"]} of {t["expected"]}', "Checklist places covered", f'{t["checks_covered"]} of {t["checks"]} checks'))
    out.append(stat(t["reading"], "Places being read", f'{t["active"]} active in the last 14 days'))
    out.append(stat(t["decide"] + t["bad"], "Need attention", "not read, or not sorted", "late" if t["decide"] + t["bad"] else "ok", "/coverage?tab=decide"))
    out.append('</div>')
    probs = [(h["label"], h["why"]) for h in s["health"] if not h["ok"]]
    probs += [(e["name"], e["text"]) for e in s["expected"] if e["state"] == "bad"]
    probs += [(f'{r["name"]} ({r["platform"].title()})', r["status_text"]) for r in rows if r["status"] == "bad"]
    if probs:
        out.append(f'<div class="cv-alert">{ICON["alert"]}<div><b>Not being read right now</b>'
                   + "".join(f'<div class="cv-alert-row"><span>{E(a_)}</span><span class="mut">{E(b_)}</span></div>' for a_, b_ in probs) + '</div></div>')
    # sources and checklist side by side
    out.append('<div class="cv-two">')
    out.append(f'<div class="card"><div class="sec-head">{ICON["home"]}<h2>Sources</h2><span class="hint">what each feed last sent</span></div><div class="cv-src">')
    for h in s["health"]:
        n = s["counts"][h["platform"]]
        unit = "open tasks" if h["platform"] == "todoist" else "messages"
        out.append(f'<div class="cv-src-tile {"ok" if h["ok"] else "bad"}"><div class="cv-src-top"><span class="cv-ico">{ICON[PICON.get(h["platform"], "file")]}</span>'
                   f'<b>{E(h["label"])}</b><span class="chip {"ok" if h["ok"] else "late"}"><i class="cv-dot"></i>{"Receiving" if h["ok"] else "Problem"}</span></div>'
                   f'<div class="cv-src-num">{n:,} <span>{unit}</span></div><div class="cv-src-meta">Last data {E(h["ago"])}</div>'
                   f'<div class="cv-src-why" title="{E(h["why"] or h["detail"])}">{E(h["why"] or h["detail"])}</div></div>')
    out.append('</div></div>')
    exp = [e for e in s["expected"]]
    live = [e for e in exp if e["state"] != "off"]
    okn = sum(e["state"] == "ok" for e in live)
    pct = int(100 * okn / len(live)) if live else 0
    stc = {"ok": "ok", "bad": "late", "decide": "warn", "off": "grey"}
    out.append(f'<div class="card"><div class="sec-head">{ICON["card"]}<h2>Checklist places</h2><span class="pill">{okn} of {len(live)}</span>'
               f'<span class="hint">phase 1</span></div><div class="cv-prog"><div style="width:{pct}%"></div></div><div class="cv-exp">')
    for e in sorted(exp, key=lambda e: {"bad": 0, "decide": 1, "ok": 2, "off": 3}[e["state"]]):
        found = e["found"]
        body = ("".join(f'<span class="cv-tag">{E(x)}</span>' for x in found) if found else '<span class="mut">Nothing found</span>')
        out.append(f'<details class="cv-exp-row"><summary><span class="cv-exp-name">{E(e["name"])}</span>'
                   f'<span class="cv-exp-n" title="checks">{e["checks"]} checks</span>'
                   f'<span class="chip {stc.get(e["state"], "grey")}">{E(e["text"])}</span><span class="caret"></span></summary>'
                   f'<div class="cv-tags">{body}</div></details>')
    out.append('</div></div></div>')
    # every place
    tabs = [("all", "All"), ("bad", "Not read"), ("decide", "Needs a decision"), ("unsorted_cat", "No category"), ("whatsapp", "WhatsApp"),
            ("telegram", "Telegram"), ("todoist", "Todoist"), ("upwork", "Upwork"), ("off", "Left out")]
    pick = {"unsorted_cat": lambda r: r["status"] != "off" and catmap.get((r["platform"], r["key"]), ("Unsorted",))[0] == "Unsorted",
            "all": lambda r: r["status"] != "off", "decide": lambda r: r["status"] == "decide", "bad": lambda r: r["status"] == "bad",
            "off": lambda r: r["status"] == "off"}
    fn = lambda k: pick.get(k, lambda r, k=k: r["platform"] == k)
    sel = [r for r in rows if fn(tab)(r)]
    order = {"bad": 0, "decide": 1, "ok": 2, "quiet": 3, "off": 4}
    grp = {"bad": "Not being read", "decide": "Needs a decision", "ok": "Reading", "quiet": "Inactive (listed, not checked)", "off": "Left out"}
    sel.sort(key=lambda r: (order[r["status"]], r["platform"], -(coverage._t(r["last"]).timestamp() if coverage._t(r["last"]) else 0)))
    chip = {"ok": "ok", "quiet": "grey", "decide": "warn", "bad": "late", "off": "grey"}
    out.append(f'<div class="card cv-places"><div class="sec-head">{ICON["eye"]}<h2>Every place</h2><span class="pill">{len(sel)}</span>'
               '<span class="hint">open a row to change its category, project or type</span></div>')
    out.append('<div class="cv-bar"><div class="cv-seg">' + "".join(
        f'<a class="{"on" if k == tab else ""}" href="/coverage?tab={k}">{E(v)}<span>{sum(1 for r in rows if fn(k)(r))}</span></a>' for k, v in tabs)
        + '</div><input id="cvq" type="search" placeholder="Search place, category or project" oninput="cvf(this.value)"></div>')
    out.append('<div class="tbl-wrap"><table class="cv-tbl"><thead><tr><th>Place</th><th>Platform</th><th>Category › project</th>'
               '<th>Type</th><th>Status</th><th class="hide-sm">Last activity</th><th class="r hide-sm">Saved</th>'
               + ('<th></th>' if role == "admin" else '') + '</tr></thead><tbody>')
    ncol = 8 if role == "admin" else 7
    cur_g = None
    for i, r in enumerate(sel[:600]):
        if r["status"] != cur_g:
            cur_g = r["status"]
            gn = sum(1 for x in sel if x["status"] == cur_g)
            out.append(f'<tr class="cv-grp"><td colspan="{ncol}"><div class="cv-grp-in"><span class="chip {chip[cur_g]}"><i class="cv-dot"></i>{E(grp[cur_g])}</span>'
                       f'<span class="mut small">{gn} {"place" if gn == 1 else "places"}</span></div></td></tr>')
        kinds = coverage.KINDS[r["platform"]]
        cat, proj, why, by = catmap.get((r["platform"], r["key"]), ("Unsorted", "", "", ""))
        tname = dict(kinds).get(r["kind"], "")
        if r["platform"] == "todoist":
            saved = f'{r["open_tasks"] or 0} open tasks'
        elif r["n_all"] is None:
            saved = "–"
        else:
            saved = f'{r["n_all"]:,}' + (f' <span class="mut">· {r["n_today"]} today</span>' if r["n_today"] else "")
        sub = ""
        if r["platform"] == "whatsapp" and not r["info"].get("is_group", True): sub = "Direct chat"
        if r["platform"] == "upwork" and r["info"].get("topic"): sub = r["info"]["topic"][:90]
        if why or by == "admin": sub = (sub + " · " if sub else "") + ("set by admin" if by == "admin" else why)
        catc = (f'<span class="cv-cat {CAT_CLS.get(cat, "c8")}">{E(cat or "Unsorted")}</span>'
                + (f'<div class="cv-proj">{E(proj)}</div>' if proj else ""))
        edit = ""
        if role == "admin" and r["kind"] != "archived":
            edit = f'<td class="r"><button type="button" class="btn sm ghost" onclick="cve({i})">Edit</button></td>'
        out.append(f'<tr class="cv-row" data-i="{i}"><td><div class="cv-name">{numb_tag(numb.get((r["platform"], r["key"])))}{E(r["name"] or r["key"])}'
                   f'{" <span class=\"chip info\">New</span>" if r["new"] else ""}</div>'
                   + (f'<div class="cv-sub">{E(sub)}</div>' if sub else "") + '</td>'
                   f'<td><span class="cv-plat">{ICON[PICON.get(r["platform"], "file")]}{E(PLAT.get(r["platform"], r["platform"]))}</span></td>'
                   f'<td>{catc}</td><td>{E(tname) if tname else "<span class=mut>Not set</span>"}</td>'
                   f'<td><span class="chip {chip[r["status"]]}" title="{E(r["status_text"])}"><i class="cv-dot"></i>{E(short_status(r))}</span></td>'
                   f'<td class="small mut hide-sm">{E(r["last_ago"])}</td><td class="r num small hide-sm">{saved}</td>{edit}</tr>')
        if edit:
            cur = r["kind"] if any(r["kind"] == k for k, _ in kinds) else ""
            topts = ('<option value="">Choose…</option>' if not cur else "") + "".join(
                f'<option value="{k}"{" selected" if k == cur else ""}>{E(v)}</option>' for k, v in kinds)
            copts = "".join(f'<option{" selected" if c == cat else ""}>{E(c)}</option>' for c in categorize.CATEGORIES)
            hid = (f'<input type="hidden" name="platform" value="{E(r["platform"])}"><input type="hidden" name="key" value="{E(r["key"])}">'
                   f'<input type="hidden" name="tab" value="{E(tab)}">')
            out.append(f'<tr class="cv-edit" id="cve{i}" hidden><td colspan="{ncol}"><div class="cv-edit-box">'
                       f'<div class="cv-edit-why">{E(r["status_text"])}</div>'
                       f'<form method="post" action="/place_cat" class="cv-form">{hid}<label>Category<select name="category">{copts}</select></label>'
                       f'<label>Project<input type="text" name="project" value="{E(proj or "")}" placeholder="Project name"></label>'
                       f'<button class="btn sm">Save category</button></form>'
                       f'<form method="post" action="/place" class="cv-form">{hid}<label>Type<select name="kind">{topts}</select></label>'
                       f'<button class="btn sm ghost">Save type</button></form></div></td></tr>')
    if len(sel) > 600:
        out.append(f'<tr><td colspan="{ncol}" class="mut">and {len(sel) - 600} more: narrow with the tabs above</td></tr>')
    if not sel:
        out.append(f'<tr><td colspan="{ncol}"><div class="empty">Nothing here.</div></td></tr>')
    out.append('</tbody></table></div></div><p class="mut small" style="margin-top:14px">Inactive places are listed but not checked. '
               '“Not IFA work” places are left out on purpose. Every change is logged.</p>')
    out.append("<script>function cve(i){const e=document.getElementById('cve'+i);e.hidden=!e.hidden;"
               "document.querySelector('.cv-row[data-i=\"'+i+'\"]').classList.toggle('open',!e.hidden)}\n"
               "function cvf(q){q=q.trim().toLowerCase();document.querySelectorAll('.cv-row').forEach(r=>{const h=!q||r.textContent.toLowerCase().includes(q);"
               "r.style.display=h?'':'none';const e=document.getElementById('cve'+r.dataset.i);if(e&&!h)e.hidden=true});"
               "document.querySelectorAll('.cv-grp').forEach(g=>g.style.display=q?'none':'')}</script>")
    return page("What we read", "".join(out), user, "coverage", {"not_done": nd})

def short_status(r):
    t_ = r["status_text"]
    if t_.startswith("Needs a label"): return "Needs a label"
    if t_.startswith("Labelled, not watched"): return "Not watched"
    if t_.startswith("Inactive"): return "Inactive"
    if t_.startswith("Reading,"): return "Reading"
    return t_ if len(t_) <= 28 else t_[:27] + "…"

# ---------- server ----------
class H(BaseHTTPRequestHandler):
    server_version = "ifa-monitoring"

    def send(self, code, body, ctype="text/html; charset=utf-8", headers=None):
        b = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(b)))
        self.send_header("X-Frame-Options", "DENY"); self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        if "Cache-Control" not in (headers or {}): self.send_header("Cache-Control", "no-store")
        self.send_header("X-Robots-Tag", "noindex, nofollow")
        for k, v in (headers or {}).items(): self.send_header(k, v)
        self.end_headers(); self.wfile.write(b)

    def redirect(self, to, cookie=None):
        h = {"Location": to}
        if cookie is not None: h["Set-Cookie"] = cookie
        self.send(303, "", headers=h)

    def cookie(self, val, days=SESSION_DAYS):
        return (f"ifa_s={val}; Path=/; HttpOnly; SameSite=Strict; Max-Age={days * 86400}" + ("; Secure" if COOKIE_SECURE else ""))

    def user(self):
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == "ifa_s":
                u = read_session(v)
                if u:
                    con = db(); r = con.execute("SELECT role FROM users WHERE username=?", (u,)).fetchone(); con.close()
                    if r: return u, r["role"]
        if OPEN_ACCESS:
            return "open access", "admin"
        return None, None

    def form(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 100_000: return {}
        return {k: v[0] for k, v in urllib.parse.parse_qs(self.rfile.read(n).decode()).items()}

    def same_origin(self):
        o = self.headers.get("Origin")
        return o is None or o in (f"https://{HOST}", f"http://{self.headers.get('Host')}")

    def do_GET(self):
        url = urllib.parse.urlparse(self.path); q = dict(urllib.parse.parse_qsl(url.query))
        if url.path == "/static/style.css":
            return self.send(200, open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "style.css"), "rb").read(),
                             "text/css; charset=utf-8", {"Cache-Control": "public, max-age=3600"})
        if url.path == "/static/board.js":
            return self.send(200, open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "board.js"), "rb").read(),
                             "text/javascript; charset=utf-8", {"Cache-Control": "public, max-age=3600"})
        if url.path in ("/favicon.ico", "/favicon.svg"):
            return self.send(200, FAVICON, "image/svg+xml", {"Cache-Control": "public, max-age=86400"})
        if url.path == "/robots.txt":
            return self.send(200, "User-agent: *\nDisallow: /\n", "text/plain")
        if url.path == "/login":
            return self.redirect("/") if OPEN_ACCESS else self.send(200, login_page())
        if url.path == "/logout":
            return self.redirect("/login", self.cookie("", 0))
        if url.path == "/setup":
            con = db(); r = con.execute("SELECT * FROM invites WHERE token_hash=? AND expires_at>?",
                                        (hashlib.sha256(q.get("t", "").encode()).hexdigest(), now_iso())).fetchone(); con.close()
            return self.send(200, setup_page(q["t"], r["username"])) if r else self.send(400, page("Link expired", "<p>This link has expired or was already used. Ask for a new one.</p>"))
        u, role = self.user()
        if not u:
            return self.redirect("/login")
        REQ.role = role
        if url.path == "/why":
            if role != "admin": return self.send(403, page("Admins only", "<p>The trail behind each item is for admins.</p>", u))
            return self.send(200, why_page(u, q.get("id", "")[:200]))
        if url.path == "/card":
            if role != "admin": return self.send(403, "")
            return self.send(200, card_trail(q.get("id", "")[:200]))
        if url.path == "/":
            view = q.get("view") or ("" if "tab" in q or "cat" in q else "board" if "nd_view=board" in (self.headers.get("Cookie") or "") else "")
            if view == "board": return self.send(200, not_done_board(u, role))
            return self.send(200, misses_page(u, role, q.get("tab", "all"), q.get("cat", "all")))
        if url.path == "/v1":
            return self.send(200, v1_page(u, q.get("c", "all")[:12]))
        if url.path == "/sort":
            return self.send(200, sort_page(u, role, q.get("tab", "whatsapp")[:20]))
        if url.path == "/group":
            return self.send(200, group_page(u, q.get("p", ""), q.get("k", ""), q.get("name", "")))
        if url.path == "/v1/checks.csv":
            what = "summary" if q.get("what") == "summary" else "items"
            day = datetime.now(IST).strftime("%Y-%m-%d")
            return self.send(200, v1_csv(what), "text/csv; charset=utf-8",
                             {"Content-Disposition": f'attachment; filename="ifa-checks-{what}-{day}.csv"'})
        if url.path == "/team":
            return self.send(200, team_page(u))
        if url.path == "/team.txt":
            return self.send(200, team_text(q.get("p")), "text/plain; charset=utf-8")
        if url.path == "/v1/report":
            return self.send(200, v1_report(), "text/plain; charset=utf-8")
        if url.path in ("/v1/report.pdf", "/team.pdf", "/v1/checks.pdf"):
            import pdfreport
            day = datetime.now(IST).strftime("%Y-%m-%d")
            if url.path == "/v1/report.pdf":
                d = v1_data(); con = db(); getcat = v1_category(con); con.close()
                body, fn = pdfreport.daily(d, not_done_rows(d), getcat, PLAT, d.v1.LABEL, clean, IST, coverage._t, list(categorize.CATEGORIES)), f"ifa-daily-report-{day}.pdf"
            elif url.path == "/team.pdf":
                who = (q.get("p") or "")[:80]
                body = pdfreport.team(*team_data(), only=who or None)
                fn = f"ifa-team-{re.sub(r'[^A-Za-z0-9]+', '-', who).strip('-').lower() + '-' if who else ''}{day}.pdf"
            else:
                what = "summary" if q.get("what") == "summary" else "items"
                d = v1_data()
                body, fn = pdfreport.checks(d, what, PLAT, d.v1.LABEL, clean, IST, coverage._t), f"ifa-checks-{'per-check' if what == 'summary' else 'all-items'}-{day}.pdf"
            return self.send(200, body, "application/pdf", {"Content-Disposition": f'attachment; filename="{fn}"'})
        if url.path == "/wrong":
            return self.send(200, wrong_page(u, role, q.get("m", "")))
        if url.path == "/checks.xlsx":
            day = datetime.now(IST).strftime("%Y-%m-%d")
            body = devchecks_xlsx(q.get("p", "all")[:12], q.get("c", "all")[:8], q.get("r", "all")[:10], q.get("cat", "all")[:40], q.get("q", "").strip()[:80])
            return self.send(200, body, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                             {"Content-Disposition": f'attachment; filename="ifa-developer-checks-{day}.xlsx"'})
        if url.path == "/checks" and q.get("src") != "rules":
            return self.send(200, devchecks_page(u, q.get("p", "all")[:12], q.get("c", "all")[:8], q.get("r", "all")[:10], q.get("cat", "all")[:40], q.get("q", "").strip()[:80]))
        if url.path == "/checks":
            return self.send(200, checks_page(u, q.get("p", "all"), q.get("r", "all"), q.get("q", "").strip()[:80]))
        if url.path == "/coverage":
            return self.send(200, coverage_page(u, role, q.get("tab", "all")))
        self.send(404, page("Not found", "<p>Not found.</p>", u))

    def do_POST(self):
        path = self.path.split("?")[0].rstrip("/") or "/"
        if path == "/api/scan/whatsapp":
            if not hmac.compare_digest(self.headers.get("X-Api-Key", ""), WA_KEY):
                return self.send(401, '{"error":"bad key"}', "application/json")
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0 or n > MAX_BODY:
                return self.send(413, '{"error":"size"}', "application/json")
            return self.send(200, json.dumps(take_whatsapp(self.rfile.read(n))), "application/json")
        if not self.same_origin():
            return self.send(403, "Bad origin", "text/plain")
        f = self.form()
        if path == "/login":
            con = db(); r = con.execute("SELECT pw_hash FROM users WHERE username=?", (f.get("u", "").strip().lower(),)).fetchone()
            ok = bool(r and check_pw(f.get("p", ""), r["pw_hash"]))
            con.execute("INSERT INTO audit(username,action,detail) VALUES(?,?,?)", (f.get("u", "")[:40], "login", "ok" if ok else "failed"))
            con.commit(); con.close()
            if not ok:
                time.sleep(1); return self.send(401, login_page("Wrong user name or password."))
            return self.redirect("/", self.cookie(make_session(f["u"].strip().lower())))
        if path == "/setup":
            th = hashlib.sha256(f.get("t", "").encode()).hexdigest()
            con = db(); r = con.execute("SELECT * FROM invites WHERE token_hash=? AND expires_at>?", (th, now_iso())).fetchone()
            if not r:
                con.close(); return self.send(400, page("Link expired", "<p>This link has expired or was already used.</p>"))
            if len(f.get("p", "")) < 10 or f.get("p") != f.get("p2"):
                con.close(); return self.send(400, setup_page(f.get("t", ""), r["username"], "Passwords must match and be 10 or more characters."))
            con.execute("INSERT INTO users(username,pw_hash,role) VALUES(?,?,?) ON CONFLICT(username) DO UPDATE SET pw_hash=excluded.pw_hash, role=excluded.role",
                        (r["username"], hash_pw(f["p"]), r["role"]))
            con.execute("DELETE FROM invites WHERE token_hash=?", (th,))
            con.execute("INSERT INTO audit(username,action,detail) VALUES(?,?,?)", (r["username"], "password set", ""))
            con.commit(); con.close()
            return self.redirect("/", self.cookie(make_session(r["username"])))
        u, role = self.user()
        if not u:
            return self.redirect("/login")
        if path == "/wrong" and role == "admin":
            import commands
            con = db(); commands.setup(con); note = ""
            who_ = f.get("by") if f.get("by") in TEAM_NAMES else None; why = (f.get("reason") or "").strip()[:300]
            try:
                if f.get("undo"):
                    if not who_: raise commands.Say("Please choose your name.")
                    commands.unmark(con, f["undo"]); con.execute("INSERT INTO audit(username,action,detail) VALUES(?,?,?)", (who_, "wrong flag taken back", f["undo"]))
                elif not who_ or len(why) < 3: raise commands.Say("Please choose your name and write a reason.")
                else:
                    m_ = commands.mark_wrong(con, f.get("id", ""), who_, why, "dashboard"); con.execute("INSERT INTO audit(username,action,detail) VALUES(?,?,?)", (who_, "wrong flag", f"{m_['num']} {m_['title']}: {why}"[:400]))
            except commands.Say as s_: note = str(s_)
            con.commit(); con.close()
            return self.redirect("/wrong" + ("?m=" + urllib.parse.quote(note) if note else ""))
        if path == "/place_cat" and role == "admin":
            p, k, cat, proj = f.get("platform"), f.get("key"), f.get("category"), (f.get("project") or "").strip()[:80]
            if cat in categorize.CATEGORIES:
                con = db()
                con.execute("UPDATE places SET category=?, project=?, cat_by='admin', cat_reason='set by admin' WHERE platform=? AND key=?", (cat, proj, p, k))
                con.execute("INSERT INTO audit(username,action,detail) VALUES(?,?,?)", (u, "category", f"{p} {k} -> {cat} / {proj}"))
                con.commit(); con.close()
            return self.redirect("/coverage?tab=" + urllib.parse.quote(f.get("tab", "all")))
        if path == "/place" and role == "admin":
            p, k, kind = f.get("platform"), f.get("key"), f.get("kind") or None
            if p in coverage.KINDS and (kind is None or kind in dict(coverage.KINDS[p])):
                con = db()
                con.execute("UPDATE places SET kind=? WHERE platform=? AND key=?", (kind, p, k))
                con.execute("INSERT INTO audit(username,action,detail) VALUES(?,?,?)", (u, "place type", f"{p} {k} -> {kind}"))
                con.commit(); con.close()
            return self.redirect("/coverage?tab=" + urllib.parse.quote(f.get("tab", "all")))
        if path == "/sort" and role == "admin":
            cat, lab = f.get("category"), f.get("label")
            if cat in categorize.CATEGORIES:
                con = db()
                con.execute("UPDATE places SET category=?, label=COALESCE(?, label), cat_by='admin', cat_reason=?, suggest=NULL WHERE platform=? AND key=?",
                            (cat, lab if lab is not None else None, f"set by {u}", f.get("platform"), f.get("key")))
                con.execute("INSERT INTO audit(username,action,detail) VALUES(?,?,?)", (u, "category", f"{f.get('platform')} {f.get('key')} -> {cat} / {lab}"))
                con.commit(); con.close()
            back = f.get("back") or ""
            return self.redirect(back if back.startswith("/") and not back.startswith("//") else "/sort?tab=" + urllib.parse.quote(f.get("tab", "whatsapp")))
        if path == "/labels" and role == "admin":
            do, name, old = f.get("do"), (f.get("name") or "").strip()[:40], (f.get("old") or "").strip()
            col = f.get("color") if f.get("color") in LABEL_COLORS else "grey"
            con = db(); get_labels(con)
            if do == "add" and name:
                con.execute("INSERT OR IGNORE INTO v1_labels(name,color,added_by,added_at) VALUES(?,?,?,?)", (name, col, u, now_iso()))
            elif do == "save" and name and old:
                con.execute("UPDATE v1_labels SET name=?, color=? WHERE name=?", (name, col, old))
                if name != old: con.execute("UPDATE places SET label=? WHERE label=?", (name, old))
            elif do == "delete" and old:
                con.execute("DELETE FROM v1_labels WHERE name=?", (old,)); con.execute("UPDATE places SET label=NULL WHERE label=?", (old,))
            con.execute("INSERT INTO audit(username,action,detail) VALUES(?,?,?)", (u, "label " + (do or ""), f"{old} -> {name} ({col})"))
            con.commit(); con.close()
            back = f.get("back") or "/sort"
            return self.redirect(back if back.startswith("/") and not back.startswith("//") else "/sort")
        if path == "/sort_accept" and role == "admin":
            con = db()
            n = con.execute("UPDATE places SET category=suggest, cat_by='admin', cat_reason='suggestion accepted by ' || ?, suggest=NULL "
                            "WHERE category='Unsorted' AND suggest IS NOT NULL AND COALESCE(cat_by,'auto')!='admin'", (u,)).rowcount
            con.execute("INSERT INTO audit(username,action,detail) VALUES(?,?,?)", (u, "category", f"accepted {n} suggestions"))
            con.commit(); con.close()
            return self.redirect("/sort")
        if path == "/v1/settings" and role == "admin":
            import v1
            con = db()
            for k in v1.SETTINGS:
                if k in f:
                    val = (f.get(k) or "").strip()[:40]
                    if k.endswith(("_hours", "_days")) and not re.fullmatch(r"\d+(\.\d+)?", val): continue
                    if k == "switch_on" and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", val): continue
                    con.execute("UPDATE v1_settings SET v=? WHERE k=?", (val, k))
            if not (f.get("reason") or "").strip():
                con.close(); return self.redirect("/v1?c=settings")
            con.execute("INSERT INTO audit(at,username,action,detail) VALUES(datetime('now'),?,?,?)",
                        (u, "v1 settings", json.dumps({"reason": f.get("reason", "")[:200], **{k: f.get(k) for k in v1.SETTINGS}})[:1500]))
            con.commit(); con.close()
            return self.redirect("/v1?c=settings")
        self.send(403, page("Not allowed", "<p>Not allowed.</p>", u))

    def log_message(self, *a):
        pass

if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", int(os.environ.get("COLLECTOR_PORT", "8099"))), H).serve_forever()
