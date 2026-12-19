"""Questions the dashboard and the daily report ask of the Todoist copy."""
from datetime import datetime, timedelta

from .timeutil import day_start_utc, iso, now_utc, parse

STATUS_LABEL = {"open": "Still not done", "done_late": "Done late", "moved": "Date moved", "deleted": "Deleted"}


def names(con):
    """Todoist user id -> the name we show. Team names from People win over Todoist profile names."""
    out = {}
    # People Todoist no longer lists (left the workspace) still own old tasks.
    for q in ("SELECT DISTINCT responsible_uid FROM td_tasks", "SELECT DISTINCT by_uid FROM td_completions",
              "SELECT DISTINCT assigned_by_uid FROM td_tasks"):
        for r in con.execute(q):
            if r[0]:
                out[r[0]] = "Former member"
    out.update({r["uid"]: r["name"] for r in con.execute("SELECT uid, name FROM td_users")})
    for r in con.execute("SELECT todoist_id, name FROM people WHERE todoist_id IS NOT NULL"):
        out[r["todoist_id"]] = r["name"]
    return out


def team(con):
    """People to show, in name order. Hidden Todoist users and switched-off people are left out."""
    hidden = {r["todoist_id"] for r in con.execute("SELECT todoist_id FROM people WHERE active=0 AND todoist_id IS NOT NULL")}
    nm = names(con)
    rows = [r["uid"] for r in con.execute("SELECT uid FROM td_users WHERE hidden=0") if r["uid"] not in hidden]
    return sorted(rows, key=lambda u: nm.get(u, u).lower())


def projects(con):
    return {r["id"]: r for r in con.execute("SELECT * FROM td_projects")}


def _bounds(d1, d2):
    """India days [d1, d2) -> UTC strings."""
    return iso(day_start_utc(d1)), iso(day_start_utc(d2))


def next_day(d):
    return (datetime.strptime(d, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")


def counted_sql(alias="t"):
    return (f"COALESCE((SELECT monitored FROM td_projects p WHERE p.id={alias}.project_id),1)=1")


def misses(con, d1, d2, uid=None):
    q = ("SELECT m.*, t.state, t.due_string, t.assigned_at, t.assigned_by_uid, t.completed_at, t.completed_by_uid, t.priority "
         "FROM td_misses m LEFT JOIN td_tasks t ON t.id=m.task_id "
         f"WHERE m.due_day>=? AND m.due_day<? AND {counted_sql('m')}")
    args = [d1, d2]
    if uid == "-":
        q += " AND m.responsible_uid IS NULL"
    elif uid:
        q += " AND m.responsible_uid=?"
        args.append(uid)
    return con.execute(q + " ORDER BY m.due_end DESC", args).fetchall()


def completions(con, d1, d2, uid=None):
    a, b = _bounds(d1, d2)
    q = ("SELECT c.*, t.assigned_at, t.assigned_by_uid, t.added_at, t.due_string FROM td_completions c "
         f"LEFT JOIN td_tasks t ON t.id=c.task_id WHERE c.at>=? AND c.at<? AND {counted_sql('c')}")
    args = [a, b]
    if uid:
        q += " AND COALESCE(c.responsible_uid, c.by_uid)=?"
        args.append(uid)
    return con.execute(q + " ORDER BY c.at DESC", args).fetchall()


def open_overdue(con, uid=None):
    q = ("SELECT m.*, t.due_string, t.assigned_at, t.assigned_by_uid, t.priority FROM td_misses m "
         f"JOIN td_tasks t ON t.id=m.task_id WHERE m.outcome='open' AND t.state='open' AND {counted_sql('m')}")
    args = []
    if uid:
        q += " AND m.responsible_uid=?"
        args.append(uid)
    return con.execute(q + " ORDER BY m.due_end", args).fetchall()


def due_open(con, d1, d2, uid=None):
    """Open tasks due in the period that have not passed their due time yet."""
    q = ("SELECT t.* FROM td_tasks t WHERE t.state='open' AND t.due_date>=? AND t.due_date<? AND t.due_end>=? "
         f"AND {counted_sql()} AND t.responsible_uid IS NOT NULL")
    args = [d1, d2, iso(now_utc())]
    if uid:
        q += " AND t.responsible_uid=?"
        args.append(uid)
    return con.execute(q + " ORDER BY t.due_end", args).fetchall()


def assigned_in(con, d1, d2, uid=None):
    a, b = _bounds(d1, d2)
    q = f"SELECT t.* FROM td_tasks t WHERE t.assigned_at>=? AND t.assigned_at<? AND t.responsible_uid IS NOT NULL AND {counted_sql()}"
    args = [a, b]
    if uid:
        q += " AND t.responsible_uid=?"
        args.append(uid)
    return con.execute(q + " ORDER BY t.assigned_at DESC", args).fetchall()


def summary(con, d1, d2):
    """Per person for India days [d1, d2): given, due, done (on time / late), missed, still overdue now."""
    rows = {}

    def row(uid):
        return rows.setdefault(uid or "-", {"uid": uid or "-", "given": 0, "done": 0, "on_time": 0, "late": 0,
                                            "missed": 0, "missed_open": 0, "overdue_now": 0, "due_left": 0,
                                            "by_script": 0})

    for u in team(con):
        row(u)
    for t in assigned_in(con, d1, d2):
        row(t["responsible_uid"])["given"] += 1
    for c in completions(con, d1, d2):
        r = row(c["responsible_uid"] or c["by_uid"])
        r["done"] += 1
        if c["on_time"] == 1:
            r["on_time"] += 1
        elif c["on_time"] == 0:
            r["late"] += 1
        if c["via"] == "script":
            r["by_script"] += 1
    for m in misses(con, d1, d2):
        r = row(m["responsible_uid"])
        r["missed"] += 1
        if m["outcome"] == "open":
            r["missed_open"] += 1
    for m in open_overdue(con):
        row(m["responsible_uid"])["overdue_now"] += 1
    for t in due_open(con, d1, d2):
        row(t["responsible_uid"])["due_left"] += 1
    due_on_time = {}
    for c in con.execute(f"SELECT COALESCE(c.responsible_uid, c.by_uid) AS u, COUNT(*) AS n FROM td_completions c "
                         f"WHERE c.on_time=1 AND c.due_day>=? AND c.due_day<? AND {counted_sql('c')} GROUP BY 1", (d1, d2)):
        due_on_time[c["u"] or "-"] = c["n"]
    for r in rows.values():
        # On time = ticked by the due time, out of everything that fell due in the period.
        base = due_on_time.get(r["uid"], 0) + r["missed"]
        r["on_time_pct"] = round(100 * due_on_time.get(r["uid"], 0) / base) if base else None
    return rows


def overdue_days(due_end):
    d = now_utc() - parse(due_end)
    return max(0, d.days)
