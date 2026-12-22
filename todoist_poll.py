"""Saves IFA's Todoist projects, open tasks and people. Incremental Sync API reads; a full read every 6 hours.
The token is shared with other IFA automations, so this stays light and waits when Todoist says it is busy."""
import json, os, time, urllib.request, urllib.error, urllib.parse
from common import db, run, upsert_place, now_iso, mask

TOKEN = os.environ["TODOIST_API_TOKEN"]
URL = "https://api.todoist.com/api/v1/sync"
FULL_EVERY = 6 * 3600

def sync(token):
    body = urllib.parse.urlencode({"sync_token": token,
                                   "resource_types": json.dumps(["projects", "items", "sections", "notes", "project_notes", "collaborators", "user"])}).encode()
    for attempt in range(8):
        req = urllib.request.Request(URL, data=body, headers={"Authorization": f"Bearer {TOKEN}", "User-Agent": "ifa-collector"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 7:   # the token is shared with other IFA automations: wait our turn
                time.sleep(min(int(e.headers.get("Retry-After") or 15), 90) + 2 + attempt * 3); continue
            raise

def fetch_completed(con):
    """Tasks completed since monitoring started (each completion of a repeating task counts once)."""
    from common import MONITOR_START
    cursor, until = None, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 3600))
    for _ in range(20):
        q = {"since": MONITOR_START + "T00:00:00Z", "until": until, "limit": 200}
        if cursor: q["cursor"] = cursor
        req = urllib.request.Request("https://api.todoist.com/api/v1/tasks/completed/by_completion_date?" + urllib.parse.urlencode(q),
                                     headers={"Authorization": f"Bearer {TOKEN}", "User-Agent": "ifa-collector"})
        with urllib.request.urlopen(req, timeout=60) as r:
            d = json.load(r)
        for i in d.get("items", []):
            con.execute("INSERT OR IGNORE INTO td_completed(task_id,project_id,content,completed_at,user_id) VALUES(?,?,?,?,?)",
                        (i.get("id") or i.get("task_id"), i.get("project_id"), i.get("content"), i.get("completed_at"), i.get("completed_by_uid") or i.get("user_id")))
        cursor = d.get("next_cursor")
        if not cursor: break

def main():
    con = db()
    st = dict(con.execute("SELECT k, v FROM state WHERE k IN ('td_sync_token','td_last_full')").fetchall())
    full = not st.get("td_sync_token") or time.time() - float(st.get("td_last_full") or 0) > FULL_EVERY
    try:
        d = sync("*" if full else st["td_sync_token"])
        if full:
            con.execute("UPDATE td_items SET is_deleted=1 WHERE checked=0")   # anything not returned by a full read is gone or done
        for p in d.get("projects", []):
            con.execute("INSERT OR REPLACE INTO td_projects(id,name,parent_id,is_archived,is_deleted,updated_at) VALUES(?,?,?,?,?,?)",
                        (p["id"], p["name"], p.get("parent_id"), int(bool(p.get("is_archived"))), int(bool(p.get("is_deleted"))), p.get("updated_at")))
        for u in d.get("collaborators", []):
            con.execute("INSERT OR REPLACE INTO td_users(id,name,email) VALUES(?,?,?)", (u["id"], u.get("full_name"), u.get("email")))
        if d.get("user"):
            u = d["user"]; con.execute("INSERT OR REPLACE INTO td_users(id,name,email) VALUES(?,?,?)", (u["id"], u.get("full_name"), u.get("email")))
        for i in d.get("items", []):
            due = i.get("due") or {}
            con.execute("INSERT OR REPLACE INTO td_items(id,project_id,section_id,parent_id,content,responsible_uid,added_by_uid,priority,"
                        "due_date,due_string,is_recurring,checked,is_deleted,added_at,updated_at,completed_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (i["id"], i.get("project_id"), i.get("section_id"), i.get("parent_id"), i.get("content"), i.get("responsible_uid"),
                         i.get("added_by_uid"), i.get("priority"), due.get("date"), due.get("string"), int(bool(due.get("is_recurring"))),
                         int(bool(i.get("checked"))), int(bool(i.get("is_deleted"))), i.get("added_at"), i.get("updated_at"), i.get("completed_at")))
        for i in d.get("items", []):
            con.execute("UPDATE td_items SET labels=?, description=?, deadline=? WHERE id=?", (json.dumps(i.get("labels") or []), mask(i.get("description") or "")[:4000],
                        (i.get("deadline") or {}).get("date"), i["id"]))
        for s in d.get("sections", []):
            con.execute("INSERT OR REPLACE INTO td_sections(id,project_id,name,is_deleted) VALUES(?,?,?,?)",
                        (s["id"], s.get("project_id"), s.get("name"), int(bool(s.get("is_deleted")))))
        for n in d.get("notes", []) + d.get("project_notes", []):
            con.execute("INSERT OR REPLACE INTO td_notes(id,item_id,project_id,posted_uid,content,posted_at,is_deleted) VALUES(?,?,?,?,?,?,?)",
                        (n["id"], n.get("item_id"), n.get("project_id"), n.get("posted_uid"), mask(n.get("content")),
                         n.get("posted_at"), int(bool(n.get("is_deleted")))))
        con.execute("INSERT OR REPLACE INTO state(k,v) VALUES('td_sync_token',?)", (d["sync_token"],))
        if full:
            con.execute("INSERT OR REPLACE INTO state(k,v) VALUES('td_last_full',?)", (str(time.time()),))
        for p in con.execute("SELECT p.id, p.name, p.is_archived, p.is_deleted, "
                             "(SELECT count(*) FROM td_items i WHERE i.project_id=p.id AND i.checked=0 AND i.is_deleted=0), "
                             "(SELECT max(updated_at) FROM td_items i WHERE i.project_id=p.id) FROM td_projects p").fetchall():
            if p[3]:
                con.execute("DELETE FROM places WHERE platform='todoist' AND key=?", (p[0],)); continue
            upsert_place(con, "todoist", p[0], p[1], "archived" if p[2] else "project", p[5], {"open_tasks": p[4]})
        n = con.execute("SELECT count(*) FROM td_items WHERE checked=0 AND is_deleted=0").fetchone()[0]
        last_c = con.execute("SELECT v FROM state WHERE k='td_completed_at'").fetchone()
        if not last_c or time.time() - float(last_c[0]) > 3600:          # completed tasks: once an hour
            fetch_completed(con)
            con.execute("INSERT OR REPLACE INTO state(k,v) VALUES('td_completed_at',?)", (str(time.time()),))
        c = con.execute("SELECT count(*) FROM td_notes WHERE is_deleted=0").fetchone()[0]
        run(con, "todoist", True, f"{'full' if full else 'quick'} read; {len(d.get('items', []))} tasks changed; {n} open tasks; {c} comments")
    except Exception as e:
        busy = "429" in str(e)
        run(con, "todoist", False, "Todoist is busy (limit shared with other IFA automations); will retry in 10 min" if busy else e)
        con.commit()
        if not busy: raise
    con.commit(); con.close()

if __name__ == "__main__":
    main()
