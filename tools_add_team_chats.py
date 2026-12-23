"""Adds team_chats (Category = Team in Anmol's WhatsApp labels sheet) to the server-only client list config.
Usage: python3 add_team_chats.py LABELS.xlsx CONFIG.json   (never commit either file: they hold chat names)"""
import json, sys, openpyxl
xlsx, cfgp = sys.argv[1], sys.argv[2]
ws = openpyxl.load_workbook(xlsx, read_only=True)["Chats"]
rows = list(ws.iter_rows(values_only=True)); h = rows[0]
ix = {k: h.index(k) for k in ("Chat", "Category", "Chat ID", "Stage")}
team = [[str(r[ix["Chat"]] or ""), str(r[ix["Chat ID"]] or "") if r[ix["Chat ID"]] not in (None, "None") else ""]
        for r in rows[1:] if str(r[ix["Category"]]) == "Team" and r[ix["Chat"]]]
cfg = json.load(open(cfgp))
cfg["team_chats"] = team
json.dump(cfg, open(cfgp, "w"), ensure_ascii=False, indent=1)
print(f"team_chats: {len(team)} rows written to {cfgp}")
