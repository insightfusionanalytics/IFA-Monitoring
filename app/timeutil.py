"""Times. Stored as UTC 'YYYY-MM-DD HH:MM:SS'; shown and grouped by India time."""
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))


def now_utc():
    return datetime.now(timezone.utc).replace(microsecond=0)


def iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def parse(s):
    return datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)


def ist_day(dt):
    return dt.astimezone(IST).strftime("%Y-%m-%d")


def today_ist():
    return ist_day(now_utc())


def day_start_utc(day):
    """India midnight of a YYYY-MM-DD day, as a UTC datetime."""
    return datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=IST).astimezone(timezone.utc)


def from_api(s, floating_tz=IST):
    """Todoist/API time string -> UTC datetime. Times with no zone are India time."""
    if not s:
        return None
    s = s.strip().replace("T", " ")
    if s.endswith("Z"):
        s, tz = s[:-1], timezone.utc
    elif len(s) > 19 and s[-6] in "+-" and s[-3] == ":":
        sign = 1 if s[-6] == "+" else -1
        tz = timezone(sign * timedelta(hours=int(s[-5:-3]), minutes=int(s[-2:])))
        s = s[:-6]
    else:
        tz = floating_tz
    s = s.split(".")[0]
    fmt = "%Y-%m-%d %H:%M:%S" if len(s) > 16 else "%Y-%m-%d %H:%M"
    return datetime.strptime(s, fmt).replace(tzinfo=tz).astimezone(timezone.utc)


def due_info(due):
    """Todoist due/deadline dict -> (due_day IST, has_time, due_end UTC datetime) or (None, 0, None).

    A date with no time is due by the end of that day, India time."""
    if not due or not due.get("date"):
        return None, 0, None
    d = due["date"]
    if len(d) == 10:
        end = datetime.strptime(d, "%Y-%m-%d").replace(hour=23, minute=59, second=59, tzinfo=IST)
        return d, 0, end.astimezone(timezone.utc)
    end = from_api(d)
    return ist_day(end), 1, end


def month_bounds(month):
    """'2026-12' -> ('2026-12-01', '2027-01-01')."""
    y, m = map(int, month.split("-"))
    nxt = f"{y + 1}-01" if m == 12 else f"{y}-{m + 1:02d}"
    return f"{month}-01", f"{nxt}-01"
