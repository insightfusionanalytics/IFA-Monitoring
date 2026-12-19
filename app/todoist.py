"""Reads Todoist and keeps a local copy: tasks, who they are assigned to, who ticked them and when,
and which ones passed their due time without being done.

Run every few minutes:  python -m app.todoist run      (sync, then Telegram, then the daily report if due)
                        python -m app.todoist sync     (sync only)
Nothing here writes to Todoist. It only reads.
"""
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import timedelta

from . import db
from .timeutil import IST, day_start_utc, due_info, from_api, ist_day, iso, now_utc, parse

API = "https://api.todoist.com/api/v1/"
TOKEN = os.environ.get("TODOIST_API_TOKEN", "")

# Projects whose names say they are tests, demos or old copies start switched off. Admin can change it.
OFF_BY_DEFAULT = re.compile(r"test|demo|template|superseded|household|loan repayment", re.I)
SCRIPT_CLIENT = re.compile(r"curl|python|urllib|node|axios|requests|go-http|okhttp|zapier|make\.com|n8n|postman", re.I)


class TodoistError(Exception):
    pass


def _call(path, data=None, params=None):
    if not TOKEN:
        raise TodoistError("TODOIST_API_TOKEN is not set on the server")
    url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, headers={"Authorization": "Bearer " + TOKEN,
                                                         "User-Agent": "ifa-monitor/2"})
    last = None
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=90) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 429 or e.code >= 500:
                last = e.code
                wait = e.headers.get("Retry-After") if e.headers else None
                time.sleep(min(int(wait), 60) if wait and wait.isdigit() else 10 * (attempt + 1))
                continue
            raise TodoistError(f"Todoist said {e.code} for {path}")
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt == 3:
                raise TodoistError(f"Could not reach Todoist: {e}")
            time.sleep(5 * (attempt + 1))
    raise TodoistError("Todoist asked us to slow down (too many requests on this account)" if last == 429
                       else "Todoist is busy; will try again next run")


# ---------------- fetching ----------------

def fetch_state(token="*"):
    """Full read with token '*', otherwise only what changed since the token (much lighter on Todoist)."""
    s = _call("sync", data={"sync_token": token or "*",
                            "resource_types": json.dumps(["items", "collaborators", "projects", "user"])})
    return {"items": s.get("items", []), "collaborators": s.get("collaborators", []),
            "projects": s.get("projects", []), "user": s.get("user") or {},
            "sync_token": s.get("sync_token", ""), "full": bool(s.get("full_sync", token in (None, "", "*")))}


def fetch_activity(event_type, since_utc):
    """All item events of one type since a time, oldest first."""
    out, cursor = [], None
    params = {"object_type": "item", "event_type": event_type, "limit": 100,
              "date_from": since_utc.strftime("%Y-%m-%dT%H:%M:%SZ")}
    for _ in range(200):  # at most 20,000 events per run
        if cursor:
            params["cursor"] = cursor
        page = _call("activities", params=params)
        out.extend(page.get("results", []))
        cursor = page.get("next_cursor")
        if not cursor:
            break
    out.sort(key=lambda e: e.get("event_date", ""))
    return out


# ---------------- storing ----------------

def _due(item):
    due = item.get("due") or item.get("deadline")
    day, has_time, end = due_info(due)
    return {"due_date": day, "due_has_time": has_time, "due_end": iso(end) if end else None,
            "due_string": (due or {}).get("string") or ((due or {}).get("date") or ""),
            "is_recurring": 1 if (item.get("due") or {}).get("is_recurring") else 0}


def store_state(con, st, now, full=True):
    me = st["user"]
    people = list(st["collaborators"])
    if me.get("id"):
        people.append({"id": me["id"], "full_name": me.get("full_name", ""), "email": me.get("email", "")})
    for c in people:
        con.execute("INSERT INTO td_users(uid,name,email) VALUES(?,?,?) "
                    "ON CONFLICT(uid) DO UPDATE SET name=excluded.name, email=excluded.email",
                    (str(c["id"]), c.get("full_name") or c.get("email") or str(c["id"]), c.get("email") or ""))

    for p in st["projects"]:
        if p.get("is_deleted"):
            continue
        con.execute("INSERT INTO td_projects(id,name,folder_id,archived,monitored) VALUES(?,?,?,?,?) "
                    "ON CONFLICT(id) DO UPDATE SET name=excluded.name, folder_id=excluded.folder_id, archived=excluded.archived",
                    (p["id"], p.get("name", ""), p.get("folder_id"), 1 if p.get("is_archived") else 0,
                     0 if OFF_BY_DEFAULT.search(p.get("name", "")) else 1))

    seen = set()
    for it in st["items"]:
        if it.get("is_deleted") or it.get("checked"):
            if not full:  # a change: ticked or deleted since the last read; the activity log says which
                con.execute("UPDATE td_tasks SET state='gone' WHERE id=? AND state='open'", (str(it["id"]),))
            continue
        tid = str(it["id"])
        seen.add(tid)
        d = _due(it)
        resp = str(it["responsible_uid"]) if it.get("responsible_uid") else None
        added = iso(from_api(it["added_at"])) if it.get("added_at") else None
        old = con.execute("SELECT responsible_uid, assigned_at FROM td_tasks WHERE id=?", (tid,)).fetchone()
        if old is None:
            assigned_at = added if resp else None
        elif old["responsible_uid"] != resp:
            assigned_at = iso(now) if resp else None  # corrected from the activity log below when it has the event
        else:
            assigned_at = old["assigned_at"]
        con.execute(
            "INSERT INTO td_tasks(id,content,project_id,parent_id,responsible_uid,assigned_by_uid,assigned_at,added_by_uid,"
            " added_at,due_string,due_date,due_has_time,due_end,is_recurring,priority,state,completed_at,completed_by_uid,last_seen) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'open',NULL,NULL,?) "
            "ON CONFLICT(id) DO UPDATE SET content=excluded.content, project_id=excluded.project_id, parent_id=excluded.parent_id,"
            " responsible_uid=excluded.responsible_uid, assigned_by_uid=excluded.assigned_by_uid, assigned_at=excluded.assigned_at,"
            " added_by_uid=excluded.added_by_uid, added_at=excluded.added_at, due_string=excluded.due_string,"
            " due_date=excluded.due_date, due_has_time=excluded.due_has_time, due_end=excluded.due_end,"
            " is_recurring=excluded.is_recurring, priority=excluded.priority, state='open', last_seen=excluded.last_seen",
            (tid, it.get("content", ""), it.get("project_id"), it.get("parent_id"), resp,
             str(it["assigned_by_uid"]) if it.get("assigned_by_uid") else None, assigned_at,
             str(it["added_by_uid"]) if it.get("added_by_uid") else None, added,
             d["due_string"], d["due_date"], d["due_has_time"], d["due_end"], d["is_recurring"],
             it.get("priority") or 1, iso(now)))

    if not full:
        return con.execute("SELECT COUNT(*) FROM td_tasks WHERE state='open'").fetchone()[0]
    # Open tasks Todoist no longer lists were ticked or deleted; the activity log says which.
    gone = [r["id"] for r in con.execute("SELECT id FROM td_tasks WHERE state='open'").fetchall() if r["id"] not in seen]
    for tid in gone:
        con.execute("UPDATE td_tasks SET state='gone' WHERE id=?", (tid,))
    return len(seen)


def _uid(v):
    return str(v) if v not in (None, "") else None


def store_activity(con, completed, updated, deleted):
    new = 0
    for e in updated:
        x = e.get("extra_data") or {}
        if "responsible_uid" not in x:
            continue
        to = _uid(x.get("responsible_uid"))
        if to is None or to == _uid(x.get("last_responsible_uid")):
            continue
        at = iso(from_api(e["event_date"]))
        # Events come oldest first, so the latest hand-over to the current assignee wins.
        con.execute("UPDATE td_tasks SET assigned_at=?, assigned_by_uid=? WHERE id=? AND responsible_uid=?",
                    (at, _uid(e.get("initiator_id")), str(e["object_id"]), to))

    for e in completed:
        x = e.get("extra_data") or {}
        tid = str(e["object_id"])
        at = from_api(e["event_date"])
        due_end = from_api(x.get("completed_due_date")) if x.get("completed_due_date") else None
        task = con.execute("SELECT * FROM td_tasks WHERE id=?", (tid,)).fetchone()
        if task is None:
            con.execute("INSERT INTO td_tasks(id,content,project_id,parent_id,responsible_uid,assigned_by_uid,added_by_uid,added_at,state)"
                        " VALUES(?,?,?,?,?,?,?,?,'gone')",
                        (tid, x.get("content", ""), _uid(e.get("parent_project_id")), _uid(e.get("parent_item_id")),
                         _uid(x.get("responsible_uid")), _uid(x.get("assigned_by_uid")), _uid(x.get("added_by_uid")),
                         iso(from_api(x["date_added"])) if x.get("date_added") else None))
            task = con.execute("SELECT * FROM td_tasks WHERE id=?", (tid,)).fetchone()
        resp = task["responsible_uid"] or _uid(x.get("responsible_uid"))
        via = "script" if SCRIPT_CLIENT.search(str(x.get("client") or "")) else ""
        cur = con.execute(
            "INSERT OR IGNORE INTO td_completions(event_id,task_id,content,project_id,by_uid,responsible_uid,at,due_end,due_day,on_time,via)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (str(e["id"]), tid, x.get("content") or task["content"], task["project_id"] or _uid(e.get("parent_project_id")),
             _uid(e.get("initiator_id")), resp, iso(at), iso(due_end) if due_end else None,
             ist_day(due_end) if due_end else None, None if not due_end else (1 if at <= due_end else 0), via))
        new += cur.rowcount
        if task["state"] != "open":
            con.execute("UPDATE td_tasks SET state='done', completed_at=?, completed_by_uid=? WHERE id=?",
                        (iso(at), _uid(e.get("initiator_id")), tid))

    for e in deleted:
        con.execute("UPDATE td_tasks SET state='deleted' WHERE id=? AND state!='open'", (str(e["object_id"]),))
    return new


# ---------------- misses ----------------

def _counted(alias="t"):
    """SQL for tasks that count: in a monitored project, and assigned unless unassigned ones are switched on."""
    return (f"COALESCE((SELECT monitored FROM td_projects p WHERE p.id={alias}.project_id),1)=1 "
            f"AND ({alias}.responsible_uid IS NOT NULL OR (SELECT value FROM settings WHERE key='include_unassigned')='1')")


def update_misses(con, now):
    grace = timedelta(minutes=int(db.setting(con, "grace_minutes") or 0))
    start = db.setting(con, "monitor_start")
    cutoff = iso(now - grace)
    n0 = con.total_changes

    # 1. Open tasks past their due time.
    con.execute(
        "INSERT OR IGNORE INTO td_misses(task_id,content,project_id,responsible_uid,due_end,due_day,recurring,detected_at) "
        f"SELECT t.id,t.content,t.project_id,t.responsible_uid,t.due_end,t.due_date,t.is_recurring,? FROM td_tasks t "
        f"WHERE t.state='open' AND t.due_end IS NOT NULL AND t.due_end<? AND t.due_date>=? AND {_counted()}",
        (iso(now), cutoff, start))

    # 2. Ticked after the due time (also rounds of recurring tasks we never saw overdue).
    for c in con.execute(
            "SELECT c.* FROM td_completions c JOIN td_tasks t ON t.id=c.task_id "
            f"WHERE c.due_end IS NOT NULL AND c.on_time=0 AND c.due_day>=? AND {_counted()}", (start,)).fetchall():
        if parse(c["at"]) <= parse(c["due_end"]) + grace:
            continue
        con.execute("INSERT OR IGNORE INTO td_misses(task_id,content,project_id,responsible_uid,due_end,due_day,recurring,"
                    "detected_at,outcome,outcome_at) VALUES(?,?,?,?,?,?,"
                    "(SELECT is_recurring FROM td_tasks WHERE id=?),?,'done_late',?)",
                    (c["task_id"], c["content"], c["project_id"], c["responsible_uid"], c["due_end"], c["due_day"],
                     c["task_id"], c["at"], c["at"]))
        con.execute("UPDATE td_misses SET outcome='done_late', outcome_at=? WHERE task_id=? AND due_end=? AND outcome IN ('open','moved')",
                    (c["at"], c["task_id"], c["due_end"]))

    # 3. Misses that are still open: done late, moved to a later date, or deleted?
    for m in con.execute("SELECT m.*, t.state, t.due_end AS cur_due, t.completed_at FROM td_misses m "
                         "JOIN td_tasks t ON t.id=m.task_id WHERE m.outcome='open'").fetchall():
        if m["state"] == "done":
            con.execute("UPDATE td_misses SET outcome='done_late', outcome_at=? WHERE id=?", (m["completed_at"], m["id"]))
        elif m["state"] == "deleted":
            con.execute("UPDATE td_misses SET outcome='deleted', outcome_at=? WHERE id=?", (iso(now), m["id"]))
        elif m["state"] == "open" and m["cur_due"] != m["due_end"]:
            # A recurring task ticked late moves forward and its completion row closes it in step 2.
            if not con.execute("SELECT 1 FROM td_completions WHERE task_id=? AND due_end=?", (m["task_id"], m["due_end"])).fetchone():
                con.execute("UPDATE td_misses SET outcome='moved', outcome_at=? WHERE id=?", (iso(now), m["id"]))
    return con.total_changes - n0


# ---------------- one run ----------------

def sync(fetch=None, fetch_events=None, now=None):
    """One full refresh. fetch / fetch_events are swapped in by tests."""
    fetch = fetch or fetch_state
    fetch_events = fetch_events or fetch_activity
    now = now or now_utc()
    db.init()
    with db.tx() as con:
        start = db.setting(con, "monitor_start")
        since_s = db.setting(con, "td_activity_since")
        token = db.setting(con, "td_sync_token")
        last_full = db.setting(con, "td_last_full")
    since = parse(since_s) - timedelta(minutes=15) if since_s else day_start_utc(start) - timedelta(days=7)
    # A full read once an hour keeps the copy exact; in between, only changes are read.
    want_full = not token or not last_full or now - parse(last_full) >= timedelta(minutes=60)
    st = fetch("*" if want_full else token)
    full = st.get("full", True)
    events = {k: fetch_events(k, since) for k in ("completed", "updated", "deleted")}
    with db.tx() as con:
        open_n = store_state(con, st, now, full)
        if st.get("sync_token"):
            db.set_setting(con, "td_sync_token", st["sync_token"])
        if full:
            db.set_setting(con, "td_last_full", iso(now))
        new_c = store_activity(con, events["completed"], events["updated"], events["deleted"])
        changed = update_misses(con, now)
        db.set_setting(con, "td_activity_since", iso(now))
        db.set_setting(con, "td_last_sync", iso(now))
        db.set_setting(con, "td_last_error", "")
        result = {"open_tasks": open_n, "new_completions": new_c, "miss_changes": changed}
        db.set_setting(con, "td_last_result", json.dumps(result))
    return result


def main(argv):
    cmd = argv[1] if len(argv) > 1 else "run"
    if cmd not in ("run", "sync"):
        print(__doc__)
        return 64
    try:
        r = sync()
        print(json.dumps({"event": "todoist_sync", **r}))
    except Exception as e:
        db.init()
        with db.tx() as con:
            db.set_setting(con, "td_last_error", f"{now_utc():%d %b %H:%M} UTC: {str(e)[:300]}")
        print(json.dumps({"event": "todoist_sync_failed", "error": str(e)[:300]}))
        if cmd == "sync":
            return 1
    if cmd == "run":
        from . import report
        report.run()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
