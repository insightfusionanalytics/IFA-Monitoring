"""Saves new messages from the IFA Telegram groups that @ifa_monitoring_bot is in.
Run every few minutes: Telegram keeps undelivered bot updates for 24 hours only."""
import json, os, urllib.error, urllib.request, urllib.parse
from datetime import datetime, timezone
from common import db, run, mask, upsert_place

TOKEN = os.environ["TELEGRAM_MONITOR_BOT_TOKEN"]
API = f"https://api.telegram.org/bot{TOKEN}/"

def call(method, **params):
    url = API + method + "?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "ifa-collector"}), timeout=40) as r:
        d = json.load(r)
    if not d.get("ok"):
        raise RuntimeError(d.get("description", "telegram error"))
    return d["result"]

def can_see(con):
    """27 Dec: proof that the bot can read the groups, so quiet groups are not taken for a broken feed.
    Privacy mode must be off and the bot must still be in every group. Messages of other bots never reach a bot (Telegram's rule)."""
    me = call("getMe")
    if not me.get("can_read_all_group_messages"): return "privacy mode is on, the bot only sees commands"
    out = []
    for cid, title in con.execute("SELECT chat_id, title FROM tg_chats WHERE COALESCE(bot_status,'') NOT IN ('left','kicked')").fetchall():
        try: ok = call("getChatMember", chat_id=cid, user_id=me["id"])["status"] in ("member", "administrator", "creator")
        except urllib.error.HTTPError as e:
            if e.code not in (400, 403): raise
            ok = False
        if not ok: out.append(title or str(cid))
    return "the bot is not in: " + ", ".join(out) if out else "ok"

def name(u):
    return " ".join(x for x in (u.get("first_name"), u.get("last_name")) if x) or u.get("username") or str(u.get("id"))

def text_of(m):
    if m.get("text"): return m["text"]
    kinds = [k for k in ("document", "photo", "video", "voice", "audio", "sticker", "poll", "contact", "location") if k in m]
    label = "[" + (kinds[0] if kinds else "other") + "]"
    if "document" in m: label = f"[file: {m['document'].get('file_name', '')}]"
    return (label + " " + (m.get("caption") or "")).strip()

def main(wait=0, on_private=None):
    """Read what is new and stop. telegram_bot.py keeps it running, so commands are answered at once."""
    con = db()
    row = con.execute("SELECT v FROM state WHERE k='tg_offset'").fetchone()
    offset = int(row[0]) if row else 0
    total = 0
    try:
        while True:
            ups = call("getUpdates", offset=offset, timeout=wait, limit=100,
                       allowed_updates=json.dumps(["message", "edited_message", "my_chat_member", "callback_query"]))
            wait = 0
            if not ups: break
            for u in ups:
                offset = u["update_id"] + 1
                if on_private and ("callback_query" in u or (u.get("message") or {}).get("chat", {}).get("type") == "private"):
                    con.execute("INSERT OR REPLACE INTO state(k,v) VALUES('tg_offset',?)", (str(offset),)); con.commit()      # a command runs once, also after a restart
                    on_private(u); continue
                if "my_chat_member" in u:
                    c = u["my_chat_member"]["chat"]
                    con.execute("INSERT INTO tg_chats(chat_id,title,bot_status) VALUES(?,?,?) ON CONFLICT(chat_id) DO UPDATE SET "
                                "title=excluded.title, bot_status=excluded.bot_status, updated_at=datetime('now')",
                                (c["id"], c.get("title"), u["my_chat_member"]["new_chat_member"]["status"]))
                    continue
                m = u.get("message") or u.get("edited_message")
                if not m or m["chat"]["type"] not in ("group", "supergroup"): continue
                c, f = m["chat"], m.get("from", {})
                con.execute("INSERT INTO tg_chats(chat_id,title,bot_status) VALUES(?,?,'member') ON CONFLICT(chat_id) DO UPDATE SET title=excluded.title",
                            (c["id"], c.get("title")))
                if m.get("new_chat_members") or m.get("left_chat_member") or m.get("group_chat_created"): continue
                con.execute("INSERT OR REPLACE INTO tg_messages(chat_id,msg_id,chat_title,from_id,from_name,is_bot,time,text,reply_to) "
                            "VALUES(?,?,?,?,?,?,?,?,?)",
                            (c["id"], m["message_id"], c.get("title"), f.get("id"), name(f), 1 if f.get("is_bot") else 0,
                             datetime.fromtimestamp(m["date"], timezone.utc).isoformat(), mask(text_of(m)),
                             (m.get("reply_to_message") or {}).get("message_id")))
                total += 1
            con.execute("INSERT OR REPLACE INTO state(k,v) VALUES('tg_offset',?)", (str(offset),))
            con.commit()
        last = con.execute("SELECT v FROM state WHERE k='tg_see_at'").fetchone()
        now = datetime.now(timezone.utc)
        if not last or (now - datetime.fromisoformat(last[0])).total_seconds() > 1500:       # every 25 min is enough
            con.execute("INSERT OR REPLACE INTO state(k,v) VALUES('tg_see',?)", (can_see(con),))
            con.execute("INSERT OR REPLACE INTO state(k,v) VALUES('tg_see_at',?)", (now.isoformat(),))
        for c in con.execute("SELECT t.chat_id, t.title, t.bot_status, (SELECT max(time) FROM tg_messages m WHERE m.chat_id=t.chat_id) "
                             "FROM tg_chats t").fetchall():
            title = c[1] or str(c[0])
            kind = "client" if " - Client - " in f" {title} " or title.startswith("IFA - Client") else "internal"
            upsert_place(con, "telegram", c[0], title, kind, c[3], {"bot_status": c[2]})
        run(con, "telegram", True, f"{total} messages saved")
    except Exception as e:
        run(con, "telegram", False, e)
        con.commit(); raise
    con.commit(); con.close()

if __name__ == "__main__":
    main()
