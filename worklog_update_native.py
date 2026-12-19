"""Send best-effort macOS notifications from the existing background task."""

from contextlib import contextmanager
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from worklog_weekly import read_json, save_json

RETRY_DELAY_SECONDS = 300


@contextmanager
def delivery_lock(directory):
    fd = os.open(directory / "delivery.lock", os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR, 0o600)
    with os.fdopen(fd, "r+b") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield


def notification_id(pairs):
    key = json.dumps(sorted(pairs), separators=(",", ":"), ensure_ascii=True).encode("ascii")
    return f"worklog-update-{sha256(key).hexdigest()}"


def submit(count):
    message = f"workLog 有可用更新（{count} 项）。请在工作台或项目侧栏查看版本并发起升级请求。"
    subprocess.run(
        ["/usr/bin/osascript", "-e", f'display notification "{message}" with title "workLog 更新"'],
        check=True, capture_output=True, timeout=8,
    )


def notify(snapshot, *, home=None):
    """Deduplicate submitted notifications, which macOS may suppress."""
    home = Path.home() if home is None else Path(home)
    pairs = {(row["installation_id"], row["target"]["version"]): (row.get("last_attempt") or {}).get("id")
             for row in snapshot.get("installations", ())
             if row.get("status") == "update_available" and (row.get("target") or {}).get("version")}
    if not pairs or not snapshot.get("auto_enabled"):
        return {"state": "idle"}
    if sys.platform != "darwin":
        return {"state": "unavailable"}
    directory = home / ".local/share/worklog/update-notifications"
    try:
        directory.mkdir(parents=True, mode=0o700, exist_ok=True)
        with delivery_lock(directory):
            settings = read_json(directory.parent / "update-config.json", {})
            histories = read_json(directory.parent / "update-status.json", {})
            if not isinstance(settings, dict) or not isinstance(histories, dict):
                return {"state": "unavailable"}
            if settings.get("enabled", True) is not True:
                return {"state": "idle"}
            ledger = directory / "submitted.json"
            submitted = read_json(ledger, {})
            if not isinstance(submitted, dict) or not all(
                isinstance(versions, list) and all(isinstance(version, str) for version in versions)
                for versions in submitted.values()
            ):
                return {"state": "unavailable"}
            pending = []
            for (identity, version), attempt_id in sorted(pairs.items()):
                current = histories.get(identity, {})
                attempt = current.get("last_attempt") if isinstance(current, dict) else None
                if attempt_id is not None and (not isinstance(attempt, dict) or attempt.get("id") != attempt_id):
                    continue
                if version not in submitted.get(identity, ()):
                    pending.append((identity, version))
            if not pending:
                return {"state": "idle"}
            retry_path = directory / "retry.json"
            retry = read_json(retry_path, {})
            key = notification_id(pending)
            now = time.time()
            if (isinstance(retry, dict) and retry.get("id") == key
                    and retry.get("state") in {"permission_required", "unavailable"}
                    and isinstance(retry.get("at"), (int, float))
                    and 0 <= now - retry["at"] < RETRY_DELAY_SECONDS):
                return {"state": retry["state"]}
            try:
                submit(len(pending))
                state = "submitted"
            except (OSError, subprocess.SubprocessError):
                state = "unavailable"
            if state == "submitted":
                for identity, version in pending:
                    submitted.setdefault(identity, []).append(version)
                save_json(ledger, submitted)
                retry_path.unlink(missing_ok=True)
            else:
                save_json(retry_path, {"id": key, "state": state, "at": time.time()})
            return {"state": state}
    except (OSError, ValueError, subprocess.SubprocessError):
        return {"state": "unavailable"}
