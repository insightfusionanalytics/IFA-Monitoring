"""27 Dec: one ID for every rule, the same in the Todoist blueprint, on the dashboard, in the Excel and on the Todoist cards.
PM-TD-02 = Project Management · Check Todoist tasks · rule 2. IDs never change and are never used again for another rule.
The words, the time limit and the link come from the blueprint card itself, so editing a rule in Todoist updates the dashboard."""
import re, time
from common import db

PROJECT = "Monitoring Blueprint New"
OLD_PROJECT = "Monitoring Blueprint"
SRC = {"WA": "Check client WhatsApp", "UP": "Check Upwork client messages", "ZM": "Check Zoom", "TD": "Check Todoist tasks",
       "CO": "Check Todoist comments", "CA": "Check Google Calendar", "CR": "Check CRM"}
SECTION = {"SA": "Sales", "PM": "Project Management"}
# ID -> the blueprint card
CARD = {
    "SA-WA-01": "6jF8j8VC2c42QCPv", "SA-WA-02": "6jF8j8Vq2wCG94MM", "SA-WA-03": "6jF8j8VQRGrVWF3M", "SA-WA-04": "6jF8j8cw48Jf7gXv",
    "SA-WA-05": "6jF8j8fJVgx7xvvM", "SA-WA-06": "6jFPVC2WF568977M", "SA-WA-07": "6jFPV9xW2cpWqg5v",
    "SA-UP-01": "6jF8j8jhgHJq5v7M", "SA-UP-02": "6jF8j8h5454RwvJM", "SA-UP-03": "6jF8j8mc76MJpFgM", "SA-UP-04": "6jF8j8ppVpCF3wCM",
    "SA-ZM-01": "6jFPVC98J2FGWvRv", "SA-ZM-02": "6jFPVCFGHX3FJm8v",
    "SA-TD-01": "6jF8j8mFGX3vfV4v", "SA-TD-02": "6jF8j8mJ7FxWjpfv", "SA-TD-03": "6jF8j8mRJQwHfX2M", "SA-TD-04": "6jF9776hfm3FCX8M", "SA-TD-05": "6jFC778x4ggRgjpM",
    "SA-CR-01": "6jF8j8cHcWf6PWvv", "SA-CR-02": "6jF8j8cV9qhhrP8M", "SA-CR-03": "6jF8j8fM8PxvQqFv", "SA-CR-04": "6jF8j8gfwqXc72MM", "SA-CR-05": "6jF8j8j3R25fc7Hv",
    "PM-WA-01": "6jF8j96GQr8PjJ8M", "PM-WA-02": "6jF8j959H9G5mXmM", "PM-WA-03": "6jF8j93fQGFmrpvv", "PM-WA-04": "6jF8j93qvJ9JVw8M",
    "PM-WA-05": "6jF8j98ccmCRW3CM", "PM-WA-06": "6jF8j97P8pRV9CGM", "PM-WA-07": "6jF8j97XH54jjj6M", "PM-WA-08": "6jF8j96gqX7cvhhv",
    "PM-ZM-01": "6jF8j98Ppg5MFQcM", "PM-ZM-02": "6jF8j97R58vGmpRM", "PM-CA-01": "6jF8j9C2mJ6v8G9M", "PM-CA-02": "6jF8j9F7gVQVHrJM", "PM-CO-01": "6jF8j9G74XGPhW7v",
    "PM-TD-01": "6jF8j99XH92qMgmM", "PM-TD-02": "6jF8j99X55VJH8CM", "PM-TD-03": "6jF8j9FXjHp6PWJv", "PM-TD-04": "6jF9778QmXQx9MJv", "PM-TD-05": "6jFC77FXHRqHf3GM",
    "PM-CR-01": "6jF8qV5JMqf8jC5v", "PM-CR-02": "6jF8qV6F6568JG8v"}
# check number in Anmol's V1 sheet -> the rule, per section it is written in
CHECK = {1: ["SA-WA-01"], 2: ["SA-WA-02"], 3: ["SA-WA-03"], 4: ["SA-WA-04"], 5: ["SA-WA-05"], 6: ["PM-WA-01"], 7: ["PM-WA-02", "SA-WA-06"],
         8: ["PM-WA-03"], 9: ["PM-WA-04"], 10: ["PM-WA-05"], 11: ["PM-WA-06"], 12: ["PM-WA-07"], 13: ["PM-WA-08"], 14: ["SA-CR-01"],
         15: ["PM-CR-01", "SA-CR-02"], 16: ["SA-CR-03"], 17: ["PM-CR-02", "SA-CR-04"], 18: ["SA-CR-05"], 19: ["SA-UP-01"], 20: ["SA-UP-02"],
         21: ["SA-UP-03"], 22: ["SA-UP-04"], 23: ["PM-TD-01", "SA-TD-01"], 24: ["PM-TD-02", "SA-TD-02"], 25: ["PM-CO-01"], 26: ["PM-TD-03", "SA-TD-03"],
         27: ["PM-ZM-01", "SA-ZM-01"], 28: ["PM-ZM-02", "SA-ZM-02"], 29: ["PM-CA-01"], 30: ["PM-CA-02", "SA-WA-07"], 31: ["PM-TD-04", "SA-TD-04"],
         32: ["PM-TD-05", "SA-TD-05"], 901: ["PM-WA-07"], 902: ["SA-UP-03"]}
PRE = re.compile(r"^\s*([A-Z]{2}-[A-Z]{2}-\d{2})\s*[·:.\-–]*\s*")
_cache = [0, None]


def cards(fresh=False):
    """The rules as they are written in Todoist now: {id: {text, limit, url, section, source}} and the old blueprint by checklist number."""
    if _cache[1] and not fresh and time.time() - _cache[0] < 60: return _cache[1]
    con = db(); new, old = {}, {}
    byid = {v: k for k, v in CARD.items()}
    for r in con.execute("SELECT i.id, i.content, i.description, s.name AS sec, q.content AS parent, p.name AS pr FROM td_items i JOIN td_projects p ON p.id=i.project_id "
                         "LEFT JOIN td_sections s ON s.id=i.section_id LEFT JOIN td_items q ON q.id=i.parent_id WHERE p.name IN (?,?) AND i.is_deleted=0 AND i.checked=0", (PROJECT, OLD_PROJECT)):
        d = r["description"] or ""
        row = {"url": f"https://app.todoist.com/app/task/{r['id']}", "section": re.sub(r"^\d+\.\s*", "", r["sec"] or ""), "source": r["parent"] or ""}
        if r["pr"] == PROJECT:
            m = PRE.match(r["content"]); rid = byid.get(r["id"]) or (m and m.group(1))
            if rid:
                lim = re.search(r"Time limit:\s*(.+)", d)
                new[rid] = {**row, "id": rid, "text": PRE.sub("", r["content"]).strip(), "limit": lim.group(1).strip() if lim else "", "named": bool(m and m.group(1) == rid)}
        else:
            m = re.search(r"Checklist number (\d+)\b", d)
            if m: old[int(m.group(1))] = {**row, "text": re.sub(r"^Check:\s*", "", r["content"]), "limit": (re.search(r"Within:\s*(.+)", d) or [0, ""])[1]}
    con.close(); _cache[:] = [time.time(), (new, old)]
    return _cache[1]


def rule_id(no, cat=""):
    """The ID for a check in a category. A rule not written for that category uses the section where it is written."""
    if no > 1000: return f"BP {no - 1000}"
    ids = CHECK.get(no) or []
    own = [i for i in ids if SECTION[i[:2]] == cat]
    return (own or ids or [f"Extra {no - 900}" if no > 900 else f"Check {no}"])[0]


def rule(no, cat=""):
    """Everything the dashboard shows about the rule behind a miss."""
    rid = rule_id(no, cat); new, old = cards()
    out = {"id": rid, "url": "", "text": "", "limit": "", "where": "", "note": "", "check": f"check {no}" if no < 100 else ""}
    c = new.get(rid) or (old.get(no - 1000) if no > 1000 else None)
    if not c: return out
    out.update(url=c["url"], text=c["text"], limit=c["limit"], where=" > ".join(x for x in ((OLD_PROJECT + " (old)") if no > 1000 else PROJECT, c["section"], c["source"]) if x))
    if no > 1000: out["note"] = "From the old blueprint; not in the new one yet."
    elif cat and SECTION[rid[:2]] != cat: out["note"] = f"The blueprint has this rule under {SECTION[rid[:2]]}. Nothing is written for {cat} yet." if cat != "Unsorted" else "This place is not sorted into a category yet."
    return out


def write_ids(send=False):
    """Put the ID in front of each rule in the Todoist blueprint. Only the name changes. Without --write it only prints."""
    import json, os, urllib.parse, urllib.request, uuid
    head = {"Authorization": "Bearer " + os.environ["TODOIST_API_TOKEN"]}
    cmds, bad = [], 0
    for rid, tid in CARD.items():
        with urllib.request.urlopen(urllib.request.Request(f"https://api.todoist.com/api/v1/tasks/{tid}", headers=head), timeout=60) as r: t = json.load(r)
        want = f"{rid} · {PRE.sub('', t['content']).strip()}"
        if t.get("checked") or t.get("is_deleted"): print("NOT OPEN", rid); bad += 1; continue
        print(("same   " if t["content"] == want else "change ") + want)
        if t["content"] != want: cmds.append({"type": "item_update", "uuid": str(uuid.uuid4()), "args": {"id": tid, "content": want}})
    if send and cmds:
        q = urllib.request.Request("https://api.todoist.com/api/v1/sync", data=urllib.parse.urlencode({"commands": json.dumps(cmds)}).encode(), headers=head)
        with urllib.request.urlopen(q, timeout=90) as r: st = json.load(r).get("sync_status", {})
        bad += sum(v != "ok" for v in st.values()); print("written", sum(v == "ok" for v in st.values()))
    print(len(CARD), "rules,", len(cmds), "to change,", bad, "problems")


if __name__ == "__main__":
    import sys
    write_ids("--write" in sys.argv)
