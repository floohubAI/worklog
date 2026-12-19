"""Read, build, and preserve the user's weekly Dashboard snapshots."""

from contextlib import nullcontext, closing, contextmanager
from datetime import date, datetime, time, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from worklog_update_guard import business_write
from worklog_projects import registered_projects, registry_path
from worklog_store import (
    PROTOCOL_V2_SCHEMA_VERSION, SCHEMA_VERSION, TASK_PRIORITIES, WorklogError, connect, metadata,
    project_db, require_project_id, schema_version,
)

DEFAULTS = {"enabled": True, "weekday": 6, "hour": 1, "minute": 0, "timezone": "system"}
DAILY_DEFAULTS = {"hour": 0, "minute": 0, "timezone": "system"}
REPORT_DEFAULTS = {"weeklySnapshot": DEFAULTS, "dailySnapshot": DAILY_DEFAULTS}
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


def read_config(path):
    document = read_json(path, {})
    if not isinstance(document, dict):
        raise ValueError("config.json")
    return document


def config_error(group, *, saving=False):
    code, kind = (("invalid_weekly_config", "周") if group == "weeklySnapshot"
                  else ("invalid_daily_config", "日"))
    action = "保存" if saving else "读取"
    return WorklogError(code, f"无法{action}{kind}快照配置。请核对 config.json。")


def validated_settings(group, values):
    if not isinstance(values, dict):
        raise ValueError(group)
    settings = {key: values.get(key, value) for key, value in REPORT_DEFAULTS[group].items()}
    limits = [("hour", 0, 23), ("minute", 0, 59)]
    if group == "weeklySnapshot":
        if type(settings["enabled"]) is not bool:
            raise ValueError("enabled")
        limits.append(("weekday", 1, 7))
    for key, low, high in limits:
        if type(settings[key]) is not int or not low <= settings[key] <= high:
            raise ValueError(key)
    if not isinstance(settings["timezone"], str) or not settings["timezone"]:
        raise ValueError("timezone")
    return settings, resolve_timezone(settings["timezone"])


CONFIG_ERRORS = (OSError, ValueError, ZoneInfoNotFoundError, RuntimeError)


def read_report_settings(group, directory=None):
    if not isinstance(group, str) or group not in REPORT_DEFAULTS:
        raise WorklogError("invalid_input", "报表设置请求无效。")
    root = user_dir() if directory is None else directory
    try:
        return validated_settings(group, read_config(root / "config.json").get(group, {}))
    except CONFIG_ERRORS as error:
        raise config_error(group) from error


def read_settings(directory=None):
    return read_report_settings("weeklySnapshot", directory)


@contextmanager
def config_lock(path):
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    fd = os.open(path.with_suffix(".lock"), os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(fd, "r+b") as lock:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield


def save_report_settings(group, values, directory=None):
    if (not isinstance(group, str) or group not in REPORT_DEFAULTS or not isinstance(values, dict)
            or values.keys() != REPORT_DEFAULTS[group].keys()):
        raise WorklogError("invalid_input", "请填写该报表的全部设置。")
    root = user_dir() if directory is None else directory
    path = root / "config.json"
    try:
        with business_write() if directory is None else nullcontext(), config_lock(path):
            destination = path.resolve(strict=True) if path.is_symlink() else path
            document = read_config(destination)
            settings, _ = validated_settings(group, values)
            previous = document.get(group)
            document[group] = {**(previous if isinstance(previous, dict) else {}), **settings}
            save_json(destination, document)
            return validated_settings(group, read_config(destination)[group])[0]
    except CONFIG_ERRORS as error:
        raise config_error(group, saving=True) from error


def initialize_daily_settings(directory):
    path = directory / "config.json"
    try:
        with config_lock(path):
            destination = path.resolve(strict=True) if path.is_symlink() else path
            document = read_config(destination)
            settings, zone = validated_settings("dailySnapshot", document.get("dailySnapshot", {}))
            if "dailySnapshot" not in document:
                if not destination.exists():
                    document["weeklySnapshot"] = DEFAULTS
                document["dailySnapshot"] = settings
                save_json(destination, document)
            return settings, zone
    except CONFIG_ERRORS as error:
        raise config_error("dailySnapshot") from error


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
    if not isinstance(value, str):
        raise ValueError("Expected an ISO 8601 timestamp")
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
              or (kind == "task-resume" and status == "IN_PROGRESS")
              or (kind == "task-blockers" and was_blocked and not blocked)):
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
    for item in registered_projects(registry):
        project_id = item["project_id"]
        if project_id in projects_by_id:
            continue
        path = item["path"]
        root = Path(path)
        name = item.get("name", root.name or path)
        if item["status"] == "duplicate_project":
            missing_by_id[project_id] = {"id": project_id, "name": name, "reason": "duplicate_project"}
            continue
        if item["status"] != "available":
            missing_by_id.setdefault(project_id, {"id": project_id, "name": name})
            continue
        try:
            database = project_db(root)
            if database.resolve() != database or not database.is_file():
                raise OSError("Project database unavailable")
            # Wait for writers that entered a transaction before the cutoff before taking a read snapshot.
            writable = os.access(database, os.W_OK) and os.access(database.parent, os.W_OK)
            with closing(connect(database, "rw" if writable else "ro")) as db, db:
                db.execute("BEGIN IMMEDIATE" if writable else "BEGIN")
                if not PROTOCOL_V2_SCHEMA_VERSION <= schema_version(db) <= SCHEMA_VERSION:
                    raise WorklogError("upgrade_required", "Project schema is unsupported.")
                project = metadata(db)
                require_project_id(project, project_id)
                name = project["name"]
                project_result = project_totals(db, start, end)
        except (OSError, RuntimeError, ValueError, TypeError, KeyError, sqlite3.Error, WorklogError):
            missing_by_id[project_id] = {"id": project_id, "name": name}
        else:
            missing_by_id.pop(project_id, None)
            projects_by_id[project_id] = {"id": project_id, "name": name, **project_result}
    projects = list(projects_by_id.values())
    return projects, list(missing_by_id.values()), report_totals(projects)


def report_totals(projects):
    totals = empty_totals()
    for project in projects:
        totals["records"] += project["records"]
        for series in SERIES:
            for level in PRIORITIES:
                totals[series][level] += project[series][level]
    return totals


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


def get_report(kind, period=None, *, directory=None, project_ids=None):
    """Read a saved report and limit the returned projects to the caller's scope."""
    directory = user_dir() if directory is None else directory
    if kind == "daily":
        from worklog_daily import load_snapshots as load_daily_snapshots

        snapshots = load_daily_snapshots(directory)
        date_key = "date"
    elif kind == "weekly":
        snapshots = load_snapshots(directory)
        date_key = "end"
    else:
        raise WorklogError("invalid_input", "Report type must be daily or weekly.")
    if period is not None:
        try:
            if not isinstance(period, str):
                raise ValueError
            if kind == "weekly" and "T" in period:
                expected = datetime.fromisoformat(period.replace("Z", "+00:00"))
                if expected.tzinfo is None:
                    raise ValueError
                snapshots = [item for item in snapshots if parse_time(item[date_key]) == expected]
            else:
                expected = date.fromisoformat(period)
                snapshots = [item for item in snapshots if item[date_key][:10] == expected.isoformat()]
        except (TypeError, ValueError) as exc:
            raise WorklogError("invalid_input", "Report period must be an ISO 8601 date or weekly cutoff.") from exc
    snapshot = snapshots[-1] if snapshots else None
    if snapshot is None:
        return {"type": kind, "state": "no_snapshot", "snapshot": None}
    state = "saved"
    if project_ids is not None:
        allowed = set(project_ids)
        try:
            projects = [item for item in snapshot["projects"] if item["id"] in allowed]
            missing = [item for item in snapshot.get("missingProjects", ()) if item["id"] in allowed]
            if allowed - {item["id"] for item in projects}:
                state = "project_unmeasured"
            # Only pass through known metadata so unrecognized historical fields cannot expand access.
            snapshot = {key: snapshot[key] for key in ("date", "start", "end", "timezone", "savedAt")
                        if key in snapshot}
            snapshot.update(projects=projects, missingProjects=missing, totals=report_totals(projects))
        except (KeyError, TypeError, ValueError) as exc:
            raise WorklogError("invalid_report", "The saved report is unreadable.") from exc
    return {"type": kind, "state": state, "snapshot": snapshot}
