"""Read, build, and preserve the user's weekly Dashboard snapshots."""

from contextlib import closing
from datetime import datetime, time, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from worklog_projects import read_registry, registry_path
from worklog_store import (
    SCHEMA_VERSION, TASK_PRIORITIES, WorklogError, connect, metadata,
    project_db, require_project_id, schema_version,
)

DEFAULTS = {"enabled": True, "weekday": 6, "hour": 1, "minute": 0, "timezone": "system"}
SERIES = ("created", "advanced", "completed")
PRIORITIES = (*TASK_PRIORITIES, "unset")
WEEK = timedelta(weeks=1)


def user_dir():
    return registry_path().parent


def read_json(path, fallback):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return fallback


def save_json(path, value, *, preserve=False):
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            with file:
                json.dump(value, file, ensure_ascii=False, sort_keys=True)
                file.write("\n")
                file.flush()
                os.fsync(file.fileno())
            if preserve:
                try:
                    os.link(temporary, path)
                except FileExistsError:
                    return False
            else:
                os.replace(temporary, path)
            return True
        finally:
            temporary.unlink(missing_ok=True)


def resolve_timezone(name):
    if name != "system":
        return ZoneInfo(name)
    localtime = Path("/etc/localtime")
    try:
        target = localtime.resolve(strict=True)
        if "zoneinfo" in target.parts:
            name = "/".join(target.parts[target.parts.index("zoneinfo") + 1:])
            return ZoneInfo(name)
    except (OSError, ZoneInfoNotFoundError):
        pass
    with localtime.open("rb") as file:
        return ZoneInfo.from_file(file, key=datetime.now().astimezone().tzname())


def read_settings(directory=None):
    root = user_dir() if directory is None else directory
    try:
        document = read_json(root / "config.json", {})
        weekly = document.get("weeklySnapshot", {}) if isinstance(document, dict) else None
        if not isinstance(weekly, dict):
            raise ValueError("weeklySnapshot")
        settings = {key: weekly.get(key, value) for key, value in DEFAULTS.items()}
        if type(settings["enabled"]) is not bool:
            raise ValueError("enabled")
        for key, low, high in (("weekday", 1, 7), ("hour", 0, 23), ("minute", 0, 59)):
            if type(settings[key]) is not int or not low <= settings[key] <= high:
                raise ValueError(key)
        if not isinstance(settings["timezone"], str) or not settings["timezone"]:
            raise ValueError("timezone")
        zone = resolve_timezone(settings["timezone"])
    except (OSError, ValueError, ZoneInfoNotFoundError) as error:
        raise WorklogError("invalid_weekly_config", "无法读取周快照配置。请核对 config.json。") from error
    return settings, zone


def timestamp(value):
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def last_cutoff(now, settings, zone):
    local = now.astimezone(zone)
    day = local.date() - timedelta(days=(local.isoweekday() - settings["weekday"]) % 7)
    due = datetime.combine(day, time(settings["hour"], settings["minute"]), zone)
    return due if timestamp(due) <= timestamp(now) else due - WEEK


def empty_totals():
    return {**{key: dict.fromkeys(PRIORITIES, 0) for key in SERIES}, "records": 0}


def parse_time(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def has_session(row):
    return bool(row["session_id"]) and not (
        row["session_id"] == "global" and (row["client"] or "").endswith("-dashboard")
    )


def project_totals(db, start, end):
    start, end = (item.astimezone(timezone.utc) for item in (start, end))

    def within(at):
        return start <= parse_time(at) < end

    tasks = db.execute("SELECT task_id, priority, created_at FROM tasks").fetchall()
    priority = {row["task_id"]: row["priority"] or "unset" for row in tasks}
    events = {"created": {row["task_id"] for row in tasks if within(row["created_at"])},
              "advanced": set(), "completed": set()}
    previous = {}
    for row in db.execute("SELECT payload, task_v2_json FROM changes ORDER BY seq"):
        change = json.loads(row["payload"])
        at = parse_time(change["committed_at"])
        if at >= end:
            continue
        task = change["task"]
        task_id = task["task_id"]
        projection = json.loads(row["task_v2_json"]) if row["task_v2_json"] else {}
        blocked = bool(projection.get("blocker_refs"))
        status = task["status"]
        before, was_blocked = previous.get(task_id, (None, False))
        previous[task_id] = status, blocked
        if at < start:
            continue
        kind = change["kind"]
        if kind == "task-complete":
            events["completed"].add(task_id)
        elif (kind == "checkpoint" or (kind in ("claim", "task-start") and before == "TODO" and status == "IN_PROGRESS")
              or kind == "task-resume" or (kind == "task-blockers" and was_blocked and not blocked)):
            events["advanced"].add(task_id)

    totals = empty_totals()
    for row in db.execute("SELECT e.kind, e.task_id, e.recorded_at, r.session_id, r.client FROM entries e "
                          "JOIN task_runs r ON r.run_id = e.run_id"):
        if within(row["recorded_at"]) and has_session(row):
            totals["records"] += 1
    for row in db.execute("SELECT kind, COALESCE(task_id, related_task_id) AS task_id, recorded_at, session_id, client "
                          "FROM context_records WHERE kind IN ('PROGRESS', 'DECISION', 'BLOCKER') "
                          "AND COALESCE(task_id, related_task_id) IS NOT NULL"):
        if within(row["recorded_at"]):
            if row["kind"] == "PROGRESS":
                events["advanced"].add(row["task_id"])
            if has_session(row):
                totals["records"] += 1
    for series, items in events.items():
        for task_id in items:
            totals[series][priority.get(task_id, "unset")] += 1
    return totals


def collect_projects(registry, start, end):
    projects_by_id = {}
    missing_by_id = {}
    for path, item in read_registry(registry).items():
        project_id = item["project_id"]
        if project_id in projects_by_id:
            continue
        root = Path(path)
        name = root.name or path
        try:
            database = project_db(root)
            if database.resolve() != database or not database.is_file():
                raise OSError("Project database unavailable")
            # Wait for writers that entered a transaction before the cutoff before taking a read snapshot.
            writable = os.access(database, os.W_OK) and os.access(database.parent, os.W_OK)
            with closing(connect(database, "rw" if writable else "ro")) as db, db:
                db.execute("BEGIN IMMEDIATE" if writable else "BEGIN")
                if schema_version(db) != SCHEMA_VERSION:
                    raise WorklogError("upgrade_required", "Project schema is unsupported.")
                project = metadata(db)
                require_project_id(project, project_id)
                name = project["name"]
                project_result = project_totals(db, start, end)
        except (OSError, ValueError, TypeError, KeyError, sqlite3.Error, WorklogError):
            missing_by_id[project_id] = {"id": project_id, "name": name}
        else:
            missing_by_id.pop(project_id, None)
            projects_by_id[project_id] = {"id": project_id, "name": name, **project_result}
    projects = list(projects_by_id.values())
    totals = empty_totals()
    for project in projects:
        totals["records"] += project["records"]
        for series in SERIES:
            for level in PRIORITIES:
                totals[series][level] += project[series][level]
    return projects, list(missing_by_id.values()), totals


def snapshot_path(directory, end):
    return directory / "weekly" / f"{end.astimezone(timezone.utc):%Y%m%dT%H%M%SZ}.json"


def make_snapshot(directory, end, zone, now):
    path = snapshot_path(directory, end)
    if path.exists():
        return False
    start = end - WEEK
    projects, missing, totals = collect_projects(directory / "projects.json", start, end)
    return save_json(path, {"start": start.isoformat(), "end": end.isoformat(),
                            "timezone": zone.key, "savedAt": timestamp(now),
                            "projects": projects, "missingProjects": missing, "totals": totals}, preserve=True)


def load_snapshots(directory):
    snapshots = []
    for path in (directory / "weekly").glob("*.json"):
        try:
            data = read_json(path, {})
            if not isinstance(data, dict) or not {"start", "end", "projects", "totals"} <= data.keys():
                continue
            parse_time(data["start"])
            parse_time(data["end"])
            snapshots.append(data)
        except (OSError, TypeError, ValueError):
            continue
    return sorted(snapshots, key=lambda item: parse_time(item["end"]))


def dashboard_weekly(now=None, directory=None):
    now = datetime.now(timezone.utc) if now is None else now
    directory = user_dir() if directory is None else directory
    warning = None
    try:
        settings, zone = read_settings(directory)
    except WorklogError as error:
        settings, zone = DEFAULTS, timezone.utc
        warning = str(error)
    cutoff = last_cutoff(now, settings, zone)
    snapshots = [item for item in load_snapshots(directory) if parse_time(item["end"]) <= now]
    # Keep historical windows visible after timezone and schedule changes.
    weeks = [{"start": item["start"], "end": item["end"], "snapshot": item}
             for item in snapshots if parse_time(item["end"]) > cutoff - 6 * WEEK]
    for index in reversed(range(6)):
        end = cutoff - index * WEEK
        if not any(abs(parse_time(item["end"]) - end) < timedelta(days=3) for item in weeks if item["snapshot"]):
            weeks.append({"start": (end - WEEK).isoformat(), "end": end.isoformat(), "snapshot": None})
    weeks = sorted(weeks, key=lambda item: parse_time(item["end"]))[-6:]
    return {"settings": settings, "latest": snapshots[-1] if snapshots else None,
            "weeks": weeks, **({"warning": warning} if warning else {})}
