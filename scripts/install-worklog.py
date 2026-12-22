#!/usr/bin/env python3
"""Install, upgrade or reinstall workLog from a fixed delivery manifest."""

import argparse
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import stat
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory
from tarfile import TarError
from time import monotonic
from zipfile import BadZipFile
from urllib.parse import unquote, urlsplit
from urllib.request import urlopen

if Path(__file__).is_file():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gui.agy import install as agy_install
from gui.codex.install import InstallError, exchange_paths, write_codex_config
from gui.codex.marketplace_launcher import installed_plugin_root
from worklog_host_config import OPENCODE_PACKAGE, config_paths, opencode_registrations, opencode_worklog
from worklog_install_manifest import (
    COMMIT, DIGEST, VERSION, archive_files, check_files, digest, digests, dsh_compatibility, json_bytes,
    read_manifest, resolve_local, tree_files,
)
from worklog_update_guard import change_gate, directory, installation

HOSTS = {
    "codex": ("com.openai.codex", ("ChatGPT.app", "Codex.app"), (
        "Contents/Resources/codex-cli/bin/codex",
        "Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex",
    )),
    "dsh": ("com.deepseek.dsh", ("DeepSeek Harness.app",), ("Contents/Resources/runtime/cli/bin/dsh",)),
    "opencode": ("ai.opencode.desktop", ("OpenCode.app",), ("Contents/Resources/opencode-cli",)),
    "agy": ("com.google.antigravity", ("Antigravity.app",), ("Contents/MacOS/Antigravity",)),
}
CODEX_MARKET = "worklog-codex"
CODEX_PLUGIN = f"worklog-codex@{CODEX_MARKET}"
CODEX_LEGACY = "worklog-codex@worklog-codex-local"
OPENCODE_SUBDIR = "gui/opencode"
DSH_PACKAGE = "worklog-dsh"
REPOSITORY = "https://github.com/floohubAI/worklog"


def read_json(path):
    data = json.loads(path.read_bytes())
    if not isinstance(data, dict):
        raise InstallError(f"登记文件不是 JSON 对象 {path}。")
    return data


def safe_path(path):
    if path.resolve() != path:
        raise InstallError(f"安装路径不可使用符号链接 {path}。")
    return path


def command(args, *, cwd, env, lock_fds=(), timeout=120):
    result = subprocess.run(
        [os.fspath(arg) for arg in args], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
        capture_output=True, text=True, timeout=timeout, pass_fds=lock_fds,
    )
    if result.returncode:
        detail = result.stderr.strip() or result.stdout.strip() or f"退出码 {result.returncode}"
        raise InstallError(detail[-1200:])
    return result.stdout.strip()


def version_tuple(version):
    if not re.fullmatch(r"\d+(?:\.\d+)+", version):
        return ()
    return tuple(map(int, version.split(".")))


def scan(home, components, *, app_roots=None, agy_cli=None):
    app_roots = app_roots or (Path("/Applications"), home / "Applications")
    detected = {}
    for host, (bundle_id, names, executable_names) in HOSTS.items():
        if host not in components:
            continue
        result = {"detected": "missing"}
        compatibility = components[host]["compatibility"]
        for root in app_roots:
            for name in names:
                app = root / name
                metadata = app / "Contents/Info.plist"
                if not metadata.is_file():
                    continue
                with metadata.open("rb") as stream:
                    info = plistlib.load(stream)
                if info.get("CFBundleIdentifier") != bundle_id:
                    continue
                version = str(info.get("CFBundleShortVersionString", ""))
                executable = next((app / item for item in executable_names if os.access(app / item, os.X_OK)), None)
                if host == "dsh":
                    supported = "versions" not in compatibility or version in compatibility["versions"]
                elif host == "agy":
                    supported = bool(version_tuple(version))
                else:
                    minimum = compatibility.get("minimum", compatibility.get("minimumVersion"))
                    supported = bool(minimum and version_tuple(version) >= version_tuple(minimum))
                result = {"detected": "desktop" if executable and supported else "incompatible",
                          "hostVersion": version, "app": str(app),
                          "cli": str(executable) if executable and host != "agy" else None}
                if result["detected"] == "desktop":
                    break
            if result["detected"] == "desktop":
                break
        if not result.get("cli"):
            executable = str(agy_cli) if host == "agy" and agy_cli else shutil.which(host)
            if executable:
                result["cli"] = executable
                if result["detected"] == "missing":
                    result["detected"] = "cli_only"
        detected[host] = result
    return detected


def matches(root, files):
    try:
        check_files(tree_files(root), files, str(root))
    except (OSError, ValueError):
        return False
    return True


def materialize(files, destination):
    for name, body in files.items():
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)


def replace_tree(files, destination, verify=None):
    safe_path(destination).parent.mkdir(parents=True, exist_ok=True)
    if destination.is_dir():
        for parent, directories, names in os.walk(destination):
            if ".worklog" in directories or "worklog.sqlite3" in names:
                raise InstallError(f"发现项目数据位于软件目录 {parent}。请先将项目迁出该目录。")
    with TemporaryDirectory(prefix=".worklog-install-", dir=destination.parent) as scratch:
        candidate = Path(scratch) / "candidate"
        candidate.mkdir()
        materialize(files, candidate)
        if verify is not None:
            verify(candidate)
        if destination.exists():
            exchange_paths(destination, candidate)
        else:
            candidate.rename(destination)


def replace_text(path, before, after):
    if safe_path(path).read_bytes() != before:
        raise InstallError(f"安装期间配置发生变化 {path}，请重新核对后重装。")
    with NamedTemporaryFile(dir=path.parent, prefix=".worklog-", delete=False) as stream:
        staged = Path(stream.name)
        try:
            stream.write(after)
            stream.flush()
            os.fchmod(stream.fileno(), path.stat().st_mode & 0o777)
            os.fsync(stream.fileno())
            staged.replace(path)
        finally:
            staged.unlink(missing_ok=True)


def archive_source(root, entry, scratch, env, lock_fds):
    source = entry["source"]
    if entry["channel"] == "npm":
        if source != f"{DSH_PACKAGE}@{entry['version']}":
            raise InstallError("DSH npm 来源必须固定包名与准确版本。")
        registry = entry["registry"]
        if not valid_https(registry):
            raise InstallError("DSH npm Registry 必须为 HTTPS 地址。")
        output = command(
            ["npm", "pack", source, "--registry", registry, "--ignore-scripts", "--json",
             "--cache", scratch / "npm-cache", "--pack-destination", scratch],
            cwd=scratch, env=env, lock_fds=lock_fds,
        )
        path = resolve_local(scratch, json.loads(output)[0]["filename"])
    elif valid_https(source):
        path = scratch / "asset"
        with urlopen(source, timeout=30) as response, path.open("wb") as stream:
            if not valid_https(response.geturl()):
                raise InstallError("下载地址重定向到了无效来源。")
            shutil.copyfileobj(response, stream)
    else:
        path = resolve_local(root, source)
    body = path.read_bytes()
    if not DIGEST.fullmatch(entry["sha256"]) or digest(body) != entry["sha256"]:
        raise InstallError("下载或随包资源的 SHA-256 与清单不符。")
    return path, body


def valid_https(source):
    url = urlsplit(source)
    return bool(url.scheme == "https" and url.hostname and not (url.username or url.password or url.fragment))


def git_selector(selector):
    repo, sep, revision = selector.partition("#")
    revision, subdir, name = revision.partition("::path:")
    if not sep or not subdir or not revision or name != OPENCODE_SUBDIR:
        raise InstallError(f"无法核对 OpenCode Git 选择器 {selector}。")
    if repo.lower().removesuffix(".git").removeprefix("git+") in {
        "github:floohubai/worklog", REPOSITORY.lower(), "floohubai/worklog",
    }:
        repo = REPOSITORY
    elif repo.startswith("git+file://"):
        url = urlsplit(repo[4:])
        if url.netloc or url.query:
            raise InstallError(f"OpenCode 文件来源无效 {repo}。")
        repo = str(Path(unquote(url.path)).resolve())
    elif repo.startswith("git+") and valid_https(repo[4:]):
        repo = repo[4:]
    else:
        raise InstallError(f"无法核对 OpenCode 安装来源 {repo}。")
    return repo, revision


def opencode_cache_selector(selector):
    if not isinstance(selector, str):
        raise InstallError("OpenCode 缓存缺少 Git 选择器。")
    repo, separator, reference = selector.partition("#")
    # npm can record the official GitHub source using its SSH spelling.
    if repo.lower().removesuffix(".git") == "git+ssh://git@github.com/floohubai/worklog":
        selector = f"git+{REPOSITORY}{separator}{reference}"
    return git_selector(selector)


def git_payload(root, entry, scratch, env, lock_fds):
    if entry["channel"] == "local-git":
        origin = str(resolve_local(root, entry["source"]))
        selector = None
    else:
        selector = entry["source"]
        origin, revision = git_selector(selector)
        if revision != entry["revision"] or not valid_https(origin):
            raise InstallError("OpenCode 远程来源必须固定到清单指定的 Git 提交。")
    git_env = {**env, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
    repository = scratch / "source.git"
    checkout = scratch / "checkout"
    checkout.mkdir()
    command(["git", "init", "--bare", "--template=", repository], cwd=scratch, env=git_env, lock_fds=lock_fds)
    git = ["git", "-c", "core.hooksPath=" + os.devnull, "--git-dir", repository]
    command([*git, "fetch", "--no-tags", "--depth=1", origin, entry["revision"]],
            cwd=scratch, env=git_env, lock_fds=lock_fds)
    actual = command([*git, "rev-parse", "FETCH_HEAD^{commit}"], cwd=scratch, env=git_env)
    if actual != entry["revision"]:
        raise InstallError("OpenCode 的实际 Git 提交与清单不符。")
    command([*git, "update-ref", "refs/heads/delivery", actual], cwd=scratch, env=git_env)
    command([*git, "symbolic-ref", "HEAD", "refs/heads/delivery"], cwd=scratch, env=git_env)
    command([*git, "--work-tree", checkout, "checkout", "-f", actual, "--", OPENCODE_SUBDIR],
            cwd=scratch, env=git_env, lock_fds=lock_fds)
    files = tree_files(checkout / OPENCODE_SUBDIR)
    check_files(files, entry["files"], OPENCODE_PACKAGE)
    metadata = json.loads(files["package.json"])
    if metadata["name"] != OPENCODE_PACKAGE or metadata["version"] != entry["version"]:
        raise InstallError("OpenCode Git 包的名称或版本与清单不符。")
    return repository, files, selector


def archive_root(entry):
    filename = Path(entry["path"]).name
    if not filename.endswith("-full.zip"):
        raise InstallError("Codex 完整包的档案名无效。")
    return filename.removesuffix("-full.zip") + "/"

def codex_market(files):
    name = ".agents/plugins/marketplace.json"
    metadata = json.loads(files[name])
    plugins = metadata["plugins"]
    if (metadata["name"] not in {CODEX_MARKET, "worklog-codex-local"} or len(plugins) != 1
            or plugins[0]["name"] != "worklog-codex" or plugins[0]["source"]["path"] != "./worklog-panel"):
        raise InstallError("Codex Marketplace 清单未指向随包的 workLog 插件。")
    if metadata["name"] != CODEX_MARKET:
        metadata["name"] = CODEX_MARKET
        files[name] = (json.dumps(metadata, ensure_ascii=False, indent=2) + "\n").encode()
    return files


def stage_payload(name, root, entry, manifest, scratch, env, lock_fds):
    scratch.mkdir()
    channel = entry["channel"]
    if name == "opencode":
        return git_payload(root, entry, scratch, env, lock_fds)
    if name == "codex" and channel == "local-marketplace":
        files = tree_files(resolve_local(root, entry["source"]))
    elif name == "codex" and channel == "marketplace":
        origin = entry["source"].removeprefix("git+").split("#", 1)[0]
        if not valid_https(origin) or not COMMIT.fullmatch(entry["revision"]):
            raise InstallError("远程 Codex Marketplace 必须固定到 HTTPS 仓库的完整提交。")
        checkout = scratch / "market"
        command(["git", "init", "--template=", checkout], cwd=scratch, env=env, lock_fds=lock_fds)
        git = ["git", "-c", "core.hooksPath=" + os.devnull, "-C", checkout]
        command([*git, "fetch", "--depth=1", "--no-tags", origin, entry["revision"]],
                cwd=scratch, env=env, lock_fds=lock_fds)
        command([*git, "checkout", "--detach", entry["revision"]], cwd=scratch, env=env, lock_fds=lock_fds)
        shutil.rmtree(checkout / ".git")
        files = tree_files(checkout)
    else:
        archive, body = archive_source(root, entry, scratch, env, lock_fds)
        if name == "skill":
            files = archive_files(archive, prefix="worklog/")
            check_files(files, entry["files"], "公共 CLI／Skill")
            metadata = json.loads(files["scripts/release-version.json"])
            expected = {"version": entry["version"], "sourceCommit": entry["sourceCommit"],
                        "runtimeBatch": manifest["runtimeBatch"], "deliveryBatch": manifest["deliveryBatch"],
                        "productVersion": manifest["productVersion"], "deliveryProfile": manifest["profile"]}
            if any(metadata.get(key) != value for key, value in expected.items()):
                raise InstallError("公共 Skill 的版本、源码提交、批次或运行兼容标识与清单不符。")
            return files
        if name == "agy":
            bundle = archive_files(archive)
            files = {key.removeprefix("plugin/"): value for key, value in bundle.items() if key.startswith("plugin/")}
            check_files(files, entry["files"], "Agy 插件")
            metadata = json.loads(files["release-version.json"])
            expected = {"plugin": "worklog", "version": entry["version"], "sourceCommit": entry["sourceCommit"],
                        "runtimeBatch": manifest["runtimeBatch"], "deliveryBatch": manifest["deliveryBatch"],
                        "productVersion": manifest["productVersion"], "deliveryProfile": manifest["profile"],
                        "skillVersion": manifest["components"]["skill"]["version"],
                        "skillSha256": manifest["components"]["skill"]["sha256"],
                        "skillFiles": manifest["components"]["skill"]["files"]}
            plugin = json.loads(files["plugin.json"])
            bundle_metadata = json.loads(bundle["bundle.json"])
            args = json.loads(files["mcp_config.json"])["mcpServers"]["worklog"]["args"]
            if (any(metadata.get(key) != value or bundle_metadata.get(key) != value for key, value in expected.items())
                    or bundle_metadata.get("pluginFiles") != entry["files"]
                    or digest(bundle["skill.zip"]) != expected["skillSha256"] or plugin.get("name") != "worklog"
                    or plugin.get("version") != entry["version"] or "${PLUGIN_ROOT}/server.py" not in args):
                raise InstallError("Agy 插件的版本、源码、批次、公共 Skill 或 MCP 入口不符。")
            target = scratch / "worklog"
            materialize(files, target)
            return target
        if name == "dsh":
            files = archive_files(archive, prefix="package/", tar=True)
            check_files(files, entry["files"], DSH_PACKAGE)
            prefix = "skills/worklog/"
            check_files({name.removeprefix(prefix): body for name, body in files.items() if name.startswith(prefix)},
                        manifest["components"]["skill"]["files"], "DSH 随包公共 Skill")
            package = json.loads(files["package.json"])
            if (package["name"] != DSH_PACKAGE or package["version"] != entry["version"]
                    or dsh_compatibility(package) != entry["compatibility"]):
                raise InstallError("DSH 档案的包名、版本或兼容声明与清单不符。")
            return body, files
        files = archive_files(archive, prefix=archive_root(entry))
        files = {name: files[name] for name in entry["marketplaceFiles"]}
    if channel in {"local-marketplace", "marketplace"} and digest(json_bytes(digests(files))) != entry["treeSha256"]:
        raise InstallError("Codex Marketplace 的资源摘要与清单不符。")
    check_files(files, entry["marketplaceFiles"], "Codex Marketplace")
    plugin = {name.removeprefix("worklog-panel/"): body for name, body in files.items()
              if name.startswith("worklog-panel/")}
    check_files(plugin, entry["files"], "Codex 插件")
    if "worklog-skill.zip" in plugin:
        raise InstallError("Codex 统一安装包不得携带公共 Skill 副本。")
    return codex_market(files)


def known_codex_source(source, codex_home):
    if not isinstance(source, str) or not source:
        return False
    if source.lower().removesuffix(".git") == REPOSITORY.lower():
        return True
    path = Path(source)
    if not path.is_absolute():
        return False
    if path == codex_home / "worklog/codex":
        return True
    try:
        metadata = read_json(path / ".agents/plugins/marketplace.json")
        return metadata["name"] == CODEX_MARKET and [row["name"] for row in metadata["plugins"]] == ["worklog-codex"]
    except (OSError, ValueError, TypeError, KeyError):
        return False


def desktop_busy(host, home, env, scratch):
    if sys.platform != "darwin":
        return False
    script = (
        'ObjC.import("AppKit"); const apps = $.NSRunningApplication.'
        f'runningApplicationsWithBundleIdentifier({json.dumps(HOSTS[host][0])});'
        'const pids = []; for (let i=0; i<apps.count; i++) pids.push(apps.objectAtIndex(i).processIdentifier);'
        'pids.join("\\n");'
    )
    pids = command(["/usr/bin/osascript", "-l", "JavaScript", "-e", script], cwd=scratch, env=env, timeout=10)
    matching = {
        "codex": ("CODEX_HOME", home / ".codex"),
        "dsh": ("DSH_HOME", home / ".dsh"),
        "opencode": ("XDG_CONFIG_HOME", home / ".config"),
        "agy": ("ANTIGRAVITY_CLI_HOME", home / ".gemini"),
    }
    key, default = matching[host]
    for pid in pids.splitlines():
        try:
            process = command(["/bin/ps", "eww", "-p", str(int(pid)), "-o", "command="],
                              cwd=scratch, env=env, timeout=5)
        except InstallError:
            try:
                os.kill(int(pid), 0)
            except ProcessLookupError:
                continue
            raise
        values = dict(re.findall(r"(?:^|\s)([A-Z_]+)=(.*?)(?=\s[A-Za-z_][A-Za-z_0-9]*=|$)", process))
        if key in values:
            if Path(values[key]).resolve() == Path(env.get(key, default)).resolve():
                return True
        else:
            process_home = values.get("CFFIXED_USER_HOME") or values.get("HOME")
            if process_home is None or Path(process_home).resolve() == home:
                return True
    return False


def require_closed(hosts, home, env, scratch):
    for host in sorted(hosts):
        if desktop_busy(host, home, env, scratch):
            raise InstallError(f"请先完全退出接入当前配置的 {host}，随后重新运行安装指令。")


def asset_path(home, name, entry):
    identity = digest(json.dumps(entry, sort_keys=True).encode())
    return safe_path(directory(home) / "install-sources" / name / identity)


def codex_identity(entry):
    return {"source": entry["source"], "channel": entry["channel"], "sourceCommit": entry["sourceCommit"],
            "files": entry["marketplaceFiles"]}


def dsh_source(home, entry):
    return asset_path(home, "dsh", entry) / f"worklog-dsh-{entry['version']}.tgz"


def opencode_source(home, entry):
    return asset_path(home, "opencode", entry) / "source"


def dsh_package_root(profile):
    modules = safe_path(profile.parent / "node_modules")
    registration = modules / DSH_PACKAGE
    if not registration.is_symlink():
        return registration
    # pnpm registers a file package with a relative link to this profile's virtual store.
    # Verify the link is for workLog in that store before reading or replacing its files.
    root = registration.resolve()
    if (root.name != DSH_PACKAGE or root.parent.name != "node_modules"
            or not root.parent.parent.name.startswith(f"{DSH_PACKAGE}@")
            or root.parent.parent.parent != modules / ".pnpm"):
        raise InstallError(f"DSH 原生插件链接指向其受管目录之外 {registration}。")
    return root


def dsh_inventory(profile, home):
    path = dsh_package_root(profile)
    if not profile.exists():
        if path.exists():
            raise InstallError("DSH 的实际 workLog 文件仍在，但原生 profile 已丢失。请先核对原有接入范围。")
        return None, path
    selector = read_json(profile).get("dependencies", {}).get(DSH_PACKAGE)
    if selector is not None:
        if not isinstance(selector, str) or not selector:
            raise InstallError("DSH 的 workLog 安装来源缺失。")
        if selector.startswith("file:"):
            reference = Path(unquote(selector[5:]))
            if not reference.is_absolute():
                reference = profile.parent / reference
            known = re.fullmatch(r"worklog-dsh-.+\.tgz", reference.name)
            if not known or (not reference.is_file()
                             and not reference.resolve().is_relative_to(directory(home) / "install-sources/dsh")):
                raise InstallError(f"DSH 的已登记本地来源无法核对 {reference}。")
        elif not (re.fullmatch(r"(?:npm:worklog-dsh@)?[~^]?\d+(?:\.\d+){2}", selector)
                  or valid_https(selector) and selector.lower().startswith(REPOSITORY.lower() + "/releases/")):
            raise InstallError("DSH 已登记的 workLog 来源无法核对。")
    elif path.exists():
        raise InstallError("DSH 磁盘存在 workLog 软件，原生 profile 缺少登记。请核对后重装。")
    return selector, path


def opencode_inventory(home, env, *, target_source=None):
    profiles = list(dict.fromkeys(config_paths("opencode", home, environ=env)))
    schedule = directory(home) / "schedule.json"
    if schedule.is_file():
        recorded = read_json(safe_path(schedule)).get("profiles", {}).get("opencode", [])
        if not isinstance(recorded, list):
            raise InstallError("无法核对 OpenCode 已登记的配置位置。")
        profiles.extend(Path(path) for path in recorded)
    override = env.get("OPENCODE_CONFIG_DIR")
    if override:
        profiles.extend(Path(override).expanduser() / name for name in ("opencode.json", "opencode.jsonc"))
    # The installer can infer project locations from its launch directory, HOME and
    # explicitly registered profiles. Machine-managed registrations are inspection-only.
    system_root = Path("/Library/Application Support/opencode" if sys.platform == "darwin" else "/etc/opencode")
    system_profiles = {system_root.resolve() / name for name in ("opencode.json", "opencode.jsonc")}
    profiles.extend(sorted(system_profiles))
    if sys.platform == "darwin":
        prefs = Path("/Library/Managed Preferences")
        for path in (prefs / "ai.opencode.managed.plist", prefs / home.name / "ai.opencode.managed.plist"):
            if path.is_file():
                with path.open("rb") as file:
                    settings = plistlib.load(file)
                if any(opencode_worklog(spec, path) for key in ("plugin", "plugins")
                       for spec in settings.get(key, []) if isinstance(settings.get(key), list)):
                    raise InstallError("OpenCode 的 workLog 插件由系统策略登记，请联系该配置的维护者。")
    for project in dict.fromkeys((home, *home.parents, Path.cwd(), *Path.cwd().parents)):
        for location in (project, project / ".opencode"):
            profiles.extend(location / name for name in ("opencode.json", "opencode.jsonc"))
    if env.get("OPENCODE_CONFIG_CONTENT"):
        raise InstallError("OpenCode 使用临时内嵌配置，请取消 OPENCODE_CONFIG_CONTENT 后再核对安装范围。")
    registrations = [(path, key, raw, selector)
                     for path in dict.fromkeys(path.expanduser().absolute() for path in profiles)
                     for key, raw, selector in opencode_registrations(
                         safe_path(path), include=lambda selector: selector.endswith("::path:gui/opencode"),
                     )]
    if len(registrations) > 1:
        raise InstallError("OpenCode 在不同位置或 plugin/plugins 键中存在多个 workLog 登记。")
    if not registrations:
        return None
    registration = registrations[0]
    profile, _, raw, selector = registration
    if profile in system_profiles:
        raise InstallError(f"OpenCode 的 workLog 插件由系统配置登记，请联系该配置的维护者。{profile}")
    package, _, version = selector.partition("@")
    if package == OPENCODE_PACKAGE and VERSION.fullmatch(version):
        return registration
    origin, _ = git_selector(selector)
    if origin != REPOSITORY and selector != target_source:
        managed = directory(home) / "install-sources/opencode"
        local = Path(origin)
        if (not local.is_absolute() or not local.is_relative_to(managed)) and not (
                local.is_absolute() and opencode_worklog(raw, profile)):
            raise InstallError("OpenCode 已登记的 workLog 来源无法核对，请先核对配置和原安装来源。")
    return registration


def opencode_package(home, env, selector, entry):
    cache = safe_path(Path(env.get("XDG_CACHE_HOME", home / ".cache")) / "opencode/npm")
    desired = git_selector(selector)
    if desired[1] != entry["revision"] or not COMMIT.fullmatch(desired[1]):
        raise InstallError("OpenCode 缓存查询必须使用交付清单指定的固定提交。")
    packages = []
    for lock in cache.glob("git-*/*/package-lock.json"):
        root = lock.parent / "node_modules" / OPENCODE_PACKAGE
        try:
            rows = read_json(safe_path(lock))["packages"]
            if opencode_cache_selector(rows[""]["dependencies"][OPENCODE_PACKAGE]) != desired:
                continue
            package = rows[f"node_modules/{OPENCODE_PACKAGE}"]
            if opencode_cache_selector(package["resolved"]) == desired and package["version"] == entry["version"]:
                packages.append(safe_path(root))
        except (ValueError, OSError, KeyError, TypeError, InstallError):
            continue
    if len(packages) > 1:
        raise InstallError("无法唯一核对 OpenCode 实际安装的来源、Git 提交和版本。")
    return packages[0] if packages else None


def replace_opencode_selector(profile, old, new):
    from worklog_host_config import JSON_COMMENTS

    before = profile.read_bytes()
    text = before.decode()
    matches = [token for token in JSON_COMMENTS.finditer(text) if token[1] and json.loads(token[1]) == old]
    if len(matches) != 1:
        raise InstallError(f"无法安全定位 OpenCode 配置中的旧选择器 {profile}。")
    token, = matches
    after = text[:token.start()] + json.dumps(new, ensure_ascii=False) + text[token.end():]
    replace_text(profile, before, after.encode())


def check_legacy_compatibility(home, env, manifest):
    # Second-generation manifests leave Agy to the standalone installer.
    if (home / ".local/share/worklog-agy-candidate/unified-pending.json").exists():
        raise InstallError("Agy 有待接续的统一安装，请使用记录的交付批次重装。")
    agy_home = Path(env.get("ANTIGRAVITY_CLI_HOME", home / ".gemini"))
    agy = safe_path(agy_home / "config/plugins/worklog")
    if agy.exists():
        metadata = read_json(agy / "release-version.json")
        skill = manifest["components"]["skill"]
        if (metadata.get("skillVersion") != skill["version"]
                or metadata.get("runtimeBatch") != manifest["runtimeBatch"]
                or metadata.get("skillFiles") != skill["files"]):
            raise InstallError("现有 Agy 插件要求不同的公共 Skill。请先处理对应的 Agy 独立 ZIP，详见 UPGRADE.md。")


def installer_environment(home, isolated):
    env = dict(os.environ)
    if not isolated:
        return env
    import pwd

    if home == Path(pwd.getpwuid(os.getuid()).pw_dir).resolve() or Path.home().resolve() != home:
        raise InstallError("本地候选的 HOME 必须为当前进程明确指定的隔离目录。")
    paths = {"CODEX_HOME": ".codex", "DSH_HOME": ".dsh", "XDG_CONFIG_HOME": ".config",
             "XDG_CACHE_HOME": ".cache", "XDG_DATA_HOME": ".local/share", "XDG_STATE_HOME": ".local/state",
             "TMPDIR": ".tmp", "CFFIXED_USER_HOME": ".", "ANTIGRAVITY_CLI_HOME": ".gemini"}
    env = {name: os.environ[name] for name in ("PATH", "LANG", "LC_ALL") if name in os.environ}
    env.update({key: str(safe_path(home / relative)) for key, relative in paths.items()})
    env.update({"HOME": str(home), "OPENCODE_DISABLE_AUTOUPDATE": "true",
                "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull})
    # Native commands must never reach live profile data through an isolated profile link.
    for path in (home / ".agents", home / ".codex", home / ".dsh", home / ".config", home / ".cache",
                 home / ".local", home / ".gemini"):
        for parent, dirs, files in os.walk(path, followlinks=False):
            for name in (*dirs, *files):
                child = Path(parent) / name
                if child.is_symlink() and not child.resolve().is_relative_to(home):
                    raise InstallError(f"测试配置内的链接指向隔离 HOME 之外 {child}。")
    return env


class Installer:
    def __init__(self, home, manifest_path, manifest, env, *, agy_cli=None):
        self.home = home
        self.env = env
        self.root = manifest_path.parent
        self.manifest = manifest
        self.components = self.manifest["components"]
        self.skill = safe_path(home / ".agents/skills/worklog")
        self.codex_config, = config_paths("codex", home, environ=env)
        self.dsh_profile, = config_paths("dsh", home, environ=env)
        if agy_cli is not None and (not agy_cli.is_absolute() or not agy_cli.is_file()
                                        or not os.access(agy_cli, os.X_OK)):
            raise InstallError("请用 --agy 指定官方 Agy CLI 的可执行绝对路径。")
        if agy_cli is not None and "agy" not in self.components:
            raise InstallError("当前交付清单未包含 Agy 统一组件。")
        self.hosts = scan(home, self.components, agy_cli=agy_cli)
        if "agy" in self.hosts:
            _, self.agy_plugin, self.agy_state = agy_install.paths_for(home)
            self.agy_receipt = safe_path(self.agy_state / "receipt.json")
            self.agy_pending = safe_path(self.agy_state / "unified-pending.json")
            self.agy_identity = {"profile": str(self.agy_plugin.parents[2]),
                                 "batch": manifest["deliveryBatch"], "source": self.components["agy"]["source"],
                                 "manifestSha256": digest(json_bytes(manifest))}
        self.stage = "核对现有安装"
        self.stage_started = monotonic()
        self.completed_stages = []
        self.skill_result = None
        self.lock_fds = ()

    def mark_stage(self, phase):
        now = monotonic()
        self.completed_stages.append({"phase": self.stage, "elapsedSeconds": round(now - self.stage_started, 3)})
        self.stage = phase
        self.stage_started = now

    def stage_timings(self):
        return [*self.completed_stages,
                {"phase": self.stage, "elapsedSeconds": round(monotonic() - self.stage_started, 3)}]

    def native(self, host, *args, env=None, cwd=None):
        executable = self.hosts[host].get("cli")
        if not executable:
            raise InstallError(f"未找到可以核对 {host} 安装登记的命令。")
        return command([executable, *args], cwd=cwd or self.home, env=env or self.env, lock_fds=self.lock_fds)

    def codex_inventory(self):
        config = safe_path(self.codex_config)
        if not config.exists():
            if (config.parent / "plugins/cache/worklog-codex/worklog-codex").exists():
                raise InstallError("Codex 的实际 workLog 文件仍在，但原配置已丢失。请先核对原有接入范围。")
            return None, None, None
        try:
            listing = self.native("codex", "plugin", "list", "--json", "--disable", "remote_plugin")
        except InstallError as error:
            if not re.search(
                    r"(?:unexpected|unknown|unrecognized) (?:argument|option) ['\"]?--disable\b"
                    r"|(?:unknown|unrecognized|unsupported) feature(?: flag)?[: ]+['\"]?remote_plugin\b",
                    str(error), re.IGNORECASE):
                raise
            # Older supported CLIs may not have the process-local catalogue flag.
            listing = self.native("codex", "plugin", "list", "--json")
        plugins = json.loads(listing)["installed"]
        selected = [item for item in plugins if item["pluginId"] in {CODEX_PLUGIN, CODEX_LEGACY}]
        markets = json.loads(self.native("codex", "plugin", "marketplace", "list", "--json"))["marketplaces"]
        selected_markets = [item for item in markets if item["name"] == CODEX_MARKET]
        if len(selected_markets) > 1:
            raise InstallError("Codex 存在多个同名 workLog Marketplace。")
        market = selected_markets[0] if selected_markets else None
        source = market.get("marketplaceSource", {}).get("source") if market else None
        managed = directory(self.home) / "install-sources/codex/marketplace"
        if market and source != str(managed) and not known_codex_source(source, config.parent):
            raise InstallError("Codex 的 workLog Marketplace 来源无法核对。")
        current = next((item for item in selected if item["pluginId"] == CODEX_PLUGIN), None)
        legacy = next((item for item in selected if item["pluginId"] == CODEX_LEGACY), None)
        if len(selected) != int(current is not None) + int(legacy is not None) or current is not None and market is None:
            raise InstallError("Codex 插件登记重复或缺少对应的 Marketplace。")
        if legacy:
            legacy_market = [item for item in markets if item["name"] == "worklog-codex-local"]
            if len(legacy_market) != 1 or not known_codex_source(str(legacy_market[0].get("root", "")), config.parent):
                raise InstallError("Codex 的旧版 ZIP 安装来源无法核对。")
        return current, legacy, source

    def agy_inventory(self):
        if (self.agy_state / "pending").exists():
            raise InstallError("Agy 独立 ZIP 安装尚未完成，请使用原独立安装包恢复后再继续。")
        journal = read_json(self.agy_pending) if self.agy_pending.exists() else None
        receipt = read_json(self.agy_receipt) if self.agy_receipt.exists() else None
        profile = Path(self.agy_identity["profile"])
        configured = Path(self.env.get("ANTIGRAVITY_CLI_HOME", profile))
        binary = self.hosts["agy"].get("cli")
        if configured != profile:
            raise InstallError("Agy CLI 配置与当前 Antigravity Desktop 的目标配置不一致。")
        if not binary and (self.agy_plugin.exists() or journal):
            raise InstallError("请通过 --agy 指定官方 CLI，核对已有 Agy 插件或待恢复登记。")
        files = agy_install.installed_tree(self.agy_plugin)
        entry = self.components["agy"]
        same_release_repair = (receipt is not None and files is not None
                               and receipt.get("version") == entry["version"]
                               and receipt.get("unifiedIdentity") == self.agy_identity
                               and receipt.get("pluginFiles") == entry["files"]
                               and files.keys() <= entry["files"].keys())
        # Agy may omit the registered version when only plugin.json is unreadable.
        allow_damaged_manifest = same_release_repair and all(
            files.get(name) == expected for name, expected in entry["files"].items() if name != "plugin.json"
        )
        active = (agy_install.inventory(binary, self.home, self.agy_plugin, lock_fds=self.lock_fds,
                                        allow_damaged_manifest=allow_damaged_manifest)
                  if binary and ((profile / "config").is_dir() or journal) else None)
        if journal:
            if (journal.get("identity") != self.agy_identity or type(journal.get("enabled")) is not bool
                    or not isinstance(journal.get("scope"), list) or "agy" not in journal["scope"]
                    or len(journal["scope"]) != len(set(journal["scope"]))
                    or set(journal["scope"]) - self.hosts.keys()
                    or active and files != entry["files"] and
                        (active != journal.get("registration") or files != journal.get("files"))):
                raise InstallError("Agy 中断记录的批次、来源、目标配置或原登记不符，请核对原安装清单。")
        elif active:
            managed = receipt and receipt.get("version") == active.get("version")
            damaged = allow_damaged_manifest and "version" not in active
            if not ((managed or damaged) and (receipt.get("pluginFiles") == files or same_release_repair)):
                raise InstallError("Agy 同名插件的来源或安装文件与 workLog 安装记录不符。")
        return active, files, journal

    def record_agy_scope(self, current, targets):
        active, files, journal = current
        if journal:
            if set(journal["scope"]) != targets:
                raise InstallError("原确认的 Agy 安装范围与本次范围不一致，请核对中断记录。")
            return
        self.agy_state.mkdir(parents=True, exist_ok=True)
        agy_install.atomic_json(self.agy_pending, {
            "identity": self.agy_identity, "scope": sorted(targets),
            "enabled": active["enabled"] if active else True, "registration": active, "files": files,
        })

    def install_agy(self, payload, current):
        active, files, _ = current
        journal = read_json(self.agy_pending)
        entry = self.components["agy"]
        binary = self.hosts["agy"]["cli"]
        reused = bool(active and files == entry["files"] and active["enabled"] == journal["enabled"])
        damaged_registration = active if active is not None and "version" not in active else None
        agy_install.ensure_plugin(binary, self.home, self.agy_plugin, payload, lock_fds=self.lock_fds,
                                  damaged_registration=damaged_registration)
        registered = agy_install.inventory(binary, self.home, self.agy_plugin, lock_fds=self.lock_fds)
        if registered is None or registered["version"] != entry["version"]:
            raise InstallError("官方 Agy CLI 未回读到清单指定版本的插件。")
        if registered["enabled"] != journal["enabled"]:
            action = "enable" if journal["enabled"] else "disable"
            agy_install.run_agy(binary, [action, "worklog"], self.home, lock_fds=self.lock_fds)
            registered = agy_install.inventory(binary, self.home, self.agy_plugin, lock_fds=self.lock_fds)
        if registered is None or registered["version"] != entry["version"] or registered["enabled"] != journal["enabled"]:
            raise InstallError("官方 Agy CLI 未能确认插件的版本与原启用状态。")
        check_files(tree_files(self.agy_plugin), entry["files"], "实际登记的 Agy 插件")
        skill = self.components["skill"]
        agy_install.atomic_json(self.agy_receipt, {
            "version": entry["version"], "pluginFiles": entry["files"], "ownsSkill": False,
            "skillVersion": skill["version"], "skillFiles": skill["files"], "unifiedIdentity": self.agy_identity,
        })
        self.agy_pending.unlink()
        return {"state": "reused" if reused else "installed", "enabled": registered["enabled"],
                "path": registered["path"], "profile": self.agy_identity["profile"]}

    def inventory(self):
        inventory = {"codex": self.codex_inventory(), "dsh": dsh_inventory(safe_path(self.dsh_profile), self.home),
                     "opencode": opencode_inventory(self.home, self.env, target_source=self.components["opencode"]["source"])}
        self.hosts["codex"]["installed"] = any(item is not None for item in inventory["codex"][:2])
        self.hosts["dsh"]["installed"] = inventory["dsh"][0] is not None
        self.hosts["opencode"]["installed"] = inventory["opencode"] is not None
        if "agy" in self.hosts:
            inventory["agy"] = self.agy_inventory()
            active, _, pending = inventory["agy"]
            self.hosts["agy"].update(installed=active is not None or pending is not None,
                                     registered=active is not None, pendingRecovery=pending is not None)
            if active:
                self.hosts["agy"].update(version=active.get("version"), enabled=active["enabled"])
        return inventory

    def upgrade_scope(self, inventory):
        profiles = {"codex": self.codex_config, "dsh": self.dsh_profile}
        if inventory["opencode"] is not None:
            profiles["opencode"] = inventory["opencode"][0]
        if "agy" in self.hosts:
            profiles["agy"] = self.agy_identity["profile"]
        return {
            "manifestSha256": digest(json_bytes(self.manifest)),
            "home": str(self.home),
            "skill": str(self.skill),
            "hosts": {host: {"profile": str(profiles[host]), "app": row.get("app"), "cli": row.get("cli")}
                      for host, row in self.hosts.items() if row["installed"]},
        }

    def install_skill(self, files):
        entry = self.components["skill"]
        version = entry["version"]
        if matches(self.skill, entry["files"]):
            return {"state": "reused", "version": version, "path": str(self.skill)}
        def verify(candidate):
            output = command([sys.executable, "-B", candidate / "scripts/worklog.py", "release-version"],
                             cwd=candidate, env=self.env, lock_fds=self.lock_fds)
            if json.loads(output)["result"]["release_version"] != version:
                raise InstallError("候选公共 CLI 未返回清单指定的版本。")
        replace_tree(files, self.skill, verify)
        check_files(tree_files(self.skill), entry["files"], "已安装公共 CLI／Skill")
        return {"state": "installed", "version": version, "path": str(self.skill)}

    def install_codex(self, files, previous, scratch):
        current, legacy, source = previous
        entry = self.components["codex"]
        managed = safe_path(directory(self.home) / "install-sources/codex")
        destination = managed / "marketplace"
        profile = self.codex_config.parent
        enabled = (legacy or current or {}).get("enabled", True)
        root = installed_plugin_root(profile, entry["version"]) if current else None
        manifest_path = managed / "identity.json"
        identity = codex_identity(entry)
        original_identity = read_json(safe_path(manifest_path)) if manifest_path.is_file() else None
        if (source == str(destination) and current and not legacy and current["version"] == entry["version"]
                and original_identity == identity and root is not None and matches(root, entry["files"])):
            return {"state": "reused", "enabled": enabled, "path": str(root), "profile": str(self.codex_config)}
        replace_tree(files, destination)
        profile.mkdir(parents=True, exist_ok=True)
        if current or not enabled:
            # Validate the candidate through Codex without toggling an existing disabled plugin.
            staged_profile = scratch / "codex-profile"
            staged_profile.mkdir()
            env = {**self.env, "CODEX_HOME": str(staged_profile)}
            self.native("codex", "plugin", "marketplace", "add", destination, env=env)
            self.native("codex", "plugin", "add", CODEX_PLUGIN, "--json", env=env)
            staged = installed_plugin_root(staged_profile, entry["version"])
            if staged is None:
                raise InstallError("Codex 没有生成目标版本的原生缓存。")
            plugin_files = tree_files(staged)
            check_files(plugin_files, entry["files"], "Codex 原生缓存")
            replace_tree(plugin_files, profile / staged.relative_to(staged_profile))
        if source is None:
            self.native("codex", "plugin", "marketplace", "add", destination)
        elif source != str(destination):
            # Marketplace removal also unregisters plugins. Change only its source value.
            write_codex_config(self.hosts["codex"]["cli"], profile, self.env, f"marketplaces.{CODEX_MARKET}",
                               {"source_type": "local", "source": str(destination)}, pass_fds=self.lock_fds)
        if not current:
            if enabled:
                self.native("codex", "plugin", "add", CODEX_PLUGIN, "--json")
            else:
                write_codex_config(self.hosts["codex"]["cli"], profile, self.env, f"plugins.{CODEX_PLUGIN}.enabled",
                                   False, pass_fds=self.lock_fds)
        installed, _, registered_source = self.codex_inventory()
        if (installed is None or registered_source != str(destination) or installed["version"] != entry["version"]
                or installed["enabled"] is not enabled):
            raise InstallError("Codex 实际安装的版本、启用状态或原生登记与清单不符。")
        root = installed_plugin_root(profile, entry["version"])
        if root is None or not matches(root, entry["files"]):
            raise InstallError("Codex 实际缓存与交付文件不符。")
        if legacy:
            self.native("codex", "plugin", "remove", CODEX_LEGACY)
        # The native registration points to a stable path. Record which sealed source it contains.
        identity_body = (json.dumps(identity, sort_keys=True, ensure_ascii=False) + "\n").encode()
        with NamedTemporaryFile(dir=managed, delete=False) as stream:
            temporary = Path(stream.name)
            try:
                stream.write(identity_body)
                stream.flush()
                temporary.replace(manifest_path)
            finally:
                temporary.unlink(missing_ok=True)
        return {"state": "installed", "enabled": enabled, "path": str(root), "profile": str(self.codex_config)}

    def install_dsh(self, payload, previous):
        archive, files = payload
        prior_selector, destination = previous
        entry = self.components["dsh"]
        path = dsh_source(self.home, entry)
        selector = "file:" + str(path)
        if (prior_selector == selector and path.is_file() and digest(path.read_bytes()) == entry["sha256"]
                and matches(destination, entry["files"])):
            return {"state": "reused", "path": str(destination), "profile": str(self.dsh_profile)}
        replace_tree({path.name: archive}, path.parent)
        if prior_selector == selector:
            replace_tree(files, destination)
        else:
            self.native("dsh", "plugin", "--profile", "desktop", "add", path, "--offline", "--ignore-scripts")
        registered, destination = dsh_inventory(self.dsh_profile, self.home)
        if registered != selector or not matches(destination, entry["files"]):
            raise InstallError("DSH 实际安装来源或文件摘要与清单不符。")
        return {"state": "installed", "path": str(destination), "profile": str(self.dsh_profile)}

    def install_opencode(self, payload, previous, scratch):
        repository, files, selector = payload
        entry = self.components["opencode"]
        if selector is None:
            target = opencode_source(self.home, entry)
            if not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                with TemporaryDirectory(prefix=".worklog-git-", dir=target.parent) as storage:
                    staged = Path(storage) / "source"
                    staged.mkdir()
                    materialize({f"{OPENCODE_SUBDIR}/{name}": body for name, body in files.items()}, staged)
                    shutil.copytree(repository, staged / ".git")
                    staged.rename(target)
            check_files(tree_files(target / OPENCODE_SUBDIR), entry["files"], "OpenCode 本地安装来源")
            actual = command(["git", "--git-dir", target / ".git", "rev-parse", "HEAD"],
                             cwd=scratch, env=self.env, lock_fds=self.lock_fds)
            if actual != entry["revision"]:
                raise InstallError("已保存的 OpenCode 软件来源与清单指定提交不符。")
            selector = f"git+{target.as_uri()}#{actual}::path:{OPENCODE_SUBDIR}"
        same_selector = previous and previous[3] == selector
        package = opencode_package(self.home, self.env, selector, entry) if same_selector else None
        if package is not None:
            if matches(package, entry["files"]):
                return {"state": "reused", "path": str(package), "profile": str(previous[0])}
            replace_tree(files, package)
        else:
            if previous:
                # Stage the target in the real native cache, while the native tool writes its registration
                # to a temporary config. Replace the existing selector only after the cache is verified.
                temporary_config = scratch / "opencode-config"
                temporary_config.mkdir()
                env = {key: value for key, value in self.env.items()
                       if key not in {"OPENCODE_CONFIG", "OPENCODE_CONFIG_DIR"}}
                env.update({"XDG_CONFIG_HOME": str(temporary_config), "OPENCODE_CONFIG_DIR": str(temporary_config)})
                self.native("opencode", "plugin", "add", selector, env=env, cwd=temporary_config)
            else:
                self.native("opencode", "plugin", "add", selector)
            package = opencode_package(self.home, self.env, selector, entry)
            if package is None:
                raise InstallError("OpenCode 未生成能核对来源、提交和版本的原生缓存。")
            check_files(tree_files(package), entry["files"], OPENCODE_PACKAGE)
            if previous and not same_selector:
                replace_opencode_selector(previous[0], previous[3], selector)
        registered = opencode_inventory(self.home, self.env, target_source=selector)
        if registered is None or registered[3] != selector:
            raise InstallError("OpenCode 未留下与目标来源相符的唯一登记。")
        return {"state": "installed", "path": str(package), "profile": str(registered[0]),
                "revision": entry["revision"]}

    def schedule(self, mode, results):
        source = self.skill / "scripts"
        if mode == "install":
            results = {host: item for host, item in results.items() if host != "agy"}
            if not results:
                return {"state": "unregistered"}
            registered = []
            for host, item in results.items():
                # Native first-time registration uses the normal shared business lock.
                code = (
                    "import json, sys; from pathlib import Path; from worklog_schedule import register_schedule; "
                    "print(json.dumps(register_schedule(sys.argv[1], Path(sys.argv[2]), preserve_unloaded=True)))"
                )
                report = command([sys.executable, "-B", "-c", code, host, item["profile"]],
                                 cwd=source, env=self.env, lock_fds=self.lock_fds)
                registered.append(json.loads(report))
            failed = [report for report in registered if report["state"] in {"unavailable", "unregistered"}]
            if failed:
                raise InstallError(failed[0].get("message", "无法核对后台登记。"))
            return {"state": registered[-1]["state"], "hosts": registered}
        code = (
            "import json,sys; from pathlib import Path; from worklog_schedule import refresh_installed_schedule; "
            "print(json.dumps(refresh_installed_schedule(Path.home(), Path(sys.argv[1]), json.loads(sys.argv[2]))))"
        )
        report = command([sys.executable, "-B", "-c", code, self.skill, json.dumps(self.components["skill"]["files"])],
                         cwd=source, env=self.env, lock_fds=self.lock_fds)
        result = json.loads(report)
        if result.get("state") in {"failed", "unavailable"}:
            raise InstallError(result.get("message", "无法核对后台运行文件。"))
        return result

    def matches_current(self, host, installation_record):
        entry = self.components[host]
        if host == "codex":
            current, legacy, source = installation_record
            managed = directory(self.home) / "install-sources/codex"
            identity = managed / "identity.json"
            if (not current or legacy or source != str(managed / "marketplace")
                    or current["version"] != entry["version"] or not identity.is_file()
                    or read_json(safe_path(identity)) != codex_identity(entry)):
                return False
            root = installed_plugin_root(self.codex_config.parent, entry["version"])
            return root is not None and matches(root, entry["files"])
        if host == "dsh":
            selector, package = installation_record
            path = dsh_source(self.home, entry)
            return (selector == "file:" + str(path) and path.is_file() and
                    digest(path.read_bytes()) == entry["sha256"] and matches(package, entry["files"]))
        if host == "agy":
            active, files, journal = installation_record
            return journal is not None or active and files == entry["files"]
        selector = entry["source"]
        if entry["channel"] == "local-git":
            source = opencode_source(self.home, entry)
            selector = f"git+{source.as_uri()}#{entry['revision']}::path:{OPENCODE_SUBDIR}"
        if installation_record[3] != selector:
            return False
        package = opencode_package(self.home, self.env, selector, entry)
        return package is not None and matches(package, entry["files"])

    def execute(self, mode, requested, confirm, scratch, *, confirmed_scope=None):
        if mode != "install" and (requested or not confirm):
            raise InstallError("请确认升级或重装全部已安装组件。部分授权时不会执行。")
        self.mark_stage("核对已安装组件")
        current = self.inventory()
        if confirmed_scope is not None and self.upgrade_scope(current) != confirmed_scope:
            raise InstallError("目标交付、当前用户配置或已安装范围与已确认的扫描结果不一致。请重新扫描并确认。")
        existing = {host for host, result in self.hosts.items() if result["installed"]}
        targets = set(requested) if mode == "install" else existing
        if targets - self.hosts.keys():
            raise InstallError("选择的宿主未包含在当前交付清单中。")
        agy_pending = "agy" in current and current["agy"][2] is not None
        if agy_pending and set(current["agy"][2]["scope"]) != targets:
            raise InstallError("请用原确认的完整范围重试 Agy 安装。")
        if mode == "install":
            if ((self.skill.exists() or (existing - {"agy"} if agy_pending else existing))
                    and not matches(self.skill, self.components["skill"]["files"])):
                raise InstallError("当前公共 Skill 与目标不符。请先确认全量升级或重装，再安装新增宿主。")
            for host in sorted(existing & targets):
                if not self.matches_current(host, current[host]):
                    raise InstallError(f"已安装的 {host} 与目标不符，请先确认全量升级或重装。")
        for host in targets:
            if self.hosts[host]["detected"] != "desktop":
                raise InstallError(f"{host} 宿主缺失或版本不兼容，请核对宿主及安装清单。")
        if "dsh" in targets and not self.dsh_profile.is_file():
            raise InstallError("请先打开一次 DSH Desktop 初始化目标 profile，再退出后重试。")
        if "agy" in targets:
            binary = self.hosts["agy"].get("cli")
            if not binary:
                raise InstallError("请安装官方 Agy CLI，或用 --agy 指定可执行文件。")
            agy_install.run_agy(binary, ["--help"], self.home, lock_fds=self.lock_fds)
        if "agy" not in current:
            check_legacy_compatibility(self.home, self.env, self.manifest)
        require_closed(existing | targets, self.home, self.env, scratch)

        payload = {}
        for name in ("skill", *[host for host in HOSTS if host in targets]):
            self.mark_stage("校验 " + name + " 交付资源")
            payload[name] = stage_payload(name, self.root, self.components[name], self.manifest, scratch / name,
                                          self.env, self.lock_fds)
        self.mark_stage("复核安装范围和宿主退出")
        if self.inventory() != current:
            raise InstallError("交付校验期间宿主登记发生变化，请重新核对安装范围。")
        require_closed(existing | targets, self.home, self.env, scratch)
        if "agy" in targets:
            self.mark_stage("记录 Agy 安装范围")
            self.record_agy_scope(current["agy"], targets)
        self.mark_stage("切换公共 CLI／Skill")
        self.skill_result = self.install_skill(payload["skill"])
        results = {}
        for host, action in (("codex", self.install_codex), ("dsh", self.install_dsh),
                             ("opencode", self.install_opencode), ("agy", self.install_agy)):
            if host not in self.hosts:
                continue
            if host not in targets:
                self.hosts[host]["state"] = "skipped"
                continue
            self.mark_stage("安装并核验 " + host)
            require_closed({host}, self.home, self.env, scratch)
            args = (scratch,) if host in {"codex", "opencode"} else ()
            try:
                result = action(payload[host], current[host], *args)
            except (Exception, KeyboardInterrupt):
                self.hosts[host]["state"] = "failed"
                raise
            result.update({"version": self.components[host]["version"],
                           "loading": "disabled" if result.get("enabled") is False else "waiting_for_restart"})
            self.hosts[host].update(result, installed=True)
            if host == "agy":
                self.hosts[host].update(registered=True, pendingRecovery=False)
            results[host] = result
        return self.skill_result, results


@contextmanager
def software_folder_gate(folder, name):
    """Share the lock used by independent Codex and Agy Skill installs."""
    safe_path(folder).mkdir(parents=True, exist_ok=True)
    lock = folder / name
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise InstallError(f"软件目录锁不是普通文件 {lock}。")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield fd
    finally:
        os.close(fd)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", "--delivery-manifest", type=Path, required=True)
    parser.add_argument("--delivery-home", type=Path, help="明确指定当前进程隔离的 HOME。")
    toggle = parser.add_mutually_exclusive_group(required=True)
    toggle.add_argument("--scan", action="store_true", help="只核对现有安装范围与宿主。")
    toggle.add_argument("--mode", choices=("install", "upgrade", "reinstall"))
    parser.add_argument("--host", action="append", choices=HOSTS, default=[])
    parser.add_argument("--agy", type=Path, help="官方 Antigravity CLI 的可执行绝对路径。")
    parser.add_argument("--confirm", action="store_true", help="已明确同意变更全部已安装组件。")
    parser.add_argument("--confirmed-scan", type=Path, help="用户已确认范围的同批 --scan JSON 输出。")
    args = parser.parse_args(argv)
    if args.scan and (args.host or args.confirm or args.confirmed_scan):
        parser.error("扫描不接收安装范围或安装确认。")
    if args.mode == "install" and args.confirmed_scan:
        parser.error("--confirmed-scan 仅用于全量升级或重装。")

    started = monotonic()
    installer = None
    try:
        if args.mode in {"upgrade", "reinstall"} and (not args.confirm or args.host):
            raise InstallError("请确认升级或重装全部已安装组件。部分授权时不会执行。")
        confirmed_scope = None
        if args.confirmed_scan:
            confirmed_scope = read_json(args.confirmed_scan).get("upgradeScope")
            if not isinstance(confirmed_scope, dict):
                raise InstallError("无法读取已确认的升级范围。请重新执行 --scan 并确认。")
        manifest = args.manifest.resolve(strict=True)
        home = (args.delivery_home or Path.home()).resolve(strict=True)
        # A local package is intended for isolated tests, including when no home flag is passed.
        delivery = read_manifest(manifest)
        env = installer_environment(home, args.delivery_home is not None or delivery["profile"] == "local-test")
        installer = Installer(home, manifest, delivery, env, agy_cli=args.agy)
        if args.scan:
            current = installer.inventory()
            output = {"delivery": {"state": "checked", "version": installer.manifest["productVersion"]},
                      "hosts": installer.hosts, "skill": {"installed": installer.skill.exists()},
                      "upgradeScope": installer.upgrade_scope(current)}
        else:
            with installation(home) as install_fd:
                installer.lock_fds = (install_fd,)
                # Host commands use this HOME outside the delivery directory.
                scratch_root = safe_path(directory(home))
                tmp = Path(env.get("TMPDIR", scratch_root))
                if not tmp.exists():
                    safe_path(tmp).mkdir(parents=True, mode=0o700)
                with TemporaryDirectory(prefix=".worklog-install-", dir=scratch_root) as staging:
                    with software_folder_gate(installer.skill.parent, ".worklog-install.lock") as skill_fd, \
                            change_gate(scratch_root) as write_fd:
                        installer.lock_fds = (install_fd, skill_fd, write_fd)
                        skill, results = installer.execute(args.mode, args.host, args.confirm, Path(staging),
                                                           confirmed_scope=confirmed_scope)
                        installer.mark_stage("核验后台运行文件")
                        schedule = installer.schedule(args.mode, results) if args.mode != "install" else None
                    installer.lock_fds = (install_fd,)
                    if args.mode == "install":
                        schedule = installer.schedule(args.mode, results)
            output = {"delivery": {"state": "installed", "version": installer.manifest["productVersion"]},
                      "hosts": installer.hosts, "skill": skill, "schedule": schedule}
    except (KeyboardInterrupt, OSError, ValueError, KeyError, TypeError, RuntimeError,
            InstallError, subprocess.SubprocessError, BadZipFile, TarError, EOFError) as error:
        output = {"delivery": {"state": "failed", "phase": installer.stage if installer else "预检",
                               "message": str(error) or "安装被中断。",
                               "reinstall": [
                                   sys.executable, str(Path(sys.argv[0]).resolve()), "--manifest", str(args.manifest),
                                   *(["--mode", "install", *[part for name in args.host for part in ("--host", name)]]
                                     if args.mode == "install" else ["--mode", "reinstall", "--confirm"]),
                                   *([] if args.delivery_home is None else ["--delivery-home", str(args.delivery_home)]),
                                   *([] if args.agy is None else ["--agy", str(args.agy)]),
                                   *([] if args.confirmed_scan is None else
                                     ["--confirmed-scan", str(args.confirmed_scan.absolute())]),
                               ]},
                  "hosts": installer.hosts if installer else {}}
        if installer and installer.skill_result is not None:
            output["skill"] = installer.skill_result
    output["timings"] = {"totalSeconds": round(monotonic() - started, 3),
                         "phases": installer.stage_timings() if installer else []}
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return int(output["delivery"]["state"] == "failed")


if __name__ == "__main__":
    raise SystemExit(main())
