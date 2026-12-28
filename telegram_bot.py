"""Keeps the monitoring bot listening: saves group messages as before, and answers commands in private chats at once (commands.py).
In groups it never writes anything."""
import json, sys, time, urllib.error, urllib.parse, urllib.request
import commands, telegram_poll as P


def tg(method, **p):
    req = urllib.request.Request(P.API + method, data=urllib.parse.urlencode({k: json.dumps(v) if isinstance(v, (dict, list)) else v for k, v in p.items()}).encode())
    try:
        with urllib.request.urlopen(req, timeout=40) as r: return json.load(r)
    except urllib.error.HTTPError as e: print(method, e.code, e.read()[:200], flush=True)


def handle(u):
    try:
        if q := u.get("callback_query"):
            tg("answerCallbackQuery", callback_query_id=q["id"]); m = q.get("message")
            if not m or m["chat"]["type"] != "private": return
            yes, tok = (q.get("data") or "n:").split(":", 1)
            tg("editMessageReplyMarkup", chat_id=m["chat"]["id"], message_id=m["message_id"], reply_markup={"inline_keyboard": []})       # no second tap
            text = commands.answer(q["from"]["id"], tok, yes == "y")
            return tg("editMessageText", chat_id=m["chat"]["id"], message_id=m["message_id"], text=text[:4000], parse_mode="HTML", link_preview_options={"is_disabled": True})
        m = u["message"]
        if not m.get("text"): return tg("sendMessage", chat_id=m["chat"]["id"], text="Please send the command as text. Send help to see what I can do.")
        text, tok = commands.message(m["from"]["id"], m["text"][:600])
        more = {"reply_markup": {"inline_keyboard": [[{"text": "Yes", "callback_data": "y:" + tok}, {"text": "No", "callback_data": "n:" + tok}]]}} if tok else {}
        tg("sendMessage", chat_id=m["chat"]["id"], text=text[:4000], parse_mode="HTML", link_preview_options={"is_disabled": True}, **more)
    except Exception as e:
        print("command failed:", type(e).__name__, str(e)[:200], flush=True)
        chat = (u.get("message") or (u.get("callback_query") or {}).get("message") or {}).get("chat", {}).get("id")
        if chat: tg("sendMessage", chat_id=chat, text="Something went wrong. Please check the card in Todoist before you send it again.")


if __name__ == "__main__":
    while True:
        try: P.main(wait=25, on_private=handle)
        except Exception as e:
            print("poll failed:", type(e).__name__, str(e)[:150], flush=True); time.sleep(20)
