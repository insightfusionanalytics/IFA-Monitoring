"""IFA monitoring web app, built on top of Todoist.

monitoring.insightfusionanalytics.com -> admins: what was assigned, done and missed in Todoist, by whom and when
scorecard.insightfusionanalytics.com  -> team members (the scorecard comes later)
Both hosts point at this one app. Set SCORECARD_HOST and MONITORING_HOST to enforce the split.
Nothing here writes to Todoist.
"""
import hmac
import json
import logging
import os
import re
import sys
import threading
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import auth, db, monitor, report, todoist
from .timeutil import IST, iso, month_bounds, now_utc, parse, today_ist

HERE = os.path.dirname(__file__)
SCORECARD_HOST = os.environ.get("SCORECARD_HOST", "").lower()
MONITORING_HOST = os.environ.get("MONITORING_HOST", "").lower()
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "1") == "1"
COOKIE = "ifa_session"

logging.basicConfig(stream=sys.stdout, level=logging.INFO,
                    format='{"t":"%(asctime)s","level":"%(levelname)s","msg":%(message)s}')
log = logging.getLogger("ifa-monitor")


def jlog(level, **kw):
    getattr(log, level)(json.dumps(kw))


PW_LOG_URL = os.environ.get("PASSWORD_LOG_URL", "")
PW_LOG_SECRET = os.environ.get("PASSWORD_LOG_SECRET", "")
PW_EVENTS = {
    "password_set": "Created own password",
    "password_changed": "Changed own password",
    "user_password_set_by_admin": "Password set by admin",
    "user_password_removed": "Password removed by admin (opens freely)",
    "user_created": "Login created",
}


def password_log(event, target, by):
    """Sends who did what and when to the Google Sheet. Never the password itself."""
    if not (PW_LOG_URL and PW_LOG_SECRET):
        return
    row = {
        "secret": PW_LOG_SECRET,
        "time_ist": datetime.now(IST).strftime("%Y-%m-%d %H:%M"),
        "username": target["username"], "name": target["display_name"], "role": target["role"],
        "event": PW_EVENTS.get(event, event), "by": by["display_name"] if by else "server",
    }

    def send():
        try:
            req = urllib.request.Request(PW_LOG_URL, data=json.dumps(row).encode(), method="POST",
                                         headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=20).read()
        except Exception as e:
            jlog("error", event="password_log_failed", error=str(e)[:200])

    threading.Thread(target=send, daemon=True).start()


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=os.path.join(HERE, "static")), name="static")
tpl = Jinja2Templates(directory=os.path.join(HERE, "templates"))


# ---------------- template helpers ----------------

def initials(name):
    parts = [p for p in (name or "?").replace("-", " ").split() if p]
    return (parts[0][0] + (parts[1][0] if len(parts) > 1 else "")).upper() if parts else "?"


def ago(ts):
    if not ts:
        return ""
    s = int((now_utc() - parse(ts)).total_seconds())
    future = s < 0
    s = abs(s)
    v = f"{max(1, s // 60)}m" if s < 3600 else (f"{s // 3600}h" if s < 86400 else f"{s // 86400}d")
    return ("in " + v) if future else v


def ist(ts, fmt="%d %b, %H:%M"):
    if not ts:
        return ""
    return parse(ts).astimezone(IST).strftime(fmt)


def due_text(row):
    """'18 Dec' for a date with no time (due 23:59:59 India), '18 Dec, 15:00' when it has a time.
    Takes a task/miss row or a UTC time string."""
    ts = row if isinstance(row, str) or row is None else row["due_end"]
    if not ts:
        return ""
    return ist(ts, "%d %b" if ts.endswith("18:29:59") else "%d %b, %H:%M")


def late_by(due_end):
    """How long past the due time: '5h', '3 days'."""
    if not due_end:
        return ""
    s = int((now_utc() - parse(due_end)).total_seconds())
    if s < 3600:
        return f"{max(1, s // 60)}m"
    if s < 86400:
        return f"{s // 3600}h"
    d = s // 86400
    return f"{d} day" + ("s" if d > 1 else "")


def day_label(d, fmt="%A %-d %B"):
    return datetime.strptime(d, "%Y-%m-%d").strftime(fmt)


def month_label(m):
    return datetime.strptime(m + "-01", "%Y-%m-%d").strftime("%B %Y")


def greeting():
    h = now_utc().astimezone(IST).hour
    return "Good morning" if h < 12 else ("Good afternoon" if h < 17 else "Good evening")


def avatar_tone(name):
    return sum(map(ord, name or "")) % 5


tpl.env.globals.update(initials=initials, ago=ago, ist=ist, due_text=due_text, day_label=day_label,
                       month_label=month_label, greeting=greeting, tone=avatar_tone,
                       status_label=monitor.STATUS_LABEL, late_by=late_by)


# ---------------- request helpers ----------------

def host_of(request):
    return (request.headers.get("host") or "").split(":")[0].lower()


def is_monitoring_host(request):
    return not MONITORING_HOST or host_of(request) == MONITORING_HOST


def current(request, con):
    return auth.session_user(con, request.cookies.get(COOKIE))


def render(request, name, user, csrf, **ctx):
    ctx.update(request=request, user=user, csrf=csrf, today=today_ist(), now_iso=iso(now_utc()),
               scorecard_url=f"https://{SCORECARD_HOST}" if SCORECARD_HOST else "/me",
               monitoring_url=f"https://{MONITORING_HOST}/admin" if MONITORING_HOST else "/admin",
               flash=request.query_params.get("ok"), error=ctx.get("error") or request.query_params.get("err"),
               no_pw=bool(user) and not user["pw_hash"])
    if user and user["role"] == "admin":
        with db.tx() as con:
            ctx["nav_counts"] = {"overdue": len(monitor.open_overdue(con))}
            ctx["last_sync"] = db.setting(con, "td_last_sync")
            err, last = db.setting(con, "td_last_error"), db.setting(con, "td_last_sync")
            # A single failed read is normal (Todoist asks to slow down now and then); warn only when data is old.
            ctx["sync_error"] = err if err and (not last or now_utc() - parse(last) > timedelta(minutes=20)) else ""
    return tpl.TemplateResponse(request, name, ctx)


def back(path, ok=None, err=None):
    q = {}
    if ok:
        q["ok"] = ok
    if err:
        q["err"] = err
    path, _, frag = path.partition("#")
    sep = "&" if "?" in path else "?"
    return RedirectResponse(path + (sep + urllib.parse.urlencode(q) if q else "") + ("#" + frag if frag else ""),
                            status_code=303)


def day_param(request, name="day", default=None):
    d = request.query_params.get(name, "")
    if re.fullmatch(r"20\d\d-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])", d):
        try:
            datetime.strptime(d, "%Y-%m-%d")
            return d
        except ValueError:
            pass
    return default or today_ist()


def month_param(request):
    m = request.query_params.get("month", "")
    return m if re.fullmatch(r"20\d\d-(0[1-9]|1[0-2])", m) else today_ist()[:7]


def _int_or_none(v):
    try:
        return int(v) if v not in (None, "") else None
    except ValueError:
        return None


class Need(Exception):
    def __init__(self, resp):
        self.resp = resp


@app.exception_handler(Need)
async def _need(request, exc):
    return exc.resp


def need_user(request, con):
    user, csrf = current(request, con)
    if not user:
        raise Need(RedirectResponse("/login?next=" + urllib.parse.quote(request.url.path), status_code=303))
    return user, csrf


def need_admin(request, con):
    user, csrf = need_user(request, con)
    if user["role"] != "admin":
        raise Need(RedirectResponse("/me", status_code=303))
    if not is_monitoring_host(request):
        raise Need(RedirectResponse(f"https://{MONITORING_HOST}{request.url.path}", status_code=303))
    return user, csrf


async def form_checked(request, csrf):
    form = await request.form()
    if not csrf or not hmac.compare_digest(form.get("csrf", ""), csrf):
        raise HTTPException(400, "This form expired. Go back, reload the page and try again.")
    return form


@app.middleware("http")
async def headers(request, call_next):
    resp = await call_next(request)
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "same-origin"
    if COOKIE_SECURE:
        resp.headers["Strict-Transport-Security"] = "max-age=31536000"
    return resp


@app.on_event("startup")
def _startup():
    db.init()


@app.get("/healthz")
def healthz():
    with db.tx() as con:
        con.execute("SELECT 1").fetchone()
    return {"ok": True}


# ---------------- login ----------------

@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    with db.tx() as con:
        user, _ = current(request, con)
    if not user:
        return RedirectResponse("/login", status_code=303)
    if user["role"] == "admin" and is_monitoring_host(request):
        return RedirectResponse("/admin", status_code=303)
    return RedirectResponse("/me", status_code=303)


def open_access(con):
    return db.setting(con, "open_access") == "1"


def site_name(request):
    return "Monitoring" if MONITORING_HOST and host_of(request) == MONITORING_HOST else "Scorecard"


def sign_in(con, user_id, dest):
    token = auth.new_session(con, user_id)
    resp = RedirectResponse(dest, status_code=303)
    resp.set_cookie(COOKIE, token, httponly=True, secure=COOKIE_SECURE, samesite="lax", max_age=auth.SESSION_HOURS * 3600)
    return resp


def login_ctx(request, con, **extra):
    on_monitoring = site_name(request) == "Monitoring"
    people = []
    if open_access(con):
        people = con.execute(
            "SELECT id, username, display_name, role, pw_hash != '' AS has_pw FROM users WHERE active=1 "
            + ("AND role='admin' " if on_monitoring else "") + "ORDER BY display_name").fetchall()
    ctx = dict(site=site_name(request), people=people, open=open_access(con),
               next=request.query_params.get("next", ""), username=request.query_params.get("u", ""))
    ctx.update(extra)
    return ctx


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    with db.tx() as con:
        ctx = login_ctx(request, con)
    return render(request, "login.html", None, None, **ctx)


def _safe_next(next_):
    return next_ if next_.startswith("/") and not next_.startswith("//") else "/"


@app.post("/login")
async def login_post(request: Request, username: str = Form(...), password: str = Form(""), next: str = Form("")):
    with db.tx() as con:
        u, err = auth.login(con, username, password)
        if not u:
            db.audit(con, None, "login_failed", username[:60])
            return render(request, "login.html", None, None, **login_ctx(request, con, error=err, username=username, next=next))
        db.audit(con, u["id"], "login")
        return sign_in(con, u["id"], _safe_next(next))


@app.post("/login/open")
async def login_open(request: Request, user_id: int = Form(...), next: str = Form("")):
    """Open access: a login with no password yet signs in with one click."""
    with db.tx() as con:
        if not open_access(con):
            return back("/login", err="Open access is switched off. Sign in with your password.")
        u = con.execute("SELECT * FROM users WHERE id=? AND active=1", (user_id,)).fetchone()
        if not u:
            return back("/login", err="That login is not available.")
        if u["pw_hash"]:
            return back("/login?u=" + urllib.parse.quote(u["username"]), err="This login has a password. Type it below.")
        if site_name(request) == "Monitoring" and u["role"] != "admin":
            return back("/login", err="Only admins can open the monitoring dashboard.")
        db.audit(con, u["id"], "login_open")
        return sign_in(con, u["id"], _safe_next(next))


@app.post("/logout")
async def logout(request: Request):
    with db.tx() as con:
        auth.end_session(con, request.cookies.get(COOKIE))
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie(COOKIE)
    return resp


@app.get("/account/password", response_class=HTMLResponse)
def pw_page(request: Request):
    with db.tx() as con:
        user, csrf = need_user(request, con)
    return render(request, "password.html", user, csrf)


@app.post("/account/password")
async def pw_post(request: Request):
    with db.tx() as con:
        user, csrf = need_user(request, con)
        form = await form_checked(request, csrf)
        if user["pw_hash"] and not auth.check_pw(form.get("current", ""), user["pw_hash"]):
            return render(request, "password.html", user, csrf, error="Your current password is not right.")
        new, again = form.get("new", ""), form.get("again", "")
        if new != again:
            return render(request, "password.html", user, csrf, error="The two new passwords are different.")
        prob = auth.pw_problem(new)
        if prob:
            return render(request, "password.html", user, csrf, error=prob)
        con.execute("UPDATE users SET pw_hash=?, must_change_pw=0, failed_logins=0, locked_until=NULL WHERE id=?",
                    (auth.hash_pw(new), user["id"]))
        auth.end_all_sessions(con, user["id"])
        ev = "password_set" if not user["pw_hash"] else "password_changed"
        db.audit(con, user["id"], ev, user["username"])
        password_log(ev, user, user)
    resp = back("/login?u=" + urllib.parse.quote(user["username"]), ok="Password saved. Sign in again with your new password.")
    resp.delete_cookie(COOKIE)
    return resp


# ---------------- admin: logins ----------------

@app.get("/admin/users", response_class=HTMLResponse)
def users_page(request: Request):
    with db.tx() as con:
        user, csrf = need_admin(request, con)
        rows = con.execute("SELECT u.*, p.name AS person_name FROM users u LEFT JOIN people p ON p.id=u.person_id "
                           "ORDER BY u.role, u.display_name").fetchall()
        people = con.execute("SELECT id,name FROM people WHERE active=1 ORDER BY name").fetchall()
        is_open = open_access(con)
    return render(request, "users.html", user, csrf, rows=rows, people=people, is_open=is_open)


@app.post("/admin/users")
async def users_create(request: Request):
    with db.tx() as con:
        user, csrf = need_admin(request, con)
        f = await form_checked(request, csrf)
        username = f.get("username", "").strip().lower()
        if not username or not username.replace(".", "").replace("_", "").isalnum():
            return back("/admin/users", err="Usernames use letters, numbers, dots and underscores.")
        if con.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            return back("/admin/users", err="That username is taken.")
        role = "admin" if f.get("role") == "admin" else "employee"
        pid = _int_or_none(f.get("person_id"))
        name = f.get("display_name", "").strip()
        if not name and pid:
            name = con.execute("SELECT name FROM people WHERE id=?", (pid,)).fetchone()["name"]
        pw = f.get("password", "")
        if pw:
            prob = auth.pw_problem(pw)
            if prob:
                return back("/admin/users", err=prob)
        con.execute("INSERT INTO users(username,display_name,role,pw_hash,person_id,must_change_pw) VALUES(?,?,?,?,?,0)",
                    (username, name or username, role, auth.hash_pw(pw) if pw else "", pid))
        db.audit(con, user["id"], "user_created", f"{username} {role} {'with password' if pw else 'no password'}")
        password_log("user_created", {"username": username, "display_name": name or username, "role": role}, user)
    return back("/admin/users", ok=f"Login {username} created." + ("" if pw else " It opens without a password until one is set."))


@app.post("/admin/users/{uid}")
async def users_update(request: Request, uid: int):
    with db.tx() as con:
        user, csrf = need_admin(request, con)
        f = await form_checked(request, csrf)
        target = con.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if not target:
            raise HTTPException(404)
        action = f.get("action")
        if action == "setpw":
            pw = f.get("password", "")
            prob = auth.pw_problem(pw)
            if prob:
                return back("/admin/users", err=prob)
            con.execute("UPDATE users SET pw_hash=?, failed_logins=0, locked_until=NULL WHERE id=?", (auth.hash_pw(pw), uid))
            auth.end_all_sessions(con, uid)
            db.audit(con, user["id"], "user_password_set_by_admin", target["username"])
            password_log("user_password_set_by_admin", target, user)
            if uid == user["id"]:
                resp = back("/login?u=" + urllib.parse.quote(target["username"]), ok="Password saved. Sign in again with your new password.")
                resp.delete_cookie(COOKIE)
                return resp
            return back("/admin/users", ok=f"Password set for {target['username']}. Their open sessions were signed out.")
        if action == "clearpw":
            con.execute("UPDATE users SET pw_hash='', failed_logins=0, locked_until=NULL WHERE id=?", (uid,))
            auth.end_all_sessions(con, uid)
            db.audit(con, user["id"], "user_password_removed", target["username"])
            password_log("user_password_removed", target, user)
            return back("/admin/users", ok=f"Password removed for {target['username']}. They can set a new one after signing in.")
        if uid == user["id"] and action in ("toggle", "role"):
            return back("/admin/users", err="You cannot switch off or demote your own login.")
        if action == "toggle":
            con.execute("UPDATE users SET active=1-active WHERE id=?", (uid,))
            auth.end_all_sessions(con, uid)
        elif action == "role":
            con.execute("UPDATE users SET role=CASE role WHEN 'admin' THEN 'employee' ELSE 'admin' END WHERE id=?", (uid,))
            auth.end_all_sessions(con, uid)
        elif action == "link":
            con.execute("UPDATE users SET person_id=? WHERE id=?", (_int_or_none(f.get("person_id")), uid))
        db.audit(con, user["id"], f"user_{action}", target["username"])
    return back("/admin/users", ok="Saved.")


# ---------------- team member page (scorecard comes later) ----------------

@app.get("/me", response_class=HTMLResponse)
def me(request: Request):
    with db.tx() as con:
        user, csrf = need_user(request, con)
    return render(request, "me_soon.html", user, csrf)


# ---------------- monitoring: one day ----------------

def _ctx_common(con):
    return {"names": monitor.names(con), "projects": monitor.projects(con)}


@app.get("/admin/people", response_class=HTMLResponse)
def admin_home(request: Request):
    """Person by person: one sentence, one card per person, the list of misses."""
    with db.tx() as con:
        user, csrf = need_admin(request, con)
        today = today_ist()
        yesterday = (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
        day = day_param(request, default=yesterday)
        nxt = monitor.next_day(day)
        names = monitor.names(con)
        projects = monitor.projects(con)
        day_stats = monitor.summary(con, day, nxt)
        m1, m2 = month_bounds(today[:7])
        month_stats = monitor.summary(con, m1, m2)
        miss = monitor.misses(con, day, nxt)
        overdue_total = len(monitor.open_overdue(con))
        people = []
        for u in monitor.team(con):
            d, m = day_stats.get(u, {}), month_stats.get(u, {})
            missed, late_now = d.get("missed", 0), d.get("overdue_now", 0)
            if missed or late_now >= 5:
                level, label = "late", "Behind"
            elif late_now:
                level, label = "warn", "A few late"
            else:
                level, label = "ok", "On track"
            people.append({"uid": u, "name": names.get(u, u), "missed": missed, "done": d.get("done", 0),
                           "late_now": late_now, "month_pct": m.get("on_time_pct"), "level": level, "label": label})
        people.sort(key=lambda p: ({"late": 0, "warn": 1, "ok": 2}[p["level"]], -p["missed"], -p["late_now"], p["name"]))
        synced = bool(db.setting(con, "td_last_sync"))
    who_missed = len({m["responsible_uid"] for m in miss})
    return render(request, "home.html", user, csrf, day=day, today=today, yesterday=yesterday, people=people,
                  miss=miss, who_missed=who_missed, overdue_total=overdue_total, names=names, projects=projects,
                  done_total=sum(p["done"] for p in people), synced=synced)


@app.get("/admin", response_class=HTMLResponse)
@app.get("/admin/day", response_class=HTMLResponse)
def admin_day(request: Request):
    with db.tx() as con:
        user, csrf = need_admin(request, con)
        day = day_param(request)
        nxt = monitor.next_day(day)
        c = _ctx_common(con)
        stats = monitor.summary(con, day, nxt)
        miss = monitor.misses(con, day, nxt)
        done = monitor.completions(con, day, nxt)
        overdue = monitor.open_overdue(con)
        due_left = monitor.due_open(con, day, nxt) if day == today_ist() else []
        given = monitor.assigned_in(con, day, nxt)
        team = [stats[u] for u in monitor.team(con) if u in stats]
        if "-" in stats and (stats["-"]["missed"] or stats["-"]["done"]):
            team.append(stats["-"])
        synced = bool(db.setting(con, "td_last_sync"))
    prev = (datetime.strptime(day, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
    return render(request, "mon_day.html", user, csrf, day=day, prev=prev, nxt=nxt if day < today_ist() else None,
                  team=team, miss=miss, done=done, overdue=overdue, due_left=due_left, given=given,
                  is_today=day == today_ist(), synced=synced, **c)


# ---------------- monitoring: all tasks ----------------

SHOW = {"overdue": "Overdue now", "missed": "Missed", "done": "Completed", "due": "Due, not late yet",
        "given": "Assigned", "open": "All open"}


@app.get("/admin/tasks", response_class=HTMLResponse)
def tasks_page(request: Request):
    with db.tx() as con:
        user, csrf = need_admin(request, con)
        show = request.query_params.get("show", "overdue")
        show = show if show in SHOW else "overdue"
        who = request.query_params.get("who", "")
        proj = request.query_params.get("project", "")
        d2 = day_param(request, "to", today_ist())
        d1 = day_param(request, "from", d2[:8] + "01")
        if d1 > d2:
            d1, d2 = d2, d1
        end = monitor.next_day(d2)
        uid = who or None
        if show == "overdue":
            rows = monitor.open_overdue(con, uid)
        elif show == "missed":
            rows = monitor.misses(con, d1, end, uid)
        elif show == "done":
            rows = monitor.completions(con, d1, end, uid)
        elif show == "due":
            rows = monitor.due_open(con, d1, "9999-12-31", uid)
        elif show == "given":
            rows = monitor.assigned_in(con, d1, end, uid)
        else:
            q = f"SELECT t.* FROM td_tasks t WHERE t.state='open' AND {monitor.counted_sql()} AND t.responsible_uid IS NOT NULL"
            args = []
            if uid:
                q += " AND t.responsible_uid=?"
                args.append(uid)
            rows = con.execute(q + " ORDER BY t.due_end IS NULL, t.due_end", args).fetchall()
        if proj:
            rows = [r for r in rows if r["project_id"] == proj]
        c = _ctx_common(con)
        team = monitor.team(con)
        used = sorted({r["project_id"] for r in rows if r["project_id"]} | ({proj} if proj else set()),
                      key=lambda p: (c["projects"][p]["name"].lower() if p in c["projects"] else p))
    return render(request, "mon_tasks.html", user, csrf, rows=rows, show=show, shows=SHOW, who=who, proj=proj,
                  d1=d1, d2=d2, team=team, used_projects=used, ranged=show in ("missed", "done", "given"), **c)


# ---------------- monitoring: team by month ----------------

@app.get("/admin/team", response_class=HTMLResponse)
def team_page(request: Request):
    with db.tx() as con:
        user, csrf = need_admin(request, con)
        month = month_param(request)
        d1, d2 = month_bounds(month)
        stats = monitor.summary(con, d1, d2)
        team = [stats[u] for u in monitor.team(con) if u in stats]
        c = _ctx_common(con)
        months = sorted({r[0] for r in con.execute("SELECT DISTINCT substr(due_day,1,7) FROM td_misses UNION "
                                                   "SELECT DISTINCT substr(due_day,1,7) FROM td_completions WHERE due_day IS NOT NULL")} | {today_ist()[:7]},
                        reverse=True)
        hidden = con.execute("SELECT uid, name FROM td_users WHERE hidden=1 ORDER BY name").fetchall()
    return render(request, "mon_team.html", user, csrf, month=month, team=team, months=months, hidden=hidden, **c)


@app.get("/admin/team/{uid}", response_class=HTMLResponse)
def person_page(request: Request, uid: str):
    with db.tx() as con:
        user, csrf = need_admin(request, con)
        if not con.execute("SELECT 1 FROM td_users WHERE uid=?", (uid,)).fetchone():
            raise HTTPException(404)
        month = month_param(request)
        d1, d2 = month_bounds(month)
        stats = monitor.summary(con, d1, d2).get(uid)
        miss = monitor.misses(con, d1, d2, uid)
        done = monitor.completions(con, d1, d2, uid)
        overdue = monitor.open_overdue(con, uid)
        coming = monitor.due_open(con, today_ist(), "9999-12-31", uid)
        given = monitor.assigned_in(con, d1, d2, uid)
        c = _ctx_common(con)
        # misses and completions per day, for the strip at the top
        by_day = {}
        for m in miss:
            by_day.setdefault(m["due_day"], [0, 0])[0] += 1
        for d in done:
            by_day.setdefault(ist(d["at"], "%Y-%m-%d"), [0, 0])[1] += 1
        days, cur = [], datetime.strptime(d1, "%Y-%m-%d")
        last = min(d2, monitor.next_day(today_ist()))
        while cur.strftime("%Y-%m-%d") < last:
            k = cur.strftime("%Y-%m-%d")
            days.append({"day": k, "label": cur.strftime("%-d"), "missed": by_day.get(k, [0, 0])[0], "done": by_day.get(k, [0, 0])[1]})
            cur += timedelta(days=1)
        peak = max([x["missed"] + x["done"] for x in days] + [1])
        hidden = con.execute("SELECT hidden FROM td_users WHERE uid=?", (uid,)).fetchone()["hidden"]
    return render(request, "mon_person.html", user, csrf, uid=uid, month=month, s=stats, miss=miss, done=done,
                  overdue=overdue, coming=coming, given=given, days=days, peak=peak, hidden=hidden, **c)


@app.post("/admin/team/{uid}/hide")
async def person_hide(request: Request, uid: str):
    with db.tx() as con:
        user, csrf = need_admin(request, con)
        await form_checked(request, csrf)
        con.execute("UPDATE td_users SET hidden=1-hidden WHERE uid=?", (uid,))
        db.audit(con, user["id"], "team_member_hidden_toggle", uid)
    return back("/admin/team", ok="Saved.")


# ---------------- settings ----------------

@app.get("/admin/settings", response_class=HTMLResponse)
def settings_page(request: Request):
    with db.tx() as con:
        user, csrf = need_admin(request, con)
        s = {r["key"]: r["value"] for r in con.execute("SELECT * FROM settings").fetchall()}
        projects = con.execute(
            "SELECT p.*, (SELECT COUNT(*) FROM td_tasks t WHERE t.project_id=p.id AND t.state='open' AND t.responsible_uid IS NOT NULL) AS assigned "
            "FROM td_projects p WHERE p.archived=0 ORDER BY p.monitored DESC, assigned DESC, p.name").fetchall()
        chats = con.execute("SELECT * FROM tg_chats ORDER BY reports DESC, first_seen DESC").fetchall()
        log_rows = con.execute("SELECT a.*, u.display_name FROM audit a LEFT JOIN users u ON u.id=a.user_id ORDER BY a.id DESC LIMIT 20").fetchall()
    last = json.loads(s["td_last_result"]) if s.get("td_last_result") else None
    return render(request, "settings.html", user, csrf, s=s, projects=projects, chats=chats, log_rows=log_rows,
                  last=last, tg_ready=bool(report.TG_TOKEN), td_ready=bool(todoist.TOKEN))


@app.post("/admin/settings")
async def settings_post(request: Request):
    with db.tx() as con:
        user, csrf = need_admin(request, con)
        f = await form_checked(request, csrf)
        rt = (f.get("report_time") or "").strip()
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", rt):
            return back("/admin/settings", err="Report time looks like 09:30.")
        ms = (f.get("monitor_start") or "").strip()
        try:
            datetime.strptime(ms, "%Y-%m-%d")
        except ValueError:
            return back("/admin/settings", err="Start date looks like 2026-12-01.")
        try:
            grace = max(0, min(1440, int(f.get("grace_minutes") or 0)))
        except ValueError:
            return back("/admin/settings", err="Extra time is a number of minutes.")
        db.set_setting(con, "report_time", rt)
        db.set_setting(con, "monitor_start", ms)
        db.set_setting(con, "grace_minutes", grace)
        db.set_setting(con, "include_unassigned", "1" if f.get("include_unassigned") else "0")
        db.set_setting(con, "open_access", "1" if f.get("open_access") else "0")
        db.audit(con, user["id"], "settings_saved", f"report {rt}, start {ms}, grace {grace}")
    return back("/admin/settings", ok="Settings saved. The next Todoist refresh uses them.")


@app.post("/admin/settings/projects")
async def projects_post(request: Request):
    with db.tx() as con:
        user, csrf = need_admin(request, con)
        f = await form_checked(request, csrf)
        on = set(f.getlist("monitored"))
        for r in con.execute("SELECT id FROM td_projects WHERE archived=0").fetchall():
            con.execute("UPDATE td_projects SET monitored=? WHERE id=?", (1 if r["id"] in on else 0, r["id"]))
        db.audit(con, user["id"], "projects_saved", f"{len(on)} monitored")
    return back("/admin/settings#projects", ok=f"{len(on)} projects are monitored.")


@app.post("/admin/settings/telegram")
async def telegram_post(request: Request):
    with db.tx() as con:
        user, csrf = need_admin(request, con)
        f = await form_checked(request, csrf)
        chat = f.get("chat_id", "")
        row = con.execute("SELECT * FROM tg_chats WHERE chat_id=?", (chat,)).fetchone()
        if not row:
            return back("/admin/settings#telegram", err="That chat is not in the list.")
        action = f.get("action")
        if action == "toggle":
            con.execute("UPDATE tg_chats SET reports=1-reports WHERE chat_id=?", (chat,))
            db.audit(con, user["id"], "telegram_reports_toggle", row["title"])
            return back("/admin/settings#telegram", ok="Saved.")
    if action == "test":
        try:
            report.send((now_utc().astimezone(IST) - timedelta(days=1)).strftime("%Y-%m-%d"), [chat])
        except Exception as e:
            return back("/admin/settings#telegram", err=f"Telegram did not take it: {str(e)[:120]}")
        return back("/admin/settings#telegram", ok=f"Sent yesterday's report to {row['title']}.")
    return back("/admin/settings#telegram")


_sync_lock = threading.Lock()


@app.post("/admin/sync")
async def sync_now(request: Request):
    with db.tx() as con:
        user, csrf = need_admin(request, con)
        f = await form_checked(request, csrf)
    dest = f.get("return_to", "/admin")
    dest = dest if dest.startswith("/admin") else "/admin"

    def go():
        if not _sync_lock.acquire(blocking=False):
            return
        try:
            todoist.sync()
            report.poll_chats() if report.TG_TOKEN else None
        except Exception as e:
            with db.tx() as con:
                db.set_setting(con, "td_last_error", f"{now_utc():%d %b %H:%M} UTC: {str(e)[:300]}")
        finally:
            _sync_lock.release()

    threading.Thread(target=go, daemon=True).start()
    return back(dest, ok="Refreshing from Todoist. Reload in a minute.")
