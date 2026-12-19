#!/usr/bin/env python3
"""Server commands. Run as the service user, with /etc/ifa-monitor.env loaded.

  manage.py init                      create tables (safe to rerun)
  manage.py clear-old                 remove everything the first version's scanners and checks stored
  manage.py sync                      read Todoist now
  manage.py report YYYY-MM-DD         print the daily report for a day (does not send it)
  manage.py create-admin anmol        create an admin; you type the password, it is never shown
  manage.py set-password anmol        set a new password for any login
"""
import getpass
import sys

from app import auth, db


def ask_pw():
    while True:
        pw = getpass.getpass("New password: ")
        prob = auth.pw_problem(pw)
        if prob:
            print(prob)
            continue
        if getpass.getpass("Again: ") != pw:
            print("They are different. Try again.")
            continue
        return pw


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 64
    cmd = argv[1]
    if cmd == "init":
        db.init()
        print("Ready.")
        return 0
    if cmd == "clear-old":
        db.init()
        db.clear_old_monitoring()
        print("Old scanner and checks data removed. Logins, people and pay kept.")
        return 0
    if cmd == "sync":
        from app import todoist
        print(todoist.sync())
        return 0
    if cmd == "report" and len(argv) == 3:
        from app import report
        print(report.build(argv[2]))
        return 0
    if cmd in ("create-admin", "set-password") and len(argv) == 3:
        db.init()
        username = argv[2].strip().lower()
        with db.tx() as con:
            u = con.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
            if cmd == "create-admin" and u:
                print("That login exists. Use set-password.")
                return 1
            if cmd == "set-password" and not u:
                print("No such login.")
                return 1
        pw = ask_pw()
        with db.tx() as con:
            if cmd == "create-admin":
                person = con.execute("SELECT id, name FROM people WHERE name LIKE ?", (username + "%",)).fetchone()
                con.execute("INSERT INTO users(username,display_name,role,pw_hash,person_id,must_change_pw) VALUES(?,?,?,?,?,0)",
                            (username, person["name"] if person else username.title(), "admin", auth.hash_pw(pw),
                             person["id"] if person else None))
                db.audit(con, None, "admin_created_on_server", username)
            else:
                con.execute("UPDATE users SET pw_hash=?, must_change_pw=0, failed_logins=0, locked_until=NULL WHERE username=?",
                            (auth.hash_pw(pw), username))
                auth.end_all_sessions(con, u["id"])
                db.audit(con, None, "password_set_on_server", username)
        print("Done.")
        return 0
    print(__doc__)
    return 64


if __name__ == "__main__":
    sys.exit(main(sys.argv))
