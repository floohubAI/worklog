"""Open the fixed macOS update detail and submit background notifications."""

from contextlib import contextmanager
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

from worklog_weekly import read_json, save_json

APP_NAME = "workLog Updates.app"
APP_EXECUTABLE = f"{APP_NAME}/Contents/MacOS/worklog-updates"
OPEN_ERROR = "本机的 workLog 更新详情不可用。"
RETRY_DELAY_SECONDS = 300


def app_path(home):
    return Path(home) / ".agents/skills/worklog/native" / APP_NAME


def installed_app(home):
    app = app_path(home)
    executable = app.parent / APP_EXECUTABLE
    if sys.platform == "darwin" and executable.is_file() and os.access(executable, os.X_OK):
        return app
    return None


def open_detail(*, home=None):
    home = Path.home() if home is None else Path(home)
    app = installed_app(home)
    try:
        if app is not None:
            subprocess.run(["/usr/bin/open", "-a", str(app), "--args", "--detail-home", str(home.absolute())],
                           check=True, capture_output=True, timeout=8)
            return {"state": "opened"}
    except (OSError, subprocess.SubprocessError):
        pass
    return {"state": "unavailable", "code": "update_detail_unavailable", "message": OPEN_ERROR}


@contextmanager
def delivery_lock(directory):
    fd = os.open(directory / "delivery.lock", os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(fd, "r+b") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield


def notification_id(pairs):
    key = json.dumps(sorted(pairs), separators=(",", ":"), ensure_ascii=True).encode("ascii")
    return f"worklog-update-{sha256(key).hexdigest()}"


def submit(app, directory, pairs, *, home):
    with TemporaryDirectory(prefix="request-", dir=directory) as request_directory:
        receipt = Path(request_directory) / "receipt"
        subprocess.run(
            ["/usr/bin/open", "-g", "-n", "-a", str(app), "--args", "--notify",
             receipt.parent.name, str(len(pairs)), notification_id(pairs), str(home.absolute())],
            check=True, capture_output=True, timeout=8,
        )
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if receipt.is_file():
                state = receipt.read_text(encoding="ascii")
                return state if state in {"submitted", "permission_required"} else "unavailable"
            time.sleep(0.1)
    return "unavailable"


def notify(snapshot, *, home=None):
    """Persist only Mac notification requests that the system accepted."""
    home = Path.home() if home is None else Path(home)
    pairs = {(row["installation_id"], row["target"]["version"]): (row.get("last_attempt") or {}).get("id")
             for row in snapshot.get("installations", ())
             if row.get("status") == "update_available" and (row.get("target") or {}).get("version")}
    if not pairs or not snapshot.get("auto_enabled"):
        return {"state": "idle"}
    app = installed_app(home)
    if app is None:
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
                state = submit(app, directory, pending, home=home)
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
