"""Daily Telegram report: what was missed yesterday, company-wide and per person.

The bot only sends to chats an admin switched on in Settings. Anyone can message the bot;
that only adds the chat to the list, it does not give them reports.
"""
import html
import json
import os
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

from . import db, monitor
from .timeutil import IST, now_utc

TG_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
DASH = os.environ.get("MONITORING_HOST", "")
MAX_PER_PERSON = 12


def tg(method, **params):
    if not TG_TOKEN:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is not set on the server")
    data = urllib.parse.urlencode(params).encode()
    with urllib.request.urlopen(f"https://api.telegram.org/bot{TG_TOKEN}/{method}", data=data, timeout=30) as r:
        return json.load(r)


def poll_chats():
    """Reads new messages to the bot and remembers the chats. Replies to /start with the chat's status."""
    with db.tx() as con:
        offset = int(db.setting(con, "tg_offset") or 0)
    res = tg("getUpdates", offset=offset, timeout=0, allowed_updates=json.dumps(["message", "my_chat_member"]))
    replies = []
    with db.tx() as con:
        for u in res.get("result", []):
            offset = max(offset, u["update_id"] + 1)
            msg = u.get("message") or (u.get("my_chat_member") or {})
            chat = msg.get("chat") or {}
            if not chat.get("id"):
                continue
            title = chat.get("title") or " ".join(x for x in (chat.get("first_name"), chat.get("last_name")) if x) \
                or chat.get("username") or str(chat["id"])
            con.execute("INSERT INTO tg_chats(chat_id,title,kind) VALUES(?,?,?) "
                        "ON CONFLICT(chat_id) DO UPDATE SET title=excluded.title",
                        (str(chat["id"]), title[:120], chat.get("type", "")))
            text = (msg.get("text") or "").strip().lower()
            if text.startswith("/start") or text.startswith("/status"):
                on = con.execute("SELECT reports FROM tg_chats WHERE chat_id=?", (str(chat["id"]),)).fetchone()["reports"]
                replies.append((chat["id"], "Daily reports are on for this chat." if on else
                                "Hi, this is the IFA monitoring bot. Anmol can switch on daily reports for this chat "
                                "in the monitoring dashboard, under Settings."))
        db.set_setting(con, "tg_offset", offset)
    for chat_id, text in replies:
        try:
            tg("sendMessage", chat_id=chat_id, text=text)
        except Exception:
            pass


def _day_label(day):
    return datetime.strptime(day, "%Y-%m-%d").strftime("%a %-d %b")


def build(day):
    """Report text (Telegram HTML) for one India day."""
    e = html.escape
    with db.tx() as con:
        nm = monitor.names(con)
        projs = monitor.projects(con)
        nxt = monitor.next_day(day)
        miss = monitor.misses(con, day, nxt)
        done = monitor.completions(con, day, nxt)
        stats = monitor.summary(con, day, nxt)
        overdue = monitor.open_overdue(con)
    late = sum(1 for c in done if c["on_time"] == 0)
    lines = [f"<b>IFA daily report · {_day_label(day)}</b>",
             f"Missed: <b>{len(miss)}</b> · Completed: <b>{len(done)}</b>" + (f" ({late} late)" if late else "")
             + f" · Overdue right now: <b>{len(overdue)}</b>", ""]
    if not miss:
        lines.append("Nothing was missed. Every task due that day was done on time.")
    by = {}
    for m in miss:
        by.setdefault(m["responsible_uid"] or "-", []).append(m)
    order = sorted(by, key=lambda u: (-len(by[u]), nm.get(u, "Not assigned").lower()))
    for u in order:
        who = nm.get(u, "Former member") if u != "-" else "Not assigned"
        s = stats.get(u, {})
        lines.append(f"<b>{e(who)}</b> missed {len(by[u])} · done {s.get('done', 0)}")
        for m in by[u][:MAX_PER_PERSON]:
            proj = projs.get(m["project_id"])
            status = {"open": "not done", "done_late": "done late", "moved": "date moved", "deleted": "deleted"}[m["outcome"]]
            lines.append(f"  ✗ {e(m['content'][:90])}" + (f" <i>({e(proj['name'][:40])})</i>" if proj else "")
                         + f" · {status}")
        if len(by[u]) > MAX_PER_PERSON:
            lines.append(f"  … and {len(by[u]) - MAX_PER_PERSON} more")
        lines.append("")
    clean = [nm.get(u, u) for u, s in stats.items() if u != "-" and u not in by and s["done"]]
    if clean:
        lines.append("Nothing missed: " + e(", ".join(sorted(clean))))
    if DASH:
        lines.append(f'\n<a href="https://{DASH}/admin?day={day}">Open the full report</a>')
    text = "\n".join(lines)
    return text[:4000] + ("\n…" if len(text) > 4000 else "")


def send(day, chat_ids=None):
    with db.tx() as con:
        if chat_ids is None:
            chat_ids = [r["chat_id"] for r in con.execute("SELECT chat_id FROM tg_chats WHERE reports=1")]
    if not chat_ids:
        return 0
    text = build(day)
    for c in chat_ids:
        tg("sendMessage", chat_id=c, text=text, parse_mode="HTML", disable_web_page_preview="true")
    return len(chat_ids)


def report_due(con, now=None):
    """The day to report on, if the report time has passed and it has not gone out yet."""
    now = (now or now_utc()).astimezone(IST)
    hh, mm = map(int, (db.setting(con, "report_time") or "09:30").split(":"))
    if (now.hour, now.minute) < (hh, mm):
        return None
    day = (now - timedelta(days=1)).strftime("%Y-%m-%d")
    return None if db.setting(con, "report_last_day") >= day else day


def run():
    if not TG_TOKEN:
        return
    try:
        poll_chats()
    except Exception as ex:
        print(json.dumps({"event": "telegram_poll_failed", "error": str(ex)[:200]}))
    with db.tx() as con:
        day = report_due(con)
        ok_sync = not db.setting(con, "td_last_error")
    if not day or not ok_sync:
        return
    try:
        n = send(day)
        with db.tx() as con:
            db.set_setting(con, "report_last_day", day)
        print(json.dumps({"event": "daily_report_sent", "day": day, "chats": n}))
    except Exception as ex:
        print(json.dumps({"event": "daily_report_failed", "error": str(ex)[:200]}))
