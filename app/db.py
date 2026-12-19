"""SQLite storage. One file, no server. Path comes from IFA_MONITOR_DB.

Logins, people and pay stay from the first version. Monitoring now reads Todoist only:
the td_* tables are a copy of what Todoist says, refreshed every few minutes.
"""
import os
import sqlite3
from contextlib import contextmanager

DB_PATH = os.environ.get("IFA_MONITOR_DB", os.path.join(os.path.dirname(__file__), "..", "data", "monitor.db"))

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS users (
  id            INTEGER PRIMARY KEY,
  username      TEXT UNIQUE NOT NULL COLLATE NOCASE,
  display_name  TEXT NOT NULL,
  role          TEXT NOT NULL CHECK (role IN ('admin','employee')),
  pw_hash       TEXT NOT NULL,
  person_id     INTEGER REFERENCES people(id) ON DELETE SET NULL,
  active        INTEGER NOT NULL DEFAULT 1,
  failed_logins INTEGER NOT NULL DEFAULT 0,
  locked_until  TEXT,
  must_change_pw INTEGER NOT NULL DEFAULT 1,
  created_at    TEXT NOT NULL DEFAULT (datetime('now')),
  last_login_at TEXT
);

CREATE TABLE IF NOT EXISTS sessions (
  token       TEXT PRIMARY KEY,
  user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  csrf        TEXT NOT NULL,
  created_at  TEXT NOT NULL DEFAULT (datetime('now')),
  expires_at  TEXT NOT NULL
);

-- A person on the team, linked to their Todoist account by todoist_id.
CREATE TABLE IF NOT EXISTS people (
  id             INTEGER PRIMARY KEY,
  name           TEXT NOT NULL,
  team_role      TEXT NOT NULL DEFAULT '',
  todoist_id     TEXT,
  whatsapp_name  TEXT,
  telegram_name  TEXT,
  email          TEXT,
  active         INTEGER NOT NULL DEFAULT 1
);

-- Kept for the scorecard, which comes later.
CREATE TABLE IF NOT EXISTS pay (
  person_id        INTEGER PRIMARY KEY REFERENCES people(id) ON DELETE CASCADE,
  monthly_salary   REAL NOT NULL DEFAULT 0,
  currency         TEXT NOT NULL DEFAULT 'INR',
  target_points    INTEGER,
  show_amounts     INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS bonuses (
  id         INTEGER PRIMARY KEY,
  person_id  INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
  month      TEXT NOT NULL,
  project    TEXT NOT NULL,
  amount     REAL NOT NULL,
  note       TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS settings (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit (
  id         INTEGER PRIMARY KEY,
  user_id    INTEGER,
  action     TEXT NOT NULL,
  detail     TEXT NOT NULL DEFAULT '',
  at         TEXT NOT NULL DEFAULT (datetime('now'))
);

-- ---------------- Todoist copy ----------------

CREATE TABLE IF NOT EXISTS td_users (
  uid     TEXT PRIMARY KEY,
  name    TEXT NOT NULL,
  email   TEXT NOT NULL DEFAULT '',
  hidden  INTEGER NOT NULL DEFAULT 0      -- 1 = left out of team lists (e.g. someone who left)
);

CREATE TABLE IF NOT EXISTS td_projects (
  id         TEXT PRIMARY KEY,
  name       TEXT NOT NULL,
  folder_id  TEXT,
  archived   INTEGER NOT NULL DEFAULT 0,
  monitored  INTEGER NOT NULL DEFAULT 1
);

-- Every task we have seen. Open tasks are refreshed each sync; done ones keep their last state.
CREATE TABLE IF NOT EXISTS td_tasks (
  id               TEXT PRIMARY KEY,
  content          TEXT NOT NULL,
  project_id       TEXT,
  parent_id        TEXT,
  responsible_uid  TEXT,            -- who it is assigned to
  assigned_by_uid  TEXT,
  assigned_at      TEXT,            -- UTC; when it was given to the current assignee
  added_by_uid     TEXT,
  added_at         TEXT,            -- UTC
  due_string       TEXT NOT NULL DEFAULT '',
  due_date         TEXT,            -- day it is due, India time (YYYY-MM-DD)
  due_has_time     INTEGER NOT NULL DEFAULT 0,
  due_end          TEXT,            -- UTC moment it becomes missed
  is_recurring     INTEGER NOT NULL DEFAULT 0,
  priority         INTEGER NOT NULL DEFAULT 1,
  state            TEXT NOT NULL DEFAULT 'open' CHECK (state IN ('open','done','deleted','gone')),
  completed_at     TEXT,
  completed_by_uid TEXT,
  last_seen        TEXT
);
CREATE INDEX IF NOT EXISTS td_tasks_resp ON td_tasks(responsible_uid, state);
CREATE INDEX IF NOT EXISTS td_tasks_due ON td_tasks(state, due_end);

-- One row per time a task was ticked (a recurring task has one per round).
CREATE TABLE IF NOT EXISTS td_completions (
  event_id         TEXT PRIMARY KEY,
  task_id          TEXT NOT NULL,
  content          TEXT NOT NULL,
  project_id       TEXT,
  by_uid           TEXT,            -- who ticked it
  responsible_uid  TEXT,            -- who it was assigned to
  at               TEXT NOT NULL,   -- UTC
  due_end          TEXT,            -- UTC, the due it was ticked against
  due_day          TEXT,            -- India date of that due
  on_time          INTEGER,         -- 1 / 0 / null when it had no due date
  via              TEXT NOT NULL DEFAULT ''   -- 'script' when ticked by a bot or script, not the app
);
CREATE INDEX IF NOT EXISTS td_comp_at ON td_completions(at);
CREATE INDEX IF NOT EXISTS td_comp_due ON td_completions(due_day);

-- A task (or one round of a recurring task) that passed its due time without being done.
CREATE TABLE IF NOT EXISTS td_misses (
  id               INTEGER PRIMARY KEY,
  task_id          TEXT NOT NULL,
  content          TEXT NOT NULL,
  project_id       TEXT,
  responsible_uid  TEXT,
  due_end          TEXT NOT NULL,   -- UTC
  due_day          TEXT NOT NULL,   -- India date
  recurring        INTEGER NOT NULL DEFAULT 0,
  detected_at      TEXT NOT NULL,
  outcome          TEXT NOT NULL DEFAULT 'open' CHECK (outcome IN ('open','done_late','moved','deleted')),
  outcome_at       TEXT,
  UNIQUE (task_id, due_end)
);
CREATE INDEX IF NOT EXISTS td_miss_day ON td_misses(due_day);
CREATE INDEX IF NOT EXISTS td_miss_resp ON td_misses(responsible_uid, outcome);

-- Chats that wrote to the Telegram bot. Reports go only to chats an admin switched on.
CREATE TABLE IF NOT EXISTS tg_chats (
  chat_id    TEXT PRIMARY KEY,
  title      TEXT NOT NULL,
  kind       TEXT NOT NULL DEFAULT '',
  first_seen TEXT NOT NULL DEFAULT (datetime('now')),
  reports    INTEGER NOT NULL DEFAULT 0
);
"""

# Tables from the first version (AI scanners, checks, points). Removed for good.
OLD_TABLES = ("points", "findings", "proposals", "checks", "clients", "score_levels",
              "scan_snapshots", "scan_items", "llm_cache")
OLD_SETTINGS_PREFIX = ("pay_line_points", "deduct_pct_per_point", "max_deduct_pct", "bonus_pct_per_point",
                       "max_bonus_pct", "pay_live", "telegram_allowed_chats", "duty_start", "duty_end",
                       "scan_start", "default_owner:", "scan_last:")

DEFAULT_SETTINGS = {
    "open_access": "1",          # 1 = logins with no password open with one click
    "monitor_start": "2026-12-01",  # India date: misses and completions count from this day
    "grace_minutes": "0",        # extra time after the due moment before a task counts as missed
    "report_time": "09:30",      # India time the daily report goes out (covers the day before)
    "report_last_day": "",       # last day a report was sent for
    "include_unassigned": "0",   # 1 = tasks with no assignee also count
    "td_last_sync": "",
    "td_last_error": "",
    "td_activity_since": "",
    "tg_offset": "0",
}


def connect():
    os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    return con


@contextmanager
def tx():
    con = connect()
    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def init():
    with tx() as con:
        con.executescript(SCHEMA)
        for k, v in DEFAULT_SETTINGS.items():
            con.execute("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)", (k, v))


def clear_old_monitoring():
    """Drops everything the first version's scanners and checks stored. Logins, people and pay stay."""
    with tx() as con:
        con.execute("PRAGMA foreign_keys=OFF")
        for t in OLD_TABLES:
            con.execute(f"DROP TABLE IF EXISTS {t}")
        for k in OLD_SETTINGS_PREFIX:
            if k.endswith(":"):
                con.execute("DELETE FROM settings WHERE key LIKE ?", (k + "%",))
            else:
                con.execute("DELETE FROM settings WHERE key=?", (k,))
        for c in ("whatsapp_name", "telegram_name"):
            con.execute(f"UPDATE people SET {c}=NULL")
    con = connect()
    con.isolation_level = None
    con.execute("VACUUM")
    con.close()


def setting(con, key):
    r = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return r["value"] if r else DEFAULT_SETTINGS.get(key, "")


def set_setting(con, key, value):
    con.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(value)))


def audit(con, user_id, action, detail=""):
    con.execute("INSERT INTO audit(user_id,action,detail) VALUES(?,?,?)", (user_id, action, detail))
