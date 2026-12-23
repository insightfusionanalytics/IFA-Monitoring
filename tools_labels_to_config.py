"""Turns Anmol's WhatsApp labels sheet (and the old clients CSV) into the server-only client list config.
Usage: python3 tools_labels_to_config.py LABELS.xlsx OLD_CLIENTS.csv OUT.json
OUT.json holds chat names: it goes only to /etc/ifa-monitor-v1.json on the server (merged), never into git."""
import csv, json, sys
import openpyxl

xlsx, oldcsv, out = sys.argv[1:4]
ws = openpyxl.load_workbook(xlsx, read_only=True)["Chats"]
rows = list(ws.iter_rows(values_only=True)); h = list(rows[0])
val = lambda r, k: ("" if r[h.index(k)] in (None, "None", "-") else str(r[h.index(k)]).strip())
labels, chats, team = [], [], []
for r in rows[1:]:
    name, cid, cat, stage, watched = val(r, "Chat"), val(r, "Chat ID"), val(r, "Category"), val(r, "Stage"), val(r, "Watched") == "Yes"
    typ = val(r, "Group or one-to-one")
    labels.append([name, cid, cat, stage, int(watched)])
    if cat == "Team": team.append([name, cid])
    if not watched: continue
    chk = ("Project checks" if (cat, stage) == ("Client", "Active") else "Sales checks" if (cat, stage) == ("Client", "Sales")
           else "AI only (team chat)" if cat == "Team" else None)
    if chk:
        look = val(r, "Look for card in")
        chats.append([name, "Group" if typ == "Group" else "One to one", chk, cid, "" if look in ("Any", "") else look,
                      val(r, "Time limit") or "24 hours", val(r, "Special rule")])
old = 0
for r in csv.DictReader(open(oldcsv, encoding="utf-8-sig")):
    if r.get("stage now") in ("Client Completed", "Client Lost") and r.get("WhatsApp chat name"):
        chats.append([r["WhatsApp chat name"], "", "Follow up only (CRM card)", r.get("chat id") or "", "", "", ""]); old += 1
json.dump({"client_chats": chats, "wa_labels": labels, "team_chats": team}, open(out, "w"), ensure_ascii=False)
print(f"{len(labels)} labelled chats, {sum(l[4] for l in labels)} watched, {len(chats) - old} watched client/team rows, {old} old clients, {len(team)} team")
