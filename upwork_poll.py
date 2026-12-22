"""Lists IFA's Upwork rooms from the Upwork agent's database (read only; the agent does the Upwork sync)."""
import os, sqlite3
from common import db, run, upsert_place

AGENT_DB = os.environ.get("UPWORK_AGENT_DB", "/opt/upwork-agent/data/agent.db")

def main():
    con = db()
    try:
        a = sqlite3.connect(f"file:{AGENT_DB}?mode=ro", uri=True, timeout=30)
        synced = a.execute("SELECT max(synced_at) FROM rooms").fetchone()[0]
        n = 0
        for r in a.execute("SELECT r.room_id, r.inbox, r.name, r.topic, r.last_message_at, r.last_from_us, r.last_sender, r.stage, "
                           "(SELECT count(*) FROM messages m WHERE m.room_id=r.room_id) FROM rooms r"):
            kind = "hiring" if r[1] == "hiring" else "clients"
            upsert_place(con, "upwork", r[0], r[2] or r[0], kind, r[4],
                         {"topic": r[3], "last_from_us": bool(r[5]), "last_sender": r[6], "stage": r[7], "messages": r[8]})
            n += 1
        con.execute("INSERT OR REPLACE INTO state(k,v) VALUES('upwork_synced_at',?)", (synced,))
        run(con, "upwork", True, f"{n} rooms; Upwork agent last synced {synced} UTC")
    except Exception as e:
        run(con, "upwork", False, e); con.commit(); raise
    con.commit(); con.close()

if __name__ == "__main__":
    main()
