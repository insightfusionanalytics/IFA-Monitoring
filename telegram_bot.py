"""Keeps the monitoring bot listening: saves group messages as before, and answers commands at once (commands.py).
It writes only in the one connected team group and in private chats, never in another group."""
import json, re, time, urllib.error, urllib.parse, urllib.request
import commands, telegram_poll as P

QUIET = {"parse_mode": "HTML", "link_preview_options": {"is_disabled": True}}


def tg(method, **p):
    req = urllib.request.Request(P.API + method, data=urllib.parse.urlencode({k: json.dumps(v) if isinstance(v, (dict, list)) else v for k, v in p.items()}).encode())
    try:
        with urllib.request.urlopen(req, timeout=40) as r: return json.load(r)
    except urllib.error.HTTPError as e: print(method, e.code, e.read()[:200], flush=True)


def is_connect(m): return bool(re.fullmatch(r"/connect(@\w+)?", (m.get("text") or "").strip(), re.I))


def wants(con, u):
    """Is this for the bot? Everything else in groups is only saved, as before."""
    if "callback_query" in u: return True
    m = u.get("message") or {}; chat = m.get("chat") or {}
    if chat.get("type") == "private": return True
    if (m.get("from") or {}).get("is_bot") and not m.get("sender_chat"): return False
    if is_connect(m): return True
    if str(chat.get("id")) != commands.group(con): return False
    if m.get("migrate_to_chat_id"):          # Telegram gives a group a new number when it is upgraded
        con.execute("INSERT OR REPLACE INTO state(k,v) VALUES('cmd_group',?)", (str(m["migrate_to_chat_id"]),)); return False
    return commands.is_command(m.get("text"))


def handle(u):
    try:
        if q := u.get("callback_query"):
            m = q.get("message"); yes, tok = (q.get("data") or "n:").split(":", 1); me = str(q["from"]["id"]); own = commands.pending_for(tok)
            if own and own != me: return tg("answerCallbackQuery", callback_query_id=q["id"], text="Only the person who sent the command can answer this.", show_alert=True)
            tg("answerCallbackQuery", callback_query_id=q["id"])
            if not m: return
            chat = m["chat"]; con = commands.db(); grp = commands.group(con); who = commands.team_name(con, q["from"]); con.close()
            if chat["type"] != "private" and str(chat["id"]) != grp: return
            tg("editMessageReplyMarkup", chat_id=chat["id"], message_id=m["message_id"], reply_markup={"inline_keyboard": []})       # no second tap
            text = commands.answer(me, tok, yes == "y"); by = f"\n\n👤 {commands.E(who)}" if chat["type"] != "private" else ""
            tg("editMessageText", chat_id=chat["id"], message_id=m["message_id"], text=text[:3900] + by, **QUIET)
            if chat["type"] == "private" and grp and "✅" in text:       # the group sees every change, also one made in a private chat
                tg("sendMessage", chat_id=grp, text=f"👤 {commands.E(who)}, in the private chat:\n" + text.split("\nThe flag closes")[0][:3800], **QUIET)
            return
        m = u["message"]; chat = m["chat"]; f = m.get("from") or {}; name = None
        if chat["type"] != "private":
            if m.get("sender_chat"): return tg("sendMessage", chat_id=chat["id"], text="I can not see who you are, because you write as an anonymous admin. Please turn that off and send it again.")
            con = commands.db(); commands.setup(con)
            if is_connect(m):
                text = commands.connect(con, chat, f); con.commit(); con.close()
                return tg("sendMessage", chat_id=chat["id"], text=text, **QUIET)
            name = commands.team_name(con, f); con.close()
        elif not m.get("text"): return tg("sendMessage", chat_id=chat["id"], text="Please send the command as text. Send help to see what I can do.")
        text, tok = commands.message(f["id"], m["text"][:600], name)
        more = {"reply_markup": {"inline_keyboard": [[{"text": "Yes", "callback_data": "y:" + tok}, {"text": "No", "callback_data": "n:" + tok}]]}} if tok else {}
        if name: more["reply_parameters"] = {"message_id": m["message_id"], "allow_sending_without_reply": True}
        tg("sendMessage", chat_id=chat["id"], text=text[:4000], **QUIET, **more)
    except Exception as e:
        print("command failed:", type(e).__name__, str(e)[:200], flush=True)
        chat = (u.get("message") or (u.get("callback_query") or {}).get("message") or {}).get("chat", {}).get("id")
        if chat: tg("sendMessage", chat_id=chat, text="Something went wrong. Please check the card in Todoist before you send it again.")


if __name__ == "__main__":
    while True:
        try: P.main(wait=25, on_private=handle, wants=wants)
        except Exception as e:
            print("poll failed:", type(e).__name__, str(e)[:150], flush=True); time.sleep(20)
