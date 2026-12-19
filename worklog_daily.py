"""Build and present Dashboard snapshots keyed by their original calendar dates."""

from datetime import date, datetime, time, timedelta, timezone

from worklog_store import WorklogError
from worklog_weekly import (
    collect_projects, parse_time, read_json, read_report_settings, save_json, timestamp, user_dir,
)

DAY = timedelta(days=1)
WINDOW_DAYS = 7


def local_instant(day, clock, zone):
    wall_time = datetime.combine(day, clock)
    first = wall_time.replace(tzinfo=zone).astimezone(timezone.utc)
    if first.astimezone(zone).replace(tzinfo=None) == wall_time:
        return first.astimezone(zone)

    # A forward clock change skipped the requested time. The two offsets
    # bracket the transition. Find its first whole second in the new offset.
    other = wall_time.replace(tzinfo=zone, fold=1).astimezone(timezone.utc)
    low, high = sorted((first, other))
    while high - low > timedelta(seconds=1):
        middle = low + timedelta(seconds=(high - low) // timedelta(seconds=1) // 2)
        if middle.astimezone(zone).replace(tzinfo=None) < wall_time:
            low = middle
        else:
            high = middle
    return high.astimezone(zone)


def window_days(now, zone):
    today = now.astimezone(zone).date()
    return [today - index * DAY for index in range(WINDOW_DAYS, 0, -1)]


def day_interval(day, zone):
    return local_instant(day, time.min, zone), local_instant(day + DAY, time.min, zone)


def snapshot_path(directory, day):
    return directory / "daily" / f"{day.isoformat()}.json"


def read_snapshot(directory, day):
    try:
        snapshot = read_json(snapshot_path(directory, day), None)
        if not isinstance(snapshot, dict) or snapshot.get("date") != day.isoformat():
            return None
        for key in ("start", "end", "savedAt"):
            parse_time(snapshot[key])
        if (isinstance(snapshot["timezone"], str) and isinstance(snapshot["projects"], list)
                and isinstance(snapshot["missingProjects"], list) and isinstance(snapshot["totals"], dict)):
            return snapshot
    except (OSError, AttributeError, KeyError, TypeError, ValueError, RecursionError):
        pass
    return None


def load_snapshots(directory):
    snapshots = []
    for path in sorted((directory / "daily").glob("*.json")):
        try:
            day = date.fromisoformat(path.stem)
        except ValueError:
            continue
        if day.isoformat() == path.stem:
            snapshot = read_snapshot(directory, day)
            if snapshot is not None:
                snapshots.append(snapshot)
    return snapshots


def prune_snapshots(directory, oldest):
    for path in (directory / "daily").glob("*.json"):
        try:
            day = date.fromisoformat(path.stem)
        except ValueError:
            continue
        if day.isoformat() == path.stem and day < oldest:
            path.unlink(missing_ok=True)


def update_snapshots(directory, now, settings, zone, *, backfill):
    """Called while holding the shared schedule lock."""
    dates = window_days(now, zone)
    clock = time(settings["hour"], settings["minute"])
    saved = 0
    for day in dates:
        if not backfill and now.astimezone(timezone.utc) < local_instant(
                day + DAY, clock, zone).astimezone(timezone.utc):
            continue
        if read_snapshot(directory, day) is not None:
            continue
        start, end = day_interval(day, zone)
        projects, missing, totals = collect_projects(directory / "projects.json", start, end)
        if backfill and not projects:
            return {"state": "waiting", "saved": saved}, False
        save_json(snapshot_path(directory, day), {
            "date": day.isoformat(), "start": start.isoformat(), "end": end.isoformat(),
            "timezone": zone.key, "savedAt": timestamp(now),
            "projects": projects, "missingProjects": missing, "totals": totals,
        })
        saved += 1
    prune_snapshots(directory, dates[0])
    return {"state": "saved" if saved else "waiting", "saved": saved}, True


def dashboard_daily(now=None, directory=None):
    now = datetime.now(timezone.utc) if now is None else now
    directory = user_dir() if directory is None else directory
    try:
        _, zone = read_report_settings("dailySnapshot", directory)
    except WorklogError:
        zone = timezone.utc
    days = []
    latest = None
    for day in window_days(now, zone):
        snapshot = read_snapshot(directory, day)
        if snapshot is None:
            start, end = day_interval(day, zone)
            current = {"start": start.isoformat(), "end": end.isoformat(),
                       "timezone": getattr(zone, "key", "UTC")}
        else:
            latest = snapshot
            current = {key: snapshot[key] for key in ("start", "end", "timezone")}
        days.append({"date": day.isoformat(), **current, "snapshot": snapshot})
    return {"latest": latest, "days": days}
