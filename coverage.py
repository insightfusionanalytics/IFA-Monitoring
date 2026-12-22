"""Works out what the monitoring system is and is not reading: source health and the master list of places."""
import json, os
from datetime import datetime, timedelta, timezone
from common import db, INACTIVE_DAYS, MONITOR_START

HERE = os.path.dirname(os.path.abspath(__file__))
EXPECTED = json.load(open(os.path.join(HERE, "checklist_places.json")))

PLATFORMS = [("whatsapp", "WhatsApp"), ("telegram", "Telegram"), ("todoist", "Todoist"), ("upwork", "Upwork")]
KINDS = {
    "whatsapp": [("client", "Client"), ("hiring", "Hiring"), ("internal", "Internal team"), ("not_ifa", "Not IFA work")],
    "telegram": [("client", "Client"), ("project", "Project"), ("internal", "Internal team"), ("not_ifa", "Not IFA work")],
    "todoist":  [("project", "Watched"), ("template", "Template or demo"), ("not_ifa", "Not IFA work")],
    "upwork":   [("clients", "Client"), ("hiring", "Applicant"), ("not_ifa", "Not IFA work")],
}
# how often each source must report, in minutes, before it counts as down
EXPECT_MIN = {"whatsapp": 75, "telegram": 15, "todoist": 30, "upwork": 30}
UPWORK_AGENT_MAX_H = 3

def _t(s):
    if not s: return None
    s = str(s).replace(" ", "T")
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)

def ago(s, now=None):
    d = _t(s)
    if not d: return "never"
    m = int(((now or datetime.now(timezone.utc)) - d).total_seconds() // 60)
    if m < 1: return "just now"
    if m < 60: return f"{m} min ago"
    if m < 48 * 60: return f"{m // 60} h ago"
    return f"{m // 1440} days ago"

def health(con, now):
    out = []
    runs = {r["source"]: r for r in con.execute("SELECT * FROM runs")}
    for p, label in PLATFORMS:
        r = runs.get(p)
        ok, why = True, ""
        if not r:
            ok, why = False, "Nothing received yet"
        elif not r["ok"]:
            ok, why = False, f"Last try failed: {r['detail']}"
        elif (now - _t(r["at"])).total_seconds() > EXPECT_MIN[p] * 60:
            ok, why = False, f"Nothing received for {ago(r['at'], now)[:-4]}; expected every {EXPECT_MIN[p] if p != 'whatsapp' else 30} min"
        if ok and p == "upwork":
            s = con.execute("SELECT v FROM state WHERE k='upwork_synced_at'").fetchone()
            if not s or not _t(s[0]) or (now - _t(s[0])).total_seconds() > UPWORK_AGENT_MAX_H * 3600:
                ok, why = False, f"The Upwork agent has not synced since {ago(s[0] if s else None, now)}"
        if ok and p == "whatsapp":
            lst = con.execute("SELECT v FROM state WHERE k='wa_places_at'").fetchone()
            if not lst:
                ok, why = False, "Messages arrive, but the chat list does not: reload the updated Chrome extension"
        out.append({"platform": p, "label": label, "ok": ok, "why": why,
                    "at": r["at"] if r else None, "ago": ago(r["at"], now) if r else "never",
                    "detail": r["detail"] if r else ""})
    return out

def places(con, now):
    """Every place on every platform with its status. Status decides whether the system checks it."""
    cut_inactive = now - timedelta(days=INACTIVE_DAYS)
    today = now.strftime("%Y-%m-%d")
    wa_counts = {}
    for r in con.execute("SELECT COALESCE(chat_id, 'name:' || group_name) k, count(*) n, "
                         "sum(CASE WHEN substr(time,1,10)=? THEN 1 ELSE 0 END) t FROM wa_messages GROUP BY 1", (today,)):
        wa_counts[r["k"]] = (r["n"], r["t"])
    tg_counts = {str(r["chat_id"]): (r["n"], r["t"]) for r in con.execute(
        "SELECT chat_id, count(*) n, sum(CASE WHEN substr(time,1,10)=? THEN 1 ELSE 0 END) t FROM tg_messages GROUP BY 1", (today,))}
    base = {r[0]: _t(r[1]) for r in con.execute("SELECT platform, min(first_seen) FROM places GROUP BY 1")}
    wa_list = con.execute("SELECT v FROM state WHERE k='wa_places_at'").fetchone()
    wa_list_at = _t(wa_list[0]) if wa_list else None
    rows = []
    for r in con.execute("SELECT * FROM places ORDER BY platform, name COLLATE NOCASE"):
        info = json.loads(r["info"] or "{}")
        kind = r["kind"] or r["auto_kind"]
        p = r["platform"]
        last = _t(r["last_activity"])
        n_all = n_today = None
        if p == "whatsapp":
            n_all, n_today = wa_counts.get(r["key"], wa_counts.get("name:" + (r["name"] or ""), (0, 0)))
        elif p == "telegram":
            n_all, n_today = tg_counts.get(r["key"], (0, 0))
        elif p == "upwork":
            n_all = info.get("messages")
        if kind in ("not_ifa", "archived", "template"):
            status = ("off", {"not_ifa": "Not IFA work", "archived": "Archived in Todoist", "template": "Template or demo, left out"}[kind])
        elif kind in ("unsorted", None, "", "other", "direct"):
            if not last or last < cut_inactive:
                status = ("quiet", f"Inactive, not sorted (no message in {INACTIVE_DAYS} days)")
            else:
                status = ("decide", "Needs a decision")
        elif p == "telegram" and info.get("bot_status") in ("left", "kicked"):
            status = ("bad", "Not being read: bot removed")
        elif p == "whatsapp" and wa_list_at and _t(r["last_seen"]) and (wa_list_at - _t(r["last_seen"])).total_seconds() > 3600:
            status = ("bad", "No longer in WhatsApp's chat list")
        elif p == "telegram" and not last:
            status = ("ok", "Reading, no messages since the bot joined")
        elif p == "todoist":
            status = ("ok", "Reading") if info.get("open_tasks") else ("quiet", "Reading, no open tasks")
        elif not last or last < cut_inactive:
            status = ("quiet", f"Inactive, no message in {INACTIVE_DAYS} days")
        else:
            status = ("ok", "Reading")
        new = bool(base.get(p) and _t(r["first_seen"]) and (_t(r["first_seen"]) - base[p]).total_seconds() > 3600
                   and (now - _t(r["first_seen"])).days < 7)
        rows.append({"platform": p, "key": r["key"], "name": r["name"], "kind": kind, "auto_kind": r["auto_kind"],
                     "set_by_admin": bool(r["kind"]), "status": status[0], "status_text": status[1], "new": new,
                     "last": r["last_activity"], "last_ago": ago(r["last_activity"], now) if r["last_activity"] else "no messages",
                     "n_all": n_all, "n_today": n_today, "open_tasks": info.get("open_tasks"), "info": info})
    return rows

def expected(rows):
    out = []
    for e in EXPECTED:
        m = e["match"]
        if e.get("skip"):
            out.append({**e, "state": "off", "text": e["skip"], "found": []}); continue
        mine = [r for r in rows if r["platform"] == e["platform"]]
        if "title" in m:
            hit = [r for r in mine if m["title"].lower() in (r["name"] or "").lower()]
        else:
            hit = [r for r in mine if r["kind"] == m["kind"]]
        reading = [r for r in hit if r["status"] in ("ok", "quiet")]
        if not hit and "count" in m:
            state, text = "decide", f"None marked as {m['kind']} yet: mark {m['count']} below"
        elif not hit:
            state, text = "bad", "Not found: nothing is reading this"
        elif "count" in m and len(hit) != m["count"]:
            state, text = "decide", f"Checklist says {m['count']}, found {len(hit)}: confirm which"
        elif not reading:
            state, text = "bad", "Found but not being read"
        else:
            state, text = "ok", f"Reading {len(reading)} place{'s' if len(reading) != 1 else ''}"
        out.append({**e, "state": state, "text": text, "found": [h["name"] for h in hit]})
    return out

def summary(con=None):
    own = con is None
    con = con or db()
    now = datetime.now(timezone.utc)
    h = health(con, now)
    rows = places(con, now)
    exp = expected(rows)
    since = MONITOR_START
    counts = {
        "whatsapp": con.execute("SELECT count(*) FROM wa_messages WHERE time>=?", (since,)).fetchone()[0],
        "telegram": con.execute("SELECT count(*) FROM tg_messages WHERE time>=?", (since,)).fetchone()[0],
        "todoist": con.execute("SELECT count(*) FROM td_items WHERE checked=0 AND is_deleted=0").fetchone()[0],
        "upwork": sum((r["n_all"] or 0) for r in rows if r["platform"] == "upwork"),
    }
    tot = {
        "sources_ok": sum(x["ok"] for x in h), "sources": len(h),
        "reading": sum(r["status"] in ("ok", "quiet") for r in rows),
        "active": sum(r["status"] == "ok" for r in rows),
        "decide": sum(r["status"] == "decide" for r in rows),
        "bad": sum(r["status"] == "bad" for r in rows),
        "off": sum(r["status"] == "off" for r in rows),
        "places": len(rows),
        "expected_ok": sum(e["state"] == "ok" for e in exp), "expected": sum(e["state"] != "off" for e in exp),
        "checks_covered": sum(e["checks"] for e in exp if e["state"] == "ok"), "checks": sum(e["checks"] for e in exp if e["state"] != "off"),
    }
    if own: con.close()
    return {"now": now, "health": h, "rows": rows, "expected": exp, "counts": counts, "tot": tot}
