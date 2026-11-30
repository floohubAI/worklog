#!/usr/bin/env python3
"""Detect desktop hosts and install one shared workLog Skill and supported plugins."""

import argparse
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
from time import sleep
from tempfile import TemporaryDirectory, mkdtemp
from urllib.parse import urlsplit, unquote

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "gui/shared"), str(ROOT / "gui/codex")]

from install import InstallError, activate_skill, exists, extract_skill, locked, recover_skill, validate_skill
from scripts.package_skill import build_package
from panel_assets import SharedResourceError, load_panel_assets
from worklog_release import parse_version, read_release_version
from worklog_schedule import config_paths, installed, opencode_selector, opencode_worklog, register_schedule, JSON_COMMENTS, JSON_TRAILING_COMMA

HOSTS = {
    "codex": ("com.openai.codex", ("ChatGPT.app", "Codex.app"),
              ("Contents/Resources/codex-cli/bin/codex",), "26.1120.50957", "codex"),
    "dsh": ("com.deepseek.dsh", ("DeepSeek Harness.app",),
            ("Contents/Resources/runtime/cli/bin/dsh",), "0.2.2-rc.5", "dsh"),
    "opencode": ("ai.opencode.desktop", ("OpenCode.app",),
                 ("Contents/Resources/opencode-cli",), "2.4.2", "opencode"),
}
DEFAULT_OPENCODE = "github:floohubAI/worklog#main::path:gui/opencode"
DEFAULT_CODEX_REF = "codex-marketplace"


def command(args, *, timeout=150):
    result = subprocess.run([str(part) for part in args], input="", capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise InstallError((result.stderr.strip() or result.stdout.strip() or "宿主命令执行失败。")[-1200:])
    return result.stdout.strip()


def app_candidates(apps, bundle_id, names):
    for location in apps:
        yield from (location / name for name in names)
    mdfind = Path("/usr/bin/mdfind")
    if mdfind.is_file():
        try:
            results = command([mdfind, f"kMDItemCFBundleIdentifier == '{bundle_id}'"], timeout=8)
            yield from (Path(path) for path in results.splitlines())
        except (InstallError, OSError, subprocess.SubprocessError):
            pass


def version_tuple(version):
    match = re.match(r"\d+(?:\.\d+)*", version)
    return tuple(map(int, match[0].split("."))) if match else ()


def compatible(client, version, minimum):
    if client == "dsh":
        return version == minimum
    return version_tuple(version) >= version_tuple(minimum)


def scan(home, *, apps=None, platform=None):
    platform = sys.platform if platform is None else platform
    roots = [Path("/Applications"), home / "Applications"] if apps is None else apps
    result = {}
    for client, (bundle_id, names, tools, minimum, cli) in HOSTS.items():
        path_cli = shutil.which(cli)
        detected = {"detected": "cli_only" if path_cli else "missing", "cli": path_cli}
        if platform == "darwin":
            for app in app_candidates(roots, bundle_id, names):
                try:
                    with (app / "Contents/Info.plist").open("rb") as file:
                        manifest = plistlib.load(file)
                except (OSError, ValueError, plistlib.InvalidFileException):
                    continue
                if manifest.get("CFBundleIdentifier") != bundle_id:
                    continue
                version = str(manifest.get("CFBundleShortVersionString", ""))
                embedded_cli = next((app / name for name in tools if os.access(app / name, os.X_OK)), None)
                supported = embedded_cli is not None and compatible(client, version, minimum)
                candidate = {"detected": "desktop" if supported else "incompatible",
                             "app": str(app), "hostVersion": version, "cli": str(embedded_cli) if embedded_cli else None}
                if supported or "app" not in detected:
                    detected = candidate
                if supported:
                    break
        result[client] = detected
    return result


def ensure_skill(home, supplied_zip, allow_migration):
    folder = home / ".agents/skills"
    skill = folder / "worklog"
    previous = folder / ".worklog-install-previous"
    with locked(folder, ".worklog-install.lock"):
        with TemporaryDirectory(prefix=".worklog-install-", dir=folder) as storage:
            staging = Path(storage)
            recover_skill(skill, previous, staging / "interrupted")
            archive = supplied_zip or build_package(staging)
            candidate = staging / "candidate"
            extract_skill(archive, candidate)
            version = read_release_version(candidate / "scripts/release-version.json")
            if parse_version(version) is None:
                raise InstallError("公共 CLI／Skill 安装包缺少可识别的版本。")
            validate_skill(candidate, version)
            load_panel_assets(candidate, "project")
            installed_version = read_release_version(skill / "scripts/release-version.json")
            if exists(skill):
                try:
                    load_panel_assets(skill, "project")
                    if parse_version(installed_version) is not None and parse_version(installed_version) >= parse_version(version):
                        return {"state": "reused", "version": installed_version, "path": str(skill)}
                except SharedResourceError:
                    pass
                if not allow_migration:
                    raise InstallError("已有公共 CLI／Skill 需要升级。请核对路径后使用 --migrate 备份并替换。")
            with activate_skill(skill, candidate, previous, staging, version, None, load_panel_assets):
                backup = None
                if previous.exists():
                    backup_root = folder / "worklog-backups"
                    backup_root.mkdir(exist_ok=True)
                    backup = Path(mkdtemp(prefix="previous-", dir=backup_root)) / "worklog"
                    previous.rename(backup)
            return {"state": "installed", "version": version, "path": str(skill),
                    **({"backup": str(backup)} if backup else {})}


def codex_install(executable, options):
    args = [sys.executable, "-B", ROOT / "gui/codex/marketplace.py", "install", "--codex", executable,
            "--source", options.codex_source, "--ref", options.codex_ref]
    if options.migrate:
        args.append("--migrate")
    result = json.loads(command(args))
    if result.get("ok") is False or result.get("state") == "failed":
        raise InstallError(result.get("message", "Codex Marketplace 安装失败。"))
    profile = Path(result["profile"])
    if profile.suffix != ".toml":
        profile /= "config.toml"
    return {**result, "profile": profile, "source": options.codex_source}


def dsh_desktop_running(profile_home):
    bundle_id = json.dumps(HOSTS["dsh"][0])
    check = f'''ObjC.import("AppKit");
const apps = $.NSRunningApplication.runningApplicationsWithBundleIdentifier({bundle_id});
const pids = [];
for (let i = 0; i < apps.count; i++) pids.push(apps.objectAtIndex(i).processIdentifier);
pids.join("\\n");'''
    pids = command(["/usr/bin/osascript", "-l", "JavaScript", "-e", check], timeout=5).splitlines()
    for pid in pids:
        try:
            process = command(["/bin/ps", "eww", "-p", str(int(pid)), "-o", "command="], timeout=5)
        except InstallError:
            # The app may have closed between enumerating it and reading its profile.
            try:
                os.kill(int(pid), 0)
            except ProcessLookupError:
                continue
            raise
        settings = dict(re.findall(r"(?:^|\s)(DSH_HOME|HOME)=(.*?)(?=\s[A-Za-z_][A-Za-z_0-9]*=|$)", process))
        if "DSH_HOME" in settings:
            active_home = Path(settings["DSH_HOME"])
        elif "HOME" in settings:
            active_home = Path(settings["HOME"]) / ".dsh"
        else:
            raise InstallError("无法确认正在运行的 DSH Desktop 使用的配置。请完全退出后重试安装。")
        if active_home.resolve() == profile_home.resolve():
            return True
    return False


def dsh_install(executable, options, home):
    profile = config_paths("dsh", home)[0]
    try:
        metadata = json.loads(profile.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"state": "waiting", "message": "请先启动一次 DSH Desktop 完成初始化，然后退出再重试。"}
    dependency = metadata.get("dependencies", {}).get("worklog-dsh")
    package = profile.parent / "node_modules/worklog-dsh"
    spec_path = urlsplit(options.dsh_spec).path if "://" in options.dsh_spec else options.dsh_spec
    tarball = spec_path.endswith(".tgz")
    if tarball:
        filename = Path(unquote(spec_path)).name
        match = re.fullmatch(r"worklog-dsh-(.+)\.tgz", filename)
        desired_version = match[1] if match else ""
    else:
        desired_version = options.dsh_spec.partition("@")[2]
    try:
        current = json.loads((package / "package.json").read_text(encoding="utf-8"))
        current_version = current.get("version")
        load_panel_assets(package / "skills/worklog", "dashboard")
        if desired_version:
            matches = current_version == desired_version
        else:
            matches = not tarball or dependency == options.dsh_spec
        if current_version and dependency and matches:
            return {"state": "reused", "version": current_version, "profile": profile, "source": dependency}
    except (OSError, ValueError, SharedResourceError):
        pass
    if dependency and not options.migrate:
        return {"state": "waiting", "message": "已安装旧版 DSH 插件。请使用 --migrate 迁移。"}
    if dsh_desktop_running(profile.parents[2]):
        return {"state": "waiting", "message": "DSH Desktop 正在运行。请完全退出后重试安装。"}
    try:
        action = "update" if dependency and not tarball else "add"
        args = [executable, "plugin", "--profile", "desktop", action, options.dsh_spec, "--ignore-scripts"]
        if options.dsh_registry:
            args.extend(["--registry", options.dsh_registry])
        command(args)
    except InstallError as error:
        return {"state": "failed", "message": f"请确认 DSH Desktop 已退出并重试。{error}"}
    if not installed("dsh", profile):
        raise InstallError("DSH 未留下 workLog 安装登记。")
    data = json.loads((package / "package.json").read_text(encoding="utf-8"))
    if tarball and desired_version and data.get("version") != desired_version:
        raise InstallError(f"DSH 安装登记仍未更新为 {desired_version}。")
    load_panel_assets(package / "skills/worklog", "dashboard")
    return {"state": "installed", "version": data["version"], "profile": profile, "source": options.dsh_spec,
            "next": "请重新打开 DSH Desktop。"}


def opencode_specs(profile):
    try:
        document = profile.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    clean = JSON_COMMENTS.sub(lambda match: match[1] or "", document)
    clean = JSON_TRAILING_COMMA.sub(lambda match: match[1] or "", clean)
    data = json.loads(clean)
    return [opencode_selector(setting) for setting in data.get("plugins", data.get("plugin", []))
            if opencode_worklog(setting, profile)]


def opencode_cache(home):
    cache = Path(os.getenv("XDG_CACHE_HOME", home / ".cache")) / "opencode/npm"
    return set(cache.glob("git-*/*/package-lock.json"))


def opencode_version(executable, home, selector, before=None):
    candidates = {}
    for path in opencode_cache(home):
        try:
            packages = json.loads(path.read_text(encoding="utf-8"))["packages"]
            if packages[""]["dependencies"]["worklog-opencode-gui"] != selector:
                continue
            package = packages["node_modules/worklog-opencode-gui"]
            commit = str(package.get("resolved", "")).partition("#")[2].split("::", 1)[0]
            version = package["version"]
            if re.fullmatch(r"[a-f0-9]{40}", commit) and isinstance(version, str) and version:
                candidates[path] = (commit, version)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    recent = {data for path, data in candidates.items() if before is not None and path not in before}
    results = recent or set(candidates.values())
    # A cache entry for the registered selector suffices when it identifies one build.
    # Ask the native inventory to disambiguate multiple builds of the same branch.
    revision = None
    if len(results) > 1:
        try:
            listing = command([executable, "plugin", "list"], timeout=25)
        except (InstallError, OSError, subprocess.SubprocessError):
            listing = ""
        parsed = re.search(r"(?m)^\s*worklog-opencode-gui\s+([a-f0-9]{7,40})\b", listing)
        revision = parsed[1] if parsed else None
        results = {(commit, version) for commit, version in results if revision and commit.startswith(revision)}
    if len(results) == 1:
        commit, version = results.pop()
        return {"version": version, "revision": commit}
    return {"version": None, "revision": revision, "versionMessage": "无法确认当前 OpenCode 插件版本。请在宿主中核对。"}


def opencode_install(executable, options, home):
    paths = list(dict.fromkeys(config_paths("opencode", home)))
    previous = [(profile, spec) for profile in paths for spec in opencode_specs(profile)]
    for profile, spec in previous:
        if spec == options.opencode_spec:
            return {"state": "reused", "profile": profile, "source": spec, **opencode_version(executable, home, spec)}
    if previous and not options.migrate:
        return {"state": "waiting", "message": "已安装旧路径的 OpenCode 插件。请使用 --migrate 迁移。"}
    before = opencode_cache(home)
    command([executable, "plugin", "add", options.opencode_spec])
    if not any(options.opencode_spec in opencode_specs(profile) for profile in paths):
        raise InstallError("OpenCode 未留下 workLog 安装登记。")
    for _, spec in previous:
        try:
            command([executable, "plugin", "remove", spec])
        except InstallError:
            command([executable, "plugin", "remove", options.opencode_spec])
            raise
    profile = next(profile for profile in paths if options.opencode_spec in opencode_specs(profile))
    return {"state": "installed", "profile": profile, "source": options.opencode_spec,
            "next": "请重新打开 OpenCode Desktop。", **opencode_version(executable, home, options.opencode_spec, before)}


def execute(options, home):
    hosts = scan(home)
    output = {"hosts": hosts}
    if options.scan:
        return output
    try:
        output["skill"] = ensure_skill(home, options.skill_zip, options.migrate)
    except (InstallError, OSError, ValueError, SharedResourceError) as error:
        output["skill"] = {"state": "failed", "message": str(error)}
        for data in hosts.values():
            data["state"] = "skipped"
        return output
    for client, data in hosts.items():
        if data["detected"] != "desktop":
            data["state"] = "skipped"
            continue
        try:
            if client == "codex":
                result = codex_install(data["cli"], options)
            elif client == "dsh":
                result = dsh_install(data["cli"], options, home)
            else:
                result = opencode_install(data["cli"], options, home)
        except (InstallError, OSError, ValueError, KeyError, subprocess.SubprocessError, SharedResourceError) as error:
            result = {"state": "failed", "message": str(error)}
        data.update(result)
    reports = []
    for client, data in hosts.items():
        profile = data.get("profile")
        if data.get("state") in {"installed", "reused"} and profile:
            reports.append(register_schedule(client, Path(profile), home=home))
    if reports:
        output["schedule"] = next((item for item in reports if item["state"] == "registered"), reports[0])
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scan", action="store_true", help="仅扫描已有宿主。")
    parser.add_argument("--migrate", action="store_true", help="备份旧 Skill 并迁移已有插件入口。")
    parser.add_argument("--skill-zip", type=Path, help="使用指定的候选 Skill ZIP。")
    parser.add_argument("--codex-source", default="https://github.com/floohubAI/worklog.git")
    parser.add_argument("--codex-ref", default=DEFAULT_CODEX_REF)
    parser.add_argument("--dsh-spec", default="worklog-dsh")
    parser.add_argument("--dsh-registry", help="指定部署或验收使用的 npm registry。")
    parser.add_argument("--opencode-spec", default=DEFAULT_OPENCODE)
    output = execute(parser.parse_args(), Path.home())
    print(json.dumps(output, ensure_ascii=False, indent=2, default=str))
    failed = any(data.get("state") in {"failed", "unavailable", "waiting"} for data in
                 [*output["hosts"].values(), output.get("schedule", {}), output.get("skill", {})])
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
