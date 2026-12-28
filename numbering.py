"""27 Dec: a permanent number for everything we check, and one ID for every check on it.
W003 = a WhatsApp group or chat, G = Telegram group, U = Upwork room, P = Todoist project, T = Todoist task, C = CRM client with no chat, M = team member.
W003-PM-WA-07 = rule PM-WA-07 checked on W003. /2 at the end = the same check found a second thing on the same place.
A number is given once and stays: renaming a group keeps it, and a number is never used again for something else."""
import re

KIND = {"whatsapp": "W", "telegram": "G", "upwork": "U", "todoist": "P"}
NAME = {"W": "WhatsApp group or chat", "G": "Telegram group", "U": "Upwork room", "P": "Todoist project", "T": "Todoist task", "C": "CRM client (no chat found)", "M": "Team member"}
PAD = {"W": 3, "G": 2, "U": 3, "P": 3, "T": 4, "C": 3, "M": 2}
FIRST = ["Active client", "Lead", "Inactive client"]
CATS = ["Project Management", "Sales", "Management Tasks", "Product Development", "Hiring", "Hackathon"]
tidy = lambda s: re.sub(r"\s+", " ", re.sub(r"[\u200b-\u200f\u202a-\u202e\u2060-\u2069]", "", s or "")).strip()

show = lambda kind, no: f"{kind}{no:0{PAD[kind]}d}"


class Numbers:
    def __init__(self, con):
        self.con = con
        con.execute("CREATE TABLE IF NOT EXISTS numbers(kind TEXT, no INTEGER, key TEXT, name TEXT, given_at TEXT DEFAULT (datetime('now')), PRIMARY KEY(kind, no), UNIQUE(kind, key))")
        if "card_id" not in [r[1] for r in con.execute("PRAGMA table_info(numbers)")]: con.execute("ALTER TABLE numbers ADD COLUMN card_id TEXT")
        self.have = {(r[0], r[1]): r[2] for r in con.execute("SELECT kind, key, no FROM numbers")}
        self.last = {}
        for (k, _), n in self.have.items(): self.last[k] = max(n, self.last.get(k, 0))
        self.byname, self.bykey = {}, {}
        for p, key, name in con.execute("SELECT platform, key, name FROM places ORDER BY last_activity"):
            self.bykey[(p, key)] = name; self.byname[(p, tidy(name))] = key          # the most recent one wins when two have the same name
        self.cards = {tidy(r[1]): r[0] for r in con.execute("SELECT i.id, i.content FROM td_items i JOIN td_projects p ON p.id=i.project_id WHERE p.name='CRM Workflow' AND i.checked=0 AND i.is_deleted=0")}

    def give(self, kind, key, name=""):
        if (kind, key) not in self.have:
            n = self.last[kind] = self.last.get(kind, 0) + 1; self.have[(kind, key)] = n
            self.con.execute("INSERT INTO numbers(kind, no, key, name) VALUES(?,?,?,?)", (kind, n, key, tidy(name)))
        return show(kind, self.have[(kind, key)])

    def places(self):
        """Every group that is IFA work gets its number, checked or not: active clients first, then by category and name. Private chats get none unless they are checked."""
        rows = self.con.execute("SELECT platform, key, name, COALESCE(kind, auto_kind) k, category, label FROM places").fetchall()
        rank = lambda v, order: order.index(v) if v in order else len(order)
        for p, key, name, k, cat, lab in sorted(rows, key=lambda r: (rank(r[5], FIRST), rank(r[4], CATS), tidy(r[2]).lower(), r[1])):
            if p == "whatsapp" and k not in ("client", "internal", "hiring"): continue
            if p == "todoist" and k != "project": continue
            if p in KIND: self.give(KIND[p], key, name)

    def of(self, platform, key, place, item=None, link=None):
        """The number of the thing a check looked at."""
        room = re.search(r"/rooms/(room_\w+)", link or ""); task = re.search(r"/task/(\w+)", link or ""); n = tidy(place)
        if platform == "todoist":
            t = item or (task and task.group(1))
            if t: return self.give("T", t, "")
            k = key if ("todoist", key) in self.bykey else self.byname.get(("todoist", n))
            return self.give("P", k or "name:" + n, place)
        if room and ("upwork", room.group(1)) in self.bykey: return self.give("U", room.group(1), place)
        for p in ([platform] if platform in KIND else []) + ["whatsapp", "upwork", "telegram"]:          # a CRM line is about a client: use the number of the client's chat
            if (p, key) in self.bykey: return self.give(KIND[p], key, place)
            if (p, n) in self.byname: return self.give(KIND[p], self.byname[(p, n)], place)
        if platform in ("team", "monitor"): return self.give("M", "name:" + n, place)
        return self.give("C", self.cards.get(n) or item or (task and task.group(1)) or "name:" + n, place)


def number_all(con, plog, out):
    """plog rows get [9]=number and [10]=nth; every miss gets num and nth. Called once in each check run."""
    N = Numbers(con); N.places()
    link = {x["id"]: x.get("link") for x in out}; since = {x["id"]: x.get("since") or "" for x in out}
    rows = sorted(plog, key=lambda p: (p[0], tidy(p[2]).lower(), p[5] if p[0] == "todoist" else "", p[3], since.get(p[7], ""), p[7] or ""))
    seen, got = {}, {}
    for p in rows:
        num = N.of(p[0], p[1], p[2], p[6], link.get(p[7])); k = (num, p[3]); seen[k] = seen.get(k, 0) + 1
        p += [num, seen[k]]
        if p[7]: got[p[7]] = (num, seen[k])
    for x in out: x["num"], x["nth"] = got.get(x["id"]) or (N.of(x["platform"], x["place"] or "", x["place"], x.get("item"), x.get("link")), 1)


def check_id(num, rule, nth=1):
    return "-".join(x for x in (num, (rule or "").replace(" ", "")) if x) + (f"/{nth}" if (nth or 1) > 1 else "")
