"""Passwords (scrypt), sessions and lockout."""
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

SESSION_HOURS = 12
MAX_FAILED = 5
LOCK_MINUTES = 15
MIN_PW_LEN = 10


def utcnow():
    return datetime.now(timezone.utc).replace(microsecond=0)


def iso(dt):
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def hash_pw(pw: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${dk.hex()}"


def check_pw(pw: str, stored: str) -> bool:
    try:
        algo, salt_hex, dk_hex = stored.split("$")
        if algo != "scrypt":
            return False
        dk = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt_hex), n=2**14, r=8, p=1, dklen=32)
        return hmac.compare_digest(dk.hex(), dk_hex)
    except Exception:
        return False


def pw_problem(pw: str):
    if len(pw) < MIN_PW_LEN:
        return f"Use at least {MIN_PW_LEN} characters."
    if pw.lower() == pw or pw.upper() == pw:
        return "Mix upper and lower case letters."
    return None


_DUMMY = hash_pw("not-a-real-password-Xx")


def login(con, username, pw):
    """Returns (user_row, error_message)."""
    u = con.execute("SELECT * FROM users WHERE username=?", (username.strip(),)).fetchone()
    now = utcnow()
    if not u:
        check_pw(pw, _DUMMY)  # same timing as a real check
        return None, "Wrong username or password."
    if not u["active"]:
        return None, "This login is switched off. Ask Anmol."
    if not u["pw_hash"]:
        return None, "This login has no password yet. Pick your name in the list to open it."
    if u["locked_until"] and u["locked_until"] > iso(now):
        return None, "Too many wrong tries. Try again in 15 minutes."
    if not check_pw(pw, u["pw_hash"]):
        failed = u["failed_logins"] + 1
        locked = iso(now + timedelta(minutes=LOCK_MINUTES)) if failed >= MAX_FAILED else None
        con.execute("UPDATE users SET failed_logins=?, locked_until=? WHERE id=?",
                    (0 if locked else failed, locked, u["id"]))
        return None, "Wrong username or password."
    con.execute("UPDATE users SET failed_logins=0, locked_until=NULL, last_login_at=? WHERE id=?", (iso(now), u["id"]))
    return u, None


def new_session(con, user_id):
    token = secrets.token_urlsafe(32)
    csrf = secrets.token_urlsafe(24)
    exp = iso(utcnow() + timedelta(hours=SESSION_HOURS))
    con.execute("DELETE FROM sessions WHERE expires_at < ?", (iso(utcnow()),))
    con.execute("INSERT INTO sessions(token,user_id,csrf,expires_at) VALUES(?,?,?,?)", (token, user_id, csrf, exp))
    return token


def session_user(con, token):
    if not token:
        return None, None
    r = con.execute(
        "SELECT u.*, s.csrf AS _csrf FROM sessions s JOIN users u ON u.id=s.user_id "
        "WHERE s.token=? AND s.expires_at > ? AND u.active=1", (token, iso(utcnow()))).fetchone()
    if not r:
        return None, None
    return r, r["_csrf"]


def end_session(con, token):
    con.execute("DELETE FROM sessions WHERE token=?", (token,))


def end_all_sessions(con, user_id):
    con.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
