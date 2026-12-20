"""Register and run the shared macOS workLog LaunchAgent."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
from tempfile import NamedTemporaryFile

from worklog_daily import update_snapshots
from worklog_host_config import (
    JSON_COMMENTS, JSON_TRAILING_COMMA, OPENCODE_PACKAGE, config_paths, opencode_registrations,
    opencode_selector, opencode_worklog,
)
from worklog_update_guard import blocked, business_write
from worklog_store import WorklogError
from worklog_runtime_files import SCHEDULE_FILES as RUNTIME_FILES
from worklog_weekly import (
    DEFAULTS, initialize_daily_settings, last_cutoff, load_snapshots, make_snapshot, parse_time,
    read_json, read_settings, save_json, timestamp,
)

LABEL = "ai.floohub.worklog.weekly"
CLIENTS = ("codex", "dsh", "opencode")
CODEX_PLUGIN = re.compile(r"worklog-codex@worklog-codex(?:-local)?")
CODEX_DESKTOP = (
    "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex",
    "/Applications/Codex.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex",
)
DSH_PACKAGE = "worklog-dsh"
INTERVAL_SECONDS = 60
SCHEDULE_ERRORS = (OSError, ValueError, TypeError, KeyError, WorklogError, subprocess.SubprocessError)


def native_codex_installed(path):
    executable = shutil.which("codex") or next((item for item in CODEX_DESKTOP if os.access(item, os.X_OK)), None)
    if not executable or path.name != "config.toml":
        return None
    try:
        result = subprocess.run([executable, "plugin", "list", "--json"], capture_output=True, text=True,
                                cwd=path.parent, env={**os.environ, "CODEX_HOME": str(path.parent)}, timeout=5)
        if result.returncode:
            return None
        plugins = json.loads(result.stdout)["installed"]
        if not isinstance(plugins, list):
            return None
        return any(CODEX_PLUGIN.fullmatch(item["pluginId"]) for item in plugins)
    except (OSError, KeyError, ValueError, TypeError, subprocess.SubprocessError):
        return None


def codex_installed(text, path):
    try:
        import tomllib
    except ImportError:
        for line in text.splitlines():
            match = re.fullmatch(r'\s*\[\s*plugins\s*\.\s*["\']([^"\']+)["\']\s*\]\s*(?:#.*)?', line)
            if match and CODEX_PLUGIN.fullmatch(match[1]):
                return True
        if re.search(r'^\s*["\']worklog-codex@worklog-codex(?:-local)?["\']\s*=', text, re.MULTILINE):
            return True
        if all(not line.strip() or line.lstrip().startswith("#") for line in text.splitlines()):
            return False
        # Python 3.9 and 3.10 cannot validate TOML with their standard library.
        # Confirm disappearance with Codex rather than treating unreadable configuration as an uninstall.
        return native_codex_installed(path)
    plugins = tomllib.loads(text).get("plugins", {})
    if not isinstance(plugins, dict):
        raise ValueError("plugins")
    return any(CODEX_PLUGIN.fullmatch(name) for name in plugins)


def installed(client, path):
    try:
        if client == "opencode":
            return bool(opencode_registrations(path))
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return False
        if client == "codex":
            return codex_installed(text, path)
        data = json.loads(text)
        if not isinstance(data, dict):
            return None
        if client == "dsh":
            found = data.get("dependencies", {})
            return DSH_PACKAGE in found if isinstance(found, dict) else None
        return None
    except (OSError, UnicodeError, ValueError, TypeError, AttributeError):
        return None


@contextmanager
def schedule_lock(directory):
    import fcntl

    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    fd = os.open(directory / "schedule.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+b") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield


def job_label(home):
    import pwd

    account_home = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()
    if home.resolve() == account_home:
        return LABEL
    # An isolated Desktop test or explicitly separate user home must not replace the real job.
    suffix = sha256(os.fsencode(home.resolve())).hexdigest()[:16]
    return f"{LABEL}.isolated.{suffix}"


def paths(home):
    return home / ".local/share/worklog", home / "Library/LaunchAgents" / f"{job_label(home)}.plist"


def read_registration(path):
    state = read_json(path, {})
    if isinstance(state, dict):
        profiles = state.get("profiles", {})
        cache = state.get("opencodeCacheHome")
        if (isinstance(profiles, dict)
            and all(isinstance(items, list) and all(isinstance(item, str) for item in items)
                    for items in profiles.values())
            and (cache is None or isinstance(cache, str) and Path(cache).is_absolute())):
            return state
    raise ValueError("无法读取 workLog 后台任务的登记。请核对 schedule.json。")


def launchctl(*args):
    return subprocess.run(["/bin/launchctl", *args], capture_output=True, text=True, timeout=10)


def target():
    return f"gui/{os.getuid()}"


def runtime_payload(source=None):
    source = Path(__file__).resolve().parent if source is None else source
    files = {name: (source / name).read_bytes() for name in RUNTIME_FILES}
    digest = sha256(b''.join(sha256(files[name]).digest() for name in RUNTIME_FILES)).hexdigest()[:16]
    manifest = read_json(source / 'release-version.json', {})
    version = manifest.get('version', '')
    if not version and source.name == "runtime":
        manifest = read_json(source.parent / "release-version.json", {})
        version = manifest.get("bundled_cli_version", "")
    match = re.fullmatch(r'v?(\d+)\.(\d+)\.(\d+)', version) if isinstance(version, str) else None
    return digest, list(map(int, match.groups())) if match else [], files


def replace_runtime_file(path, payload):
    with NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temp = Path(file.name)
        try:
            file.write(payload)
            file.close()
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def copy_runtime(destination, files):
    destination.mkdir(parents=True, mode=0o700, exist_ok=True)
    for name, payload in files.items():
        replace_runtime_file(destination / name, payload)


def write_agent(plist, runtime, home):
    plist.parent.mkdir(parents=True, exist_ok=True)
    data = {"Label": job_label(home), "ProgramArguments": [
        sys.executable, "-B", str(runtime / "worklog_schedule.py"), "run", "--home", str(home),
    ], "RunAtLoad": True, "StartInterval": INTERVAL_SECONDS, "ProcessType": "Background"}
    with NamedTemporaryFile(dir=plist.parent, delete=False) as file:
        outstanding = Path(file.name)
        try:
            with file:
                plistlib.dump(data, file)
            os.replace(outstanding, plist)
        finally:
            outstanding.unlink(missing_ok=True)


def register_schedule(client, profile=None, *, home=None, preserve_unloaded=False):
    if client not in CLIENTS:
        raise ValueError("Unsupported workLog desktop client")
    if sys.platform != "darwin":
        return {"state": "unsupported", "message": "本系统尚未支持 workLog 周快照后台任务。"}
    current_home = Path.home()
    home = current_home if home is None else Path(home)
    environment = os.environ if home.resolve() == current_home.resolve() else {}
    directory, plist = paths(home)
    if blocked(directory):
        return {"state": "not_changed", "message": "正在核验 workLog 更新，暂不修改报表计划。"}
    candidates = config_paths(client, home, environ=environment) if profile is None else [Path(profile)]
    candidates = [path.resolve() for path in candidates]
    if not any(installed(client, path) is True for path in candidates):
        return {"state": "unregistered", "message": "尚未找到 workLog 的桌面插件安装登记。"}
    try:
        with business_write(home), schedule_lock(directory):
            state_path = directory / "schedule.json"
            state = read_registration(state_path)
            registered = launchctl("print", f"{target()}/{job_label(home)}").returncode == 0
            profiles = state.setdefault("profiles", {})
            profiles[client] = sorted(set(profiles.get(client, [])) | {str(path) for path in candidates})
            if client == "opencode":
                cache_home = environment.get("XDG_CACHE_HOME")
                if cache_home:
                    state["opencodeCacheHome"] = str(Path(cache_home).expanduser().resolve())
                elif profile is None and environment:
                    state.pop("opencodeCacheHome", None)
            if preserve_unloaded and not registered and (state_path.exists() or plist.exists()):
                save_json(state_path, state)
                return {"state": "not_loaded"}
            if "startsAfter" not in state:
                state.update(startsAfter=timestamp(datetime.now(timezone.utc)), wasEnabled=False)
                try:
                    config, zone = read_settings(directory)
                except WorklogError:
                    # A damaged weekly group does not stop registration for the other jobs.
                    pass
                else:
                    state.update(wasEnabled=config["enabled"], schedule=schedule_key(config, zone))
            if not (directory / "config.json").exists():
                initialize_daily_settings(directory)
            digest, version, files = runtime_payload()
            previous = state.get("runtime", {})
            if not isinstance(previous, dict):
                raise ValueError("无法读取 workLog 后台任务的运行版本。请核对 schedule.json。")
            prior_version = previous.get("version", [])
            # An earlier runtime without daily snapshots may have the same candidate version.
            replace = (not plist.exists() or version > prior_version
                       or (version == prior_version and not previous.get("dailySnapshots")))
            if replace:
                runtime = directory / "weekly-runtime" / digest
                copy_runtime(runtime, files)
                write_agent(plist, runtime, home)
            save_json(state_path, state)
            if registered and replace:
                outcome = launchctl("bootout", f"{target()}/{job_label(home)}")
                if outcome.returncode:
                    return {"state": "unavailable", "message": "无法重载周快照后台任务。"}
                registered = False
            if not registered:
                result = launchctl("bootstrap", target(), str(plist))
                if result.returncode:
                    return {"state": "unavailable", "message": "无法登记周快照的 macOS 后台任务。请重新打开 Dashboard 重试。"}
            if replace:
                state["runtime"] = {"version": version, "digest": digest,
                                    "updateCheck": True, "updateNotifications": True, "dailySnapshots": True}
                save_json(state_path, state)
        return {"state": "registered"}
    except SCHEDULE_ERRORS as error:
        return {"state": "unavailable", "message": str(error)}


def refresh_installed_schedule(home, skill, expected_files):
    """Refresh an already loaded LaunchAgent under the installer's business gate."""
    if sys.platform != "darwin":
        return {"state": "unsupported"}
    directory, plist = paths(home)
    reference = f"{target()}/{job_label(home)}"
    state_path = directory / "schedule.json"
    try:
        loaded = launchctl("print", reference)
        if loaded.returncode:
            if "Could not find service" in loaded.stderr:
                return {"state": "not_loaded"}
            raise ValueError("无法核对 workLog 后台任务是否已加载。")
        with schedule_lock(directory):
            if any(path.resolve() != path for path in (directory, plist, state_path)):
                raise ValueError("workLog 后台配置不可使用符号链接。")
            body = plistlib.loads(plist.read_bytes())
            args = body["ProgramArguments"]
            actual = re.search(r"(?ms)^[ \t]*arguments = \{\n(.*?)^[ \t]*\}$", loaded.stdout)
            if (body["Label"] != job_label(home) or not isinstance(args, list) or len(args) != 6 or args[1] != "-B"
                    or args[3:] != ["run", "--home", str(home)]
                    or actual is None or [line.strip() for line in actual[1].strip().splitlines()] != args):
                raise ValueError("已加载的 workLog 后台任务与磁盘登记不一致。")
            entry = Path(args[2])
            managed = directory / "weekly-runtime"
            if (entry.name != "worklog_schedule.py" or entry.parent.parent != managed or entry.resolve() != entry):
                raise ValueError("已加载的 workLog 后台任务使用无法核对的运行路径。")
            state = read_registration(state_path)
            if "startsAfter" not in state:
                raise ValueError("已加载的 workLog 后台任务缺少开始时间。")
            source = skill / "scripts"
            digest, version, files = runtime_payload(source)
            manifest = source / "release-version.json"
            for name, data in {**files, manifest.name: manifest.read_bytes()}.items():
                if (source / name).resolve() != source / name or sha256(data).hexdigest() != expected_files.get(f"scripts/{name}"):
                    raise ValueError(f"workLog 后台运行资源不符合交付摘要：{name}")
            if not version:
                raise ValueError("workLog 后台运行资源缺少有效版本。")
            runtime = managed / digest
            if runtime.resolve() != runtime:
                raise ValueError("workLog 后台运行目录不可使用符号链接。")
            copy_runtime(runtime, files)
            if any((runtime / name).read_bytes() != payload for name, payload in files.items()):
                raise ValueError("无法核对安装后的 workLog 后台运行文件。")
            if runtime != entry.parent:
                # The interval job starts a fresh Python process each time. Redirect
                # the loaded path atomically and keep its macOS registration intact.
                launcher = ("# Continue using the already loaded workLog LaunchAgent path.\n"
                            "import runpy\nimport sys\n"
                            f"sys.path.insert(0, {str(runtime)!r})\n"
                            f"runpy.run_path({str(runtime / entry.name)!r}, run_name='__main__')\n")
                replace_runtime_file(entry, launcher.encode("utf-8"))
            if launchctl("print", reference).returncode:
                raise ValueError("刷新后无法确认 workLog 后台任务仍已加载。")
            state["runtime"] = {"version": version, "digest": digest, "updateCheck": True,
                                "updateNotifications": True, "dailySnapshots": True}
            save_json(state_path, state)
        return {"state": "refreshed", "loaded": True, "nextRun": "scheduled",
                "entry": str(entry), "runtime": str(runtime), "digest": digest, "version": version}
    except SCHEDULE_ERRORS as error:
        return {"state": "unavailable", "message": str(error)}


def schedule_key(config, zone):
    return [config["weekday"], config["hour"], config["minute"], config["timezone"], zone.key]


def installed_states(home, state, environ):
    for client in CLIENTS:
        registered = (Path(path) for path in state.get("profiles", {}).get(client, []))
        for path in {*registered, *config_paths(client, home, environ=environ)}:
            yield installed(client, path)


def memory_schedule_registered(home, *, require_host=False):
    if sys.platform != "darwin":
        return False
    directory, plist = paths(home)
    if not plist.is_file():
        return False
    state = read_registration(directory / "schedule.json")
    return isinstance(state.get("startsAfter"), str) and (
        not require_host or any(value is True for value in installed_states(home, state, {}))
    )


def run_scheduled(*, home=None, now=None, on_registered=None):
    environ = os.environ if home is None else {}
    home = Path.home() if home is None else Path(home)
    now = datetime.now(timezone.utc) if now is None else now
    directory, plist = paths(home)
    with schedule_lock(directory), business_write(home):
        state_path = directory / "schedule.json"
        state = read_registration(state_path)
        if "startsAfter" not in state:
            if plist.exists():
                raise ValueError("已登记的 workLog 后台任务缺少 schedule.json 的开始时间。")
            if launchctl("print", f"{target()}/{job_label(home)}").returncode == 0:
                launchctl("bootout", f"{target()}/{job_label(home)}")
            return "unregistered"
        has_installation = False
        uncertain_installation = False
        for status in installed_states(home, state, environ):
            if status is True:
                has_installation = True
                break
            if status is None:
                uncertain_installation = True
        if not has_installation and not uncertain_installation:
            plist.unlink(missing_ok=True)
            state_path.unlink(missing_ok=True)
            launchctl("bootout", f"{target()}/{job_label(home)}")
            return "unregistered"
        if has_installation and isinstance(state["startsAfter"], str) and plist.is_file() and on_registered is not None:
            on_registered()
        if not isinstance(state["startsAfter"], str) or type(state.get("wasEnabled")) is not bool:
            raise ValueError("无法读取 workLog 周报调度状态。请核对 schedule.json。")
        config, zone = read_settings(directory)
        if not config["enabled"]:
            if state["wasEnabled"]:
                state["wasEnabled"] = False
                save_json(state_path, state)
            return "disabled"
        active_schedule = schedule_key(config, zone)
        previous_schedule = state.get("schedule")
        changed = previous_schedule != active_schedule
        system_zone_changed = (changed and config["timezone"] == "system"
                               and previous_schedule and previous_schedule[:-1] == active_schedule[:-1])
        if not state["wasEnabled"] or (changed and not system_zone_changed):
            state.update(wasEnabled=True, startsAfter=timestamp(now), schedule=active_schedule)
            save_json(state_path, state)
            return "waiting"
        end = last_cutoff(now, config, zone)
        if system_zone_changed:
            snapshots = load_snapshots(directory)
            # A timezone move can put the cutoff for an already saved local date after its old cutoff.
            if snapshots and datetime.fromisoformat(snapshots[-1]["end"]).date() >= end.date():
                state["startsAfter"] = timestamp(max(parse_time(state["startsAfter"]), end.astimezone(timezone.utc)))
            state["schedule"] = active_schedule
            save_json(state_path, state)
        if parse_time(state["startsAfter"]) >= end.astimezone(timezone.utc):
            return "waiting"
        return "saved" if make_snapshot(directory, end, zone, now) else "exists"


def run_daily_scheduled(*, home=None, now=None):
    home = Path.home() if home is None else Path(home)
    now = datetime.now(timezone.utc) if now is None else now
    directory, _ = paths(home)
    with schedule_lock(directory), business_write(home):
        state_path = directory / "schedule.json"
        state = read_registration(state_path)
        if "startsAfter" not in state:
            return {"state": "unregistered"}
        settings, zone = initialize_daily_settings(directory)
        backfill = not state.get("dailyBackfillCompleted")
        result, complete = update_snapshots(directory, now, settings, zone, backfill=backfill)
        if backfill and complete:
            state["dailyBackfillCompleted"] = timestamp(now)
            save_json(state_path, state)
        return result


def run_background(*, home=None, now=None, include_memory_status=False):
    selected_home = Path.home() if home is None else Path(home)
    directory, _ = paths(selected_home)
    if blocked(directory):
        return {"state": "not_changed"}
    memory = None

    def start_memory():
        nonlocal memory
        try:
            from worklog_memory_runtime import dispatch_scheduled_memory

            memory = dispatch_scheduled_memory(home=selected_home, now=now)
        except (*SCHEDULE_ERRORS, ImportError):
            memory = {"status": "unavailable", "reason": "无法启动记忆调度，请核对安装和设置。"}
    try:
        weekly = {"state": run_scheduled(home=home, now=now, on_registered=start_memory)}
    except SCHEDULE_ERRORS as error:
        weekly = {"state": "unavailable", "message": str(error)}

    daily = {"state": "unregistered"}
    updates = {"state": "unregistered"}
    if weekly["state"] != "unregistered":
        try:
            daily = run_daily_scheduled(home=home, now=now)
        except SCHEDULE_ERRORS as error:
            daily = {"state": "unavailable", "message": str(error)}
        try:
            from worklog_update import check

            updates = check("auto", home=home, clock=None if now is None else lambda: now)
        except (*SCHEDULE_ERRORS, ImportError) as error:
            updates = {"state": "unavailable", "message": str(error)}
    result = {**weekly, "daily": daily, "updates": updates}
    if include_memory_status and memory is not None and weekly["state"] != "unregistered":
        result["memory"] = memory
    if updates["state"] in {"checked", "waiting", "reused"}:
        try:
            from worklog_update_native import notify

            result["update_notification"] = notify(updates, home=home)
        except (*SCHEDULE_ERRORS, ImportError) as error:
            result["update_notification"] = {"state": "unavailable", "message": str(error)}
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="command", required=True)
    run = modes.add_parser("run")
    run.add_argument("--home", type=Path)
    memory = modes.add_parser("memory-run")
    memory.add_argument("--home", required=True, type=Path)
    register = modes.add_parser("register")
    register.add_argument("--client", choices=CLIENTS, required=True)
    register.add_argument("--profile", type=Path)
    args = parser.parse_args(argv)
    if args.command == "memory-run":
        try:
            from worklog_memory_runtime import run_memory_check

            result = (run_memory_check(home=args.home, scheduled=True)
                      if memory_schedule_registered(args.home, require_host=True)
                      else {"status": "unregistered", "launches": 0})
        except (*SCHEDULE_ERRORS, ImportError):
            result = {"status": "failed", "reason": "无法执行已登记的记忆检查，请核对安装和设置。"}
        print(json.dumps(result, ensure_ascii=False))
        return int(result["status"] in {"failed", "partial"})
    try:
        result = (register_schedule(args.client, args.profile) if args.command == "register"
                  else run_background(home=args.home, include_memory_status=True))
    except SCHEDULE_ERRORS as error:
        result = {"state": "unavailable", "message": str(error)}
    print(json.dumps(result, ensure_ascii=False))
    return int(result["state"] == "unavailable" or result.get("daily", {}).get("state") == "unavailable")


if __name__ == "__main__":
    sys.exit(main())
