# IFA Monitoring

Dashboard: https://monitoring.insightfusionanalytics.com
Server: IFA Server, code in /opt/ifa-collector, data in /var/lib/ifa-collector/collector.db,
settings and keys in /etc/ifa-monitor.env and the client lists in /etc/ifa-monitor-v1.json (owner root, group ifa-monitor, mode 640; never in this repo). Backups in /opt/ifa-monitor-backup.

## What runs (systemd timers, as user ifa-monitor)
| Service | When | What |
|---|---|---|
| ifa-collector-ingest.service | always, 127.0.0.1:8099 | web app (app.py) + WhatsApp intake /api/scan/whatsapp |
| ifa-telegram-bot.service | always | telegram_bot.py: saves messages from groups @ifa_monitoring_bot is in (telegram_poll.py) and answers commands in the one connected team group (/connect) and in private chats (commands.py) |
| ifa-collector-todoist.timer | every 10 min | todoist_poll.py: projects, open tasks, comments, completed tasks |
| ifa-collector-upwork.timer | every 10 min | upwork_poll.py: rooms from the Upwork agent DB (/opt/upwork-agent/data/agent.db, read only) |
| ifa-collector-rules.timer | every 10 min | rules.py: categories, rule checks, Checks log |
| ifa-collector-ai.timer | 14:00 and 22:00 IST | ai.py (Groq, free plan, max 10 calls) then rules.py |
WhatsApp comes from the Chrome extension (../whatsapp-extension), every 30 min while WhatsApp Web is open.

## Files
- app.py: pages (Not done, What we read, Checks) and WhatsApp intake. static/style.css: same look as the IFA Upwork dashboard.
- coverage.py: what is read, source health. checklist_places.json: phase-1 places from the monitoring checklist.
- rules.py: exact checks (reply within 24 h, overdue / repeating Todoist tasks); closes items by itself.
- ai.py: AI checks (promises, requests, meetings, files) with quote checks; unsure = review.
- categorize.py: category and project for every chat, room and Todoist project (admin changes are kept).
- common.py: database and masking. manage.py: `python3 manage.py invite <user> admin` prints a one-time password link.
- tests/: run `for t in tests/test_*.py; do python3 $t | tail -1; done` (all should say "all passed").

## Sign-in
Off for now (OPEN_ACCESS=1 in /etc/ifa-monitor.env). Set it to 0 and restart ifa-collector-ingest to turn sign-in back on.
- blueprint.py: one ID per rule (PM-TD-02 = Project Management, Check Todoist tasks, rule 2), the same in the Todoist blueprint, on the dashboard, in the Excel and on the Todoist cards. IDs are never renumbered. `--write` puts them in front of the rule names.
- todoist_push.py: keeps the boards in "Tasks Not Done" (one per category, plus Old backlog) the same as the dashboard, every 5 minutes and after each check run. `--test` compares the page with Todoist card by card; `--test --each` prints every pair.
- numbering.py: a permanent number for everything we check (W003 WhatsApp, G Telegram, U Upwork room, P Todoist project, T Todoist task, C CRM client, M team member) and one ID per check on it: W003-PM-WA-07. Given once in the check run (table `numbers`), never reused; renaming keeps the number.
- commands.py: the Telegram commands (date, deadline, assign, done, line, card, wrong, undo). Shows the change, waits for Yes, logs everything (cmd_log), never deletes. `commands.py invite "Full Name"` prints a personal one-time link, `commands.py remove "Full Name"` takes access away. Also the Wrong flag button and page (/wrong).
