# IFA Monitoring

A dashboard on top of Todoist. It shows, for every person on the IFA team, what was assigned to them and when, what they completed and when, and what they missed. Anmol uses it to follow the team's work and decide salaries. Todoist stays the only place where tasks are created and managed; this app only reads it and never changes anything there.

| Address | Who | What |
|---|---|---|
| `monitoring.insightfusionanalytics.com` | Admins (Anmol) | Daily report, person by person view, tasks, team by month, logins, settings |
| `scorecard.insightfusionanalytics.com` | Team members | Their own scorecard (being rebuilt on Todoist; shows "coming soon" for now) |

Python 3.10+, FastAPI and one SQLite file, on the IFA OVH server as its own user and services.

## What the dashboard shows

- **Daily report** (`/admin`): missed, completed, overdue right now and newly assigned for a day, with who, when assigned, due and status. "All" or **Person by person** (`/admin/people`): one card per person, red, amber or green.
- **Tasks** (`/admin/tasks`): overdue, missed, completed, due soon, assigned, all open; filter by person, project and dates. Each task links to Todoist.
- **Team by month** (`/admin/team`): assigned, completed, late, missed, on-time % and overdue now per person, and a page per person with a day-by-day chart.
- **Daily Telegram report**: at 09:30 IST (changeable) for the day before, sent only to chats an admin switched on in Settings.

## The rules

- A task counts when it has someone assigned and sits in a project switched on in Settings (tests, demos and templates start switched off).
- **Missed**: still open after its due time. A date with no time means 11:59 pm India time that day. Settings can add extra minutes.
- What happens to a miss: **still not done**, **done late** (ticked after the due time), **date moved** (due date changed after it had passed) or **deleted**.
- **Completed**: who ticked it and when, from Todoist's activity log. Ticks made by a script or bot (not the Todoist app) are marked "by script".
- **On time %**: of the tasks due in the period, the share ticked by their due time.
- Each round of a repeating task counts on its own. A repeating task left unticked counts once until it is ticked.
- Counting starts from the date in Settings (1 December 2026).

## How it reads Todoist

`app/todoist.py` runs every 5 minutes (`ifa-monitor-sync.timer`):

1. Todoist Sync API v1: open tasks, people and projects. A full read once an hour; in between, only what changed.
2. Activity log: completions, re-assignments and deletions since the last run.
3. Works out misses and their outcomes, then reads new Telegram chats and sends the daily report when it is due.

Todoist limits requests per account, and the IFA account's token is also used by other automations, so a refused read now and then is normal: the next run catches up. The dashboard warns only when the data is more than 20 minutes old.

## Code

| Path | What |
|---|---|
| `app/main.py` | Web app: pages, logins, settings |
| `app/todoist.py` | Reads Todoist, stores the copy, works out misses |
| `app/monitor.py` | The questions the pages and the report ask (misses, completions, per-person totals) |
| `app/report.py` | Telegram: chat list and the daily report |
| `app/db.py` | SQLite tables |
| `app/auth.py` | Passwords (scrypt), sessions, lockout |
| `app/timeutil.py` | India time, Todoist due dates |
| `app/templates/`, `app/static/` | Pages and styles |
| `deploy/` | systemd services and timer, nginx, env example, password-log Apps Script |
| `tests/test_app.py` | Tests with made-up Todoist data |
| `manage.py` | Server commands |

## Install

```sh
sudo useradd --system --create-home --home-dir /opt/ifa-monitor ifa-monitor
sudo -u ifa-monitor mkdir -p /opt/ifa-monitor/code /opt/ifa-monitor/data
# copy this repository to /opt/ifa-monitor/code, then:
sudo chown -R ifa-monitor: /opt/ifa-monitor
sudo -u ifa-monitor python3 -m venv /opt/ifa-monitor/venv
sudo -u ifa-monitor /opt/ifa-monitor/venv/bin/pip install -r /opt/ifa-monitor/code/requirements.txt

sudo cp /opt/ifa-monitor/code/deploy/env.example /etc/ifa-monitor.env
sudo chown ifa-monitor: /etc/ifa-monitor.env && sudo chmod 600 /etc/ifa-monitor.env
sudo nano /etc/ifa-monitor.env   # Todoist API token, Telegram bot token, hosts

cd /opt/ifa-monitor/code
sudo -u ifa-monitor sh -c 'set -a; . /etc/ifa-monitor.env; /opt/ifa-monitor/venv/bin/python manage.py init'
sudo -u ifa-monitor sh -c 'set -a; . /etc/ifa-monitor.env; /opt/ifa-monitor/venv/bin/python manage.py create-admin anmol'

sudo cp deploy/ifa-monitor.service deploy/ifa-monitor-sync.service deploy/ifa-monitor-sync.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now ifa-monitor.service ifa-monitor-sync.timer
sudo cp deploy/nginx-ifa-monitor.conf /etc/nginx/sites-available/ifa-monitor
sudo ln -s /etc/nginx/sites-available/ifa-monitor /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
sudo certbot --nginx -d monitoring.insightfusionanalytics.com -d scorecard.insightfusionanalytics.com
```

Never commit `/etc/ifa-monitor.env` or any token. Passwords are never stored in plain text; the optional Google Sheet log records who set or changed a password and when, never the password.

## Server commands

```sh
cd /opt/ifa-monitor/code
sudo -u ifa-monitor sh -c 'set -a; . /etc/ifa-monitor.env; /opt/ifa-monitor/venv/bin/python manage.py sync'               # read Todoist now
sudo -u ifa-monitor sh -c 'set -a; . /etc/ifa-monitor.env; /opt/ifa-monitor/venv/bin/python manage.py report 2026-12-18'  # print a day's report
sudo -u ifa-monitor sh -c 'set -a; . /etc/ifa-monitor.env; /opt/ifa-monitor/venv/bin/python manage.py set-password anmol'
journalctl -u ifa-monitor-sync.service -n 20      # last Todoist reads
```

Passwords for any login can also be set from the dashboard (Logins page, and "My password").

## Tests

```sh
pip install -r requirements.txt pytest httpx
python3 -m pytest -q tests
```
