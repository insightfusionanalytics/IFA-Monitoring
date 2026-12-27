import sqlite3, numbering as N


def con():
    c = sqlite3.connect(":memory:")
    c.executescript("CREATE TABLE places(platform,key,name,auto_kind,kind,category,label,last_activity); CREATE TABLE td_items(id,content,project_id,checked,is_deleted); CREATE TABLE td_projects(id,name);")
    c.executemany("INSERT INTO places VALUES(?,?,?,?,?,?,?,?)", [
        ("whatsapp", "k2", "IFA - Zeta", "client", None, "Sales", "Lead", "1"), ("whatsapp", "k1", "IFA - Alpha", "client", None, "Project Management", "Active client", "1"),
        ("whatsapp", "k9", "Family", "other", None, "Rest", None, "1"), ("upwork", "room_a", "Sam S.", "clients", None, "Sales", None, "1"), ("upwork", "room_b", "Sam S.", "clients", None, "Sales", None, "2")])
    return c


def row(p, key, place, no, item=None, mid=None): return [p, key, place, no, "ok", "", item, mid]


def test_every_check_gets_its_own_id_and_keeps_it():
    c = con(); link = "https://www.upwork.com/ab/messages/rooms/"
    def run(extra=()):
        plog = [row("whatsapp", "k1", "IFA - Alpha", 10), row("whatsapp", "k1", "IFA - Alpha", 11), row("crm", "IFA - Zeta", "IFA - Zeta", 14), row("todoist", "p", "Board", 24, "t1", "m1"), row("todoist", "p", "Board", 24, "t1", "m2"),
                row("crm", "Sam S.", "Sam S.", 18, None, "m3"), row("crm", "Sam S.", "Sam S.", 18, None, "m4"), *extra]
        out = [{"id": "m1", "since": "2026-12-02"}, {"id": "m2", "since": "2026-12-01"}, {"id": "m3", "since": "x", "link": link + "room_a"}, {"id": "m4", "since": "x", "link": link + "room_b"}]
        N.number_all(c, plog, out)
        return [N.check_id(p[8], f"R{p[3]}", p[9]) for p in plog], out
    ids, out = run()
    assert len(set(ids)) == len(ids)
    assert ids[0] == "W001-R10" and ids[2].startswith("W002-")          # active clients first; a CRM line uses the client's group
    assert out[1]["nth"] == 1 and out[0]["nth"] == 2                      # the older one is first
    assert out[2]["num"] != out[3]["num"]                                 # two rooms with one name stay two
    c.execute("UPDATE places SET name='IFA - Beta' WHERE key='k1'"); c.execute("INSERT INTO places VALUES('whatsapp','k0','IFA - Aaa','client',NULL,'Project Management','Active client','1')")
    again, _ = run([row("whatsapp", "k0", "IFA - Aaa", 10)])
    assert again[:7] == ids and again[7] == "W003-R10"                    # renamed keeps its number, a new group gets the next one
    assert not c.execute("SELECT 1 FROM numbers WHERE key='k9'").fetchone()        # a private chat gets none
