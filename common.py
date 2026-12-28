"""Shared bits for the IFA monitoring collector: database, settings, masking."""
import json, os, re, sqlite3
from datetime import datetime, timezone

DB = os.environ.get("COLLECTOR_DB", "/var/lib/ifa-collector/collector.db")
MONITOR_START = "2026-12-01"          # history we try to cover
INACTIVE_DAYS = 14                    # no message for this long = inactive (listed, not checked)

SCHEMA = """
CREATE TABLE IF NOT EXISTS wa_messages (
  id TEXT PRIMARY KEY, group_name TEXT, grp TEXT, kind TEXT,
  time TEXT, who TEXT, text TEXT, received_at TEXT DEFAULT (datetime('now')));
CREATE TABLE IF NOT EXISTS tg_messages (
  chat_id INTEGER, msg_id INTEGER, chat_title TEXT, from_id INTEGER, from_name TEXT,
  is_bot INTEGER, time TEXT, text TEXT, reply_to INTEGER,
  received_at TEXT DEFAULT (datetime('now')), PRIMARY KEY (chat_id, msg_id));
CREATE TABLE IF NOT EXISTS tg_chats (
  chat_id INTEGER PRIMARY KEY, title TEXT, bot_status TEXT, updated_at TEXT DEFAULT (datetime('now')));
CREATE TABLE IF NOT EXISTS td_projects (
  id TEXT PRIMARY KEY, name TEXT, parent_id TEXT, is_archived INTEGER, is_deleted INTEGER, updated_at TEXT);
CREATE TABLE IF NOT EXISTS td_items (
  id TEXT PRIMARY KEY, project_id TEXT, section_id TEXT, parent_id TEXT, content TEXT,
  responsible_uid TEXT, added_by_uid TEXT, priority INTEGER, due_date TEXT, due_string TEXT, is_recurring INTEGER,
  checked INTEGER, is_deleted INTEGER, added_at TEXT, updated_at TEXT, completed_at TEXT);
CREATE TABLE IF NOT EXISTS td_notes (
  id TEXT PRIMARY KEY, item_id TEXT, project_id TEXT, posted_uid TEXT, content TEXT, posted_at TEXT, is_deleted INTEGER);
CREATE TABLE IF NOT EXISTS td_users (id TEXT PRIMARY KEY, name TEXT, email TEXT);
CREATE TABLE IF NOT EXISTS places (
  platform TEXT, key TEXT, name TEXT, auto_kind TEXT, kind TEXT, info TEXT,
  first_seen TEXT DEFAULT (datetime('now')), last_seen TEXT, last_activity TEXT,
  PRIMARY KEY (platform, key));
CREATE TABLE IF NOT EXISTS misses (
  id TEXT PRIMARY KEY, platform TEXT, place_key TEXT, place_name TEXT, rule TEXT, severity TEXT,
  title TEXT, detail TEXT, evidence TEXT, since TEXT, assignee TEXT, link TEXT, status TEXT, backlog INTEGER,
  first_seen TEXT, last_seen TEXT, closed_at TEXT, close_reason TEXT);
CREATE INDEX IF NOT EXISTS misses_open ON misses(closed_at, platform);
CREATE TABLE IF NOT EXISTS ai_items (
  id TEXT PRIMARY KEY, platform TEXT, place_key TEXT, place_name TEXT, place_kind TEXT, type TEXT, quote TEXT, quote_time TEXT,
  said_by TEXT, owner TEXT, due TEXT, status TEXT, done_quote TEXT, confidence REAL, why TEXT,
  first_seen TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS ai_verdicts (miss_id TEXT PRIMARY KEY, needs_reply INTEGER, confidence REAL, why TEXT, at TEXT);
CREATE TABLE IF NOT EXISTS ai_log (at TEXT, calls INTEGER, tokens INTEGER, chats INTEGER, dropped INTEGER, detail TEXT);
CREATE TABLE IF NOT EXISTS check_log (platform TEXT, place_key TEXT, place_name TEXT, check_name TEXT, result TEXT, detail TEXT, at TEXT);
CREATE TABLE IF NOT EXISTS td_completed (task_id TEXT, project_id TEXT, content TEXT, completed_at TEXT, user_id TEXT, PRIMARY KEY (task_id, completed_at));
CREATE TABLE IF NOT EXISTS td_sections (id TEXT PRIMARY KEY, project_id TEXT, name TEXT, is_deleted INTEGER);
CREATE TABLE IF NOT EXISTS td_activity (id TEXT PRIMARY KEY, project_id TEXT, item_id TEXT, event_type TEXT, event_date TEXT, initiator TEXT, extra TEXT);
CREATE TABLE IF NOT EXISTS v1_misses (id TEXT PRIMARY KEY, check_no INTEGER, platform TEXT, place TEXT, title TEXT, detail TEXT, evidence TEXT,
  owner TEXT, since TEXT, link TEXT, first_seen TEXT, last_seen TEXT, closed_at TEXT);
CREATE TABLE IF NOT EXISTS v1_settings (k TEXT PRIMARY KEY, v TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS v1_labels (name TEXT PRIMARY KEY, color TEXT, added_by TEXT, added_at TEXT);
CREATE TABLE IF NOT EXISTS v1_categories (platform TEXT, key TEXT, name TEXT, category TEXT, reason TEXT, PRIMARY KEY (platform, key));
CREATE TABLE IF NOT EXISTS v1_ai_items (id TEXT PRIMARY KEY, check_no INTEGER, type TEXT, platform TEXT, chat_key TEXT, chat TEXT, client TEXT,
  quote TEXT, quote_time TEXT, due TEXT, card TEXT, role TEXT, first_seen TEXT, closed_at TEXT, close_reason TEXT);
CREATE TABLE IF NOT EXISTS v1_ai_log (at TEXT, mode TEXT, calls INTEGER, tokens_in INTEGER, tokens_out INTEGER, chats INTEGER, items INTEGER, dropped INTEGER);
CREATE TABLE IF NOT EXISTS v1_place_log (platform TEXT, key TEXT, place TEXT, check_no INTEGER, result TEXT, detail TEXT, at TEXT);
CREATE TABLE IF NOT EXISTS v1_checked (check_no INTEGER PRIMARY KEY, checked INTEGER, note TEXT, at TEXT);
CREATE TABLE IF NOT EXISTS team (name TEXT PRIMARY KEY, added_by TEXT, added_at TEXT DEFAULT (datetime('now')));
CREATE TABLE IF NOT EXISTS runs (source TEXT PRIMARY KEY, at TEXT, ok INTEGER, detail TEXT);
CREATE TABLE IF NOT EXISTS state (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS users (username TEXT PRIMARY KEY, pw_hash TEXT, role TEXT, created_at TEXT DEFAULT (datetime('now')));
CREATE TABLE IF NOT EXISTS invites (token_hash TEXT PRIMARY KEY, username TEXT, role TEXT, expires_at TEXT);
CREATE TABLE IF NOT EXISTS audit (at TEXT DEFAULT (datetime('now')), username TEXT, action TEXT, detail TEXT);
"""

# columns added after the first version of a table
MIGRATIONS = {
    "wa_messages": {"chat_id": "TEXT", "author": "TEXT", "from_me": "INTEGER", "mtype": "TEXT", "quoted_id": "TEXT"},
    "td_items": {"labels": "TEXT", "description": "TEXT", "deadline": "TEXT"},
    "v1_misses": {"kind": "TEXT", "dup_of": "TEXT", "owner_why": "TEXT", "num": "TEXT", "nth": "INTEGER"},
    "v1_place_log": {"item": "TEXT", "miss_id": "TEXT", "num": "TEXT", "nth": "INTEGER"},
    "places": {"category": "TEXT", "project": "TEXT", "cat_reason": "TEXT", "cat_by": "TEXT", "label": "TEXT", "suggest": "TEXT", "suggest_why": "TEXT"},
}

def db():
    con = sqlite3.connect(DB, timeout=30)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    for table, cols in MIGRATIONS.items():
        have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        for c, t in cols.items():
            if c not in have:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {c} {t}")
    return con

def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def run(con, source, ok, detail):
    con.execute("INSERT INTO runs(source,at,ok,detail) VALUES(?,?,?,?) "
                "ON CONFLICT(source) DO UPDATE SET at=excluded.at, ok=excluded.ok, detail=excluded.detail",
                (source, now_iso(), 1 if ok else 0, str(detail)[:500]))

def upsert_place(con, platform, key, name, auto_kind, last_activity=None, info=None):
    con.execute(
        "INSERT INTO places(platform,key,name,auto_kind,info,last_seen,last_activity) VALUES(?,?,?,?,?,?,?) "
        "ON CONFLICT(platform,key) DO UPDATE SET name=excluded.name, auto_kind=excluded.auto_kind, info=excluded.info, "
        "last_seen=excluded.last_seen, last_activity=COALESCE(excluded.last_activity, places.last_activity)",
        (platform, str(key), name, auto_kind, json.dumps(info or {}), now_iso(), last_activity))

_SECRET = re.compile(r"\b(pass\w*|pwd|passcode|otp|secret|api ?key|token)(\s*(is)?\s*[:=\-|]\s*)\S+", re.I)
_LONG = re.compile(r"\b(?!room_[0-9a-f]+\b)(?=\w*\d)(?=\w*[A-Za-z])[\w!#$%^&*.+=-]{24,}\b")

def mask(t):
    """Blank obvious passwords and keys; keep everything else as written."""
    t = _SECRET.sub(r"\1\2[hidden]", str(t or ""))
    return _LONG.sub("[hidden]", t)[:4000]
