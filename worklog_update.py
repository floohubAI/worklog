"""Share installation update checks and results across local workLog clients."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import sys
from uuid import uuid4

from worklog_schedule import SCHEDULE_ERRORS, paths, read_registration
from worklog_update_sources import discover_installations, query_updates
from worklog_store import WorklogError
from worklog_update_guard import blocked, business_write
from worklog_weekly import read_json, save_json, timestamp


def utc_now():
    return datetime.now(timezone.utc)


@contextmanager
def check_lock(directory):
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    fd = os.open(directory / "update-check.lock", os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(fd, "r+b") as file:
        fcntl.flock(file.fileno(), fcntl.LOCK_EX)
        yield


def update_directory(home):
    return paths(Path.home() if home is None else Path(home))[0]


def inventory(home, directory, *, opencode_inventory=None):
    try:
        registration = read_registration(directory / "schedule.json")
    except (OSError, ValueError):
        registration = {}
    environ = None
    if cache := registration.get("opencodeCacheHome"):
        environ = os.environ.copy() if home is None else {"PATH": os.environ.get("PATH", os.defpath)}
        environ["XDG_CACHE_HOME"] = cache
    options = {"opencode_inventory": opencode_inventory} if opencode_inventory is not None else {}
    return discover_installations(home, config_paths=registration.get("profiles", {}), environ=environ, **options)


def read_histories(path):
    histories = read_json(path, {})
    if isinstance(histories, dict) and all(isinstance(history, dict) for history in histories.values()):
        for history in histories.values():
            for key in ("last_attempt", "last_success", "last_failure"):
                attempt = history.get(key)
                if attempt is not None and (not isinstance(attempt, dict) or not isinstance(attempt.get("at"), str)):
                    raise ValueError("无法读取更新检查记录。请核对 update-status.json。")
        return histories
    raise ValueError("无法读取更新检查记录。请核对 update-status.json。")


def history_for(installation, histories):
    history = histories.get(installation["installation_id"], {})
    return history if history.get("fingerprint") == installation["fingerprint"] else {}


def snapshot(installations, histories):
    # Keep the retired scheduling fields readable by older UI and CLI clients.
    rows = []
    for installation in installations:
        history = history_for(installation, histories)
        attempt = history.get("last_attempt")
        success = history.get("last_success")
        rows.append({
            **installation,
            "channel": success["channel"] if success else installation["channel"],
            "status": attempt["status"] if attempt else "pending",
            "message": attempt["message"] if attempt else None,
            "target": success["target"] if success else None,
            "last_attempt": attempt,
            "last_success": success,
            "last_failure": history.get("last_failure"),
            "next_auto_check_at": None,
        })
    return {"auto_enabled": False, "installations": rows}


def status(*, home=None):
    """Return current local inventory and the most recently saved results."""
    directory = update_directory(home)
    installations = inventory(home, directory)
    histories = read_histories(directory / "update-status.json")
    return {"state": "ready", **snapshot(installations, histories)}


def disabled_check():
    return {"state": "disabled", "auto_enabled": False, "installations": [],
            "checked_installation_ids": [], "reused_installation_ids": []}


def check(trigger, *, home=None, clock=None):
    """Check manually requested installations in one shared batch."""
    if trigger == "auto":
        return disabled_check()
    if trigger != "manual":
        raise ValueError("更新检查只支持手动触发。")
    directory = update_directory(home)
    if blocked(directory):
        return {**status(home=home), "state": "not_changed"}
    clock = utc_now if clock is None else clock
    status_path = directory / "update-status.json"

    # Compare attempts before and after acquiring the lock. A manual request
    # may still have work to do if the other checker only queried some rows.
    observed = read_histories(status_path)
    with check_lock(directory):
        histories = read_histories(status_path)
        installations = inventory(home, directory)
        selected = []
        reused = []
        for row in installations:
            history = history_for(row, histories)
            previous = history_for(row, observed)
            if history.get("last_attempt") != previous.get("last_attempt"):
                reused.append(row["installation_id"])
            else:
                selected.append(row)

        checked = []
        if selected:
            results = query_updates(selected)
            installations = inventory(home, directory)
            fingerprints = {row["installation_id"]: row["fingerprint"] for row in installations}
            completed = timestamp(clock())
            for result in results:
                identity = result["installation_id"]
                checked.append(identity)
                if fingerprints.get(identity) != result["fingerprint"]:
                    continue
                history = {**history_for(result, histories), "fingerprint": result["fingerprint"]}
                attempt = {
                    "id": uuid4().hex, "at": completed, "trigger": trigger,
                    "status": result["status"], "message": result["message"],
                }
                history["last_attempt"] = attempt
                if result["status"] == "failed":
                    history["last_failure"] = attempt
                else:
                    history["last_success"] = {**attempt, "target": result["target"], "channel": result["channel"]}
                histories[identity] = history
            try:
                with business_write(home):
                    save_json(status_path, histories)
            except WorklogError as error:
                if error.code != "update_verification_pending":
                    raise
                return {**status(home=home), "state": "not_changed"}

        state = "checked" if checked else "reused" if reused else "waiting"
        return {
            "state": state, **snapshot(installations, histories),
            "checked_installation_ids": checked, "reused_installation_ids": reused,
        }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("status", "check", "set-auto"):
        commands.add_parser(name).add_argument("--home", type=Path)
    commands.choices["check"].add_argument("--trigger", choices=("auto", "manual"), required=True)
    commands.choices["set-auto"].add_argument("setting", choices=("on", "off"))
    args = parser.parse_args(argv)
    try:
        if args.command == "status":
            result = status(home=args.home)
        elif args.command == "check":
            result = check(args.trigger, home=args.home)
        elif args.setting == "off":
            result = disabled_check()
        else:
            raise ValueError("自动检查更新已停用，请手动检查更新。")
    except SCHEDULE_ERRORS as error:
        result = {"state": "unavailable", "message": str(error)}
    print(json.dumps(result, ensure_ascii=False))
    return int(result["state"] == "unavailable")


if __name__ == "__main__":
    sys.exit(main())
