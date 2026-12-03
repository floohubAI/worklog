"""Apply one current workLog installation target using its own channel."""

from base64 import b64decode, b64encode
from contextlib import ExitStack, contextmanager, nullcontext
from copy import deepcopy
from hashlib import sha1, sha256, sha512
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
import os
from pathlib import Path, PurePosixPath
import re
from secrets import token_urlsafe
import shutil
import socket
import stat
import subprocess
import sys
from tarfile import TarError
from tempfile import TemporaryDirectory, mkdtemp
from threading import Thread
from time import monotonic, sleep
from zipfile import ZipFile

from worklog_schedule import CODEX_DESKTOP, DSH_PACKAGE, OPENCODE_PACKAGE, opencode_selector, read_registration
from worklog_update import check_lock, confirmed_target, history_for, inventory, read_histories, update_directory
import worklog_update_sources as sources

try:
    from worklog_codex_install import (
        InstallError, exchange_paths, install_plugin, install_skill_archive, locked, verified_payload, verify_runtime,
        write_atomic,
    )
except ModuleNotFoundError as error:
    if error.name != "worklog_codex_install":
        raise
    from gui.codex.install import (
        InstallError, exchange_paths, install_plugin, install_skill_archive, locked, verified_payload, verify_runtime,
        write_atomic,
    )

try:
    from panel_assets import SharedResourceError, load_panel_assets
except ModuleNotFoundError as error:
    if error.name != "panel_assets":
        raise
    from gui.shared.panel_assets import SharedResourceError, load_panel_assets


BUNDLE_IDS = {"codex": "com.openai.codex", "dsh": "com.deepseek.dsh", "opencode": "ai.opencode.desktop"}
MARKET = "worklog-codex"
ERRORS = (*sources.QUERY_ERRORS, AttributeError, IndexError, InstallError, SharedResourceError, TarError)


class Unsupported(ValueError):
    pass


class WaitingForExit(ValueError):
    pass


class TargetChanged(ValueError):
    pass


def _dsh_diagnostics(stdout, stderr):
    details = []
    for output in (stdout, stderr):
        if isinstance(output, bytes):
            output = output.decode(errors="replace")
        if output := (output or "").strip():
            marker = re.search(r"\[?ERR_PNPM_[A-Z0-9_]+\]?", output)
            if len(output) <= 1000 or not marker:
                details.append(output[-1000:])
            else:
                details.append(f"{output[marker.start():][:700]}\n…\n{output[-300:]}")
    return "\n".join(details)


def run(args, cwd, environment, *, timeout=150, pass_fds=(), include_stdout=False):
    try:
        result = subprocess.run(args, cwd=cwd, env=environment, input="", text=True,
                                capture_output=True, timeout=timeout, pass_fds=pass_fds)
    except subprocess.TimeoutExpired as error:
        if not include_stdout:
            raise
        detail = _dsh_diagnostics(error.stdout, error.stderr)
        raise InstallError(f"DSH 原生命令超过 {timeout} 秒。" + (f"\n{detail}" if detail else "")) from error
    if result.returncode:
        if include_stdout:
            # DSH's stderr can contain just a wrapper while pnpm prints the actual error to stdout.
            detail = _dsh_diagnostics(result.stdout, result.stderr)
        else:
            detail = (result.stderr.strip() or result.stdout.strip())[-1000:]
        raise InstallError(detail or f"退出码 {result.returncode}")
    return result.stdout.strip()


def running(component, home):
    if sys.platform != "darwin":
        return False
    bundle = json.dumps(BUNDLE_IDS[component])
    script = f'ObjC.import("AppKit"); String($.NSRunningApplication.runningApplicationsWithBundleIdentifier({bundle}).count)'
    return int(run(["/usr/bin/osascript", "-l", "JavaScript", "-e", script], home, None, timeout=5)) > 0


def environment_for(home, directory, *, explicit_home):
    inherited = {"PATH": os.environ.get("PATH", os.defpath)} if explicit_home else os.environ
    environment = {key: value for key, value in inherited.items()
                   if not key.lower().startswith(("git_", "npm_config_", "pnpm_"))}
    environment["HOME"] = str(home)
    for name, relative in (("CONFIG", ".config"), ("DATA", ".local/share"), ("CACHE", ".cache"), ("STATE", ".local/state")):
        environment.setdefault(f"XDG_{name}_HOME", str(home / relative))
    registration = read_registration(directory / "schedule.json")
    if cache := registration.get("opencodeCacheHome"):
        environment["XDG_CACHE_HOME"] = cache
    return environment


def native_cli(component, environment):
    detected = shutil.which(component, path=environment.get("PATH", os.defpath))
    embedded = {"codex": CODEX_DESKTOP, "dsh": (sources.DSH_CLI,), "opencode": (sources.OPENCODE_CLI,)}[component]
    bundled = next((path for path in embedded if os.access(path, os.X_OK)), None)
    executable = (detected or bundled) if component == "codex" else (bundled or detected)
    if executable is None:
        raise Unsupported("未找到该宿主可用的原生插件命令。")
    return executable


def pinned_git_environment(environment, repository, selector=None):
    # Only the verified repository can answer the native Git subprocess. Its
    # registration still uses the original official URL and rolling branch.
    pairs = [("protocol.allow", "never"), ("protocol.file.allow", "always")]
    urls = {sources.GITHUB, sources.GITHUB.lower(), sources.GITHUB.replace("https://github.com/", "git@github.com:"),
            sources.GITHUB.replace("https://", "ssh://git@")}
    if selector is not None:
        spelling = selector.partition("#")[0].removeprefix("git+")
        if sources._official_repo(spelling):
            urls.add(f"https://github.com/{spelling.partition(':')[2]}" if spelling.lower().startswith("github:")
                     else spelling)
    url_key = f"url.{repository.as_uri()}.insteadOf"
    for url in sorted(urls | {value.lower() for value in urls}):
        base = url.removesuffix(".git")
        pairs.extend([(url_key, base), (url_key, base + ".git")])
    env = {**environment, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0",
           "GIT_CONFIG_COUNT": str(len(pairs))}
    for index, (key, value) in enumerate(pairs):
        env[f"GIT_CONFIG_KEY_{index}"] = key
        env[f"GIT_CONFIG_VALUE_{index}"] = value
    return env


def fetch_asset(component, target, scratch):
    digest = target.get("sha256")
    integrity = target.get("integrity")
    if digest is None and integrity is None:
        raise Unsupported("该目标缺少发布资产 SHA-256 或 npm SHA-512，无法安全安装。请重新检查更新。")
    data = sources._read_url(target["asset_url"])
    if ((digest is not None and sha256(data).hexdigest() != digest)
        or (integrity is not None and "sha512-" + b64encode(sha512(data).digest()).decode("ascii") != integrity)):
        raise InstallError("下载的发布资产与已确认的校验值不符。")
    archive = scratch / target["asset_url"].rsplit("/", 1)[-1]
    archive.write_bytes(data)
    if component == "dsh":
        with sources.open_tar(archive, mode="r:gz") as package:
            member = [item for item in package if item.name == "package/package.json" and item.isfile()]
            if len(member) != 1:
                raise InstallError("DSH 发布包缺少唯一的包清单。")
            metadata = json.load(package.extractfile(member[0]))
            if (not isinstance(metadata, dict) or metadata.get("name") != DSH_PACKAGE
                    or metadata.get("version") != target["version"]):
                raise InstallError("DSH 发布包名称或版本与已确认目标不符。")
    return archive


def full_zip(archive, target, scratch):
    directory = scratch / archive.name.removesuffix("-full.zip")
    names = set()
    with ZipFile(archive) as zipped:
        for item in zipped.infolist():
            relative = PurePosixPath(item.filename)
            if (len(relative.parts) < 2 or relative.parts[0] != directory.name or ".." in relative.parts
                or relative.as_posix() != item.filename or item.is_dir() or item.filename in names
                or stat.S_IFMT(item.external_attr >> 16) not in (0, stat.S_IFREG)):
                raise InstallError("Codex 完整发布包含有无效文件路径或类型。")
            names.add(item.filename)
            path = directory.joinpath(*relative.parts[1:])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(zipped.read(item))
    payload, archive_id = verified_payload(directory)
    manifest = json.loads(payload[sources.CODEX_MANIFEST])
    release = json.loads(payload["worklog-panel/release-version.json"])
    if (manifest["name"] != MARKET or "gui-codex-v" + manifest["version"] != target["version"]
            or release["version"] != target["version"]):
        raise InstallError("Codex 完整发布包版本与已确认目标不符。")
    return payload, archive_id


def install_codex(row, target, account, scratch, environment, archive, repository, guard, *, writer=None, pass_fds=()):
    config = Path(row["evidence"]["config_paths"][0])
    if config.name != "config.toml":
        raise Unsupported("Codex 原生命令只支持已确认配置目录内的 config.toml。")
    profile = config.parent
    executable = native_cli("codex", environment)
    environment = {**environment, "CODEX_HOME": str(profile)}
    version = target["version"].removeprefix("gui-codex-v")
    prior_version = row["installed_version"].removeprefix("gui-codex-v")
    # The Marketplace runtime can install a missing common Skill. Supply
    # a disposable copy instead of a live shared path during verification.
    verify_home = scratch / "codex-runtime-home"
    skill = verify_home / ".agents/skills/worklog"
    public_skill = account / ".agents/skills/worklog"
    if not public_skill.is_dir():
        raise Unsupported("找不到已安装的公用 CLI／Skill，无法验证新版 Codex 插件。")
    shutil.copytree(public_skill, skill, symlinks=True, ignore=shutil.ignore_patterns("__pycache__"))

    def verify_cache(marketplace=None):
        plugin_id = row["evidence"]["plugin_id"]
        caches = [cached for cached, current in sources._codex_cached(config, plugin_id) if current == version]
        if not caches:
            raise InstallError("找不到与目标匹配的 Codex 插件缓存。")
        installed = next((path for path in caches if path.name == version), caches[0])
        if marketplace is not None and (
            sources._runtime_files(installed, ignore_pycache=False) !=
            sources._runtime_files(marketplace / "worklog-panel", ignore_pycache=False)
            or sources._installation_digest(installed) != sources._installation_digest(marketplace / "worklog-panel")
        ):
            raise InstallError("Codex 插件缓存与已确认的 Marketplace 提交内容不符。")
        verify_runtime(installed, profile, {**environment, "HOME": str(verify_home)})

    def verify_zip_cache(files, report):
        value = report.get("installedPath")
        cache = sources._codex_cache_root(config, row["evidence"]["plugin_id"]).absolute()
        installed = Path(value) if isinstance(value, str) else None
        if installed not in (cache / version, cache / "local") or installed.resolve() != installed:
            raise InstallError("Codex 返回的完整 ZIP 活动缓存路径无效。")
        expected = {Path(name).relative_to("worklog-panel"): data for name, data in files.items()}
        if (sources._runtime_files(installed, ignore_pycache=False) != expected.keys()
            or any((path := installed / relative).resolve() != path or path.read_bytes() != data
                   for relative, data in expected.items())):
            raise InstallError("Codex 活动缓存文件或 MCP 清单与已校验的完整 ZIP 不符。")
        verify_runtime(installed, profile, {**environment, "HOME": str(verify_home)})

    with locked(profile, ".worklog-codex-install.lock"):
        if archive is not None:
            payload, archive_id = full_zip(archive, target, scratch)
            install_plugin(payload, archive_id, target["version"], profile, executable,
                           environment=environment, previous_version=prior_version, verify=verify_zip_cache,
                           before_mutation=guard, writer=writer, pass_fds=pass_fds)
        else:
            guard()
            with writer() if writer is not None else nullcontext():
                output = run([executable, "plugin", "marketplace", "upgrade", MARKET, "--json"],
                             profile, pinned_git_environment(environment, repository), pass_fds=pass_fds)
            report = json.loads(output)
            roots = report.get("upgradedRoots") if isinstance(report, dict) else None
            if (not isinstance(roots, list) or len(roots) != 1 or not isinstance(roots[0], str)
                or report.get("errors") != []):
                raise InstallError("Codex 未确认唯一的 workLog Marketplace 已经更新。")
            root = Path(roots[0]).resolve()
            if root != (profile / ".tmp/marketplaces" / MARKET).resolve():
                raise InstallError("Codex 更新后的 Marketplace 目录与已登记的位置不符。")
            verify_marketplace_commit(repository, root, target["revision"])
            verify_cache(root)


def verify_marketplace_commit(repository, root, revision):
    if (root / ".git").exists():
        observed = sources._update_git(root, "rev-parse", "HEAD")
        if observed != revision:
            raise InstallError("Codex Marketplace 安装的 Git 提交与已确认目标不符。")
    result = sources._update_git(repository, "ls-tree", "-rz", revision).split("\x00")
    expected_plugin = set()
    for item in filter(None, result):
        metadata, name = item.split("\t", 1)
        mode, kind, oid = metadata.split(" ")
        path = root / name
        if (kind != "blob" or mode not in {"100644", "100755"}
                or path.is_symlink() or not path.is_file() or git_blob(path) != oid):
            raise InstallError("Codex Marketplace 文件与已确认 Git 提交不符。")
        if name.startswith("worklog-panel/"):
            expected_plugin.add(Path(name).relative_to("worklog-panel"))
    if expected_plugin != sources._runtime_files(root / "worklog-panel", ignore_pycache=False):
        raise InstallError("Codex Marketplace 插件目录有超出已确认提交的文件。")


def git_blob(path):
    data = path.read_bytes()
    return sha1(f"blob {len(data)}\0".encode("ascii") + data).hexdigest()


@contextmanager
def dsh_profile_lock(config, command, environment):
    path = config.with_suffix(".json.lock")
    if os.path.lexists(path) and (path.is_symlink() or not path.is_file()):
        raise Unsupported("DSH 原生锁路径不是普通锁文件，已保留原版。")
    # Let DSH recover a stale native lock using its own protocol.
    try:
        holder = int(path.read_text(encoding="ascii"))
        if holder > 0:
            os.kill(holder, 0)
    except ProcessLookupError:
        run([*command, "list", "--json"], config.parent, environment, timeout=5)
    except (FileNotFoundError, PermissionError, ValueError, OverflowError):
        pass
    # The desktop CLI uses the same exclusive record and PID format.
    try:
        with path.open("x", encoding="ascii") as lock:
            lock.write(f"{os.getpid()}\n")
    except FileExistsError as error:
        raise InstallError("DSH 配置正由宿主或原生命令锁定，请稍后重试。") from error
    try:
        yield
    finally:
        path.unlink(missing_ok=True)


def swap_dsh_profile(profile, replacement):
    # A desktop profile and its prepared replacement are on the same volume.
    # Swap the directory entries so both pnpm locks and the plugin link change
    # together, including if the updater process is interrupted.
    if sys.platform != "darwin":
        raise Unsupported("该 DSH 安装无法使用 macOS 原子目录切换，已保留原版。")
    exchange_paths(profile, replacement)


@contextmanager
def dsh_registry_replay(metadata, target, data):
    tarball = "/" + target["asset_url"].removeprefix(sources.NPM + "/")

    class Replay(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/" + DSH_PACKAGE:
                content_type, body = "application/json", packument
            elif self.path == tarball:
                content_type, body = "application/octet-stream", data
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Replay) as server:
        registry = f"http://127.0.0.1:{server.server_port}"
        replay = deepcopy(metadata)
        for version in replay["versions"].values():
            if isinstance(version, dict) and isinstance(version.get("dist"), dict):
                dist = version["dist"]
                path = tarball if dist.get("tarball") == target["asset_url"] else "/unconfirmed-asset"
                dist["tarball"] = registry + path
        packument = json.dumps(replay).encode("utf-8")
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield registry
        finally:
            server.shutdown()
            thread.join()


DSH_WANTED_LOCK = Path("pnpm-lock.yaml")
DSH_ACTIVE_LOCK = Path("node_modules/.pnpm/lock.yaml")
DSH_LINK = Path("node_modules") / DSH_PACKAGE
DSH_LOCKS = DSH_WANTED_LOCK, DSH_ACTIVE_LOCK
DSH_DEPENDENCIES = ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies",
                    "bundledDependencies", "bundleDependencies")


def dsh_saved_archive(directory, target):
    checksum = target.get("sha256")
    if checksum is None:
        digest = b64decode(target["integrity"].removeprefix("sha512-"), validate=True)
        if len(digest) != 64:
            raise Unsupported("DSH 公共 npm 目标缺少可核验的 SHA-512。")
        checksum = "npm-sha512-" + digest.hex()
    return directory / "update-assets" / checksum / target["asset_url"].rsplit("/", 1)[-1]


def dsh_registry_link(version):
    return Path(f".pnpm/{DSH_PACKAGE}@{version}/node_modules/{DSH_PACKAGE}")


def dsh_profile_layout(profile):
    def identity(path):
        info = path.lstat()
        return info.st_dev, info.st_ino, info.st_mode, info.st_mtime_ns, info.st_size

    return {path.relative_to(profile): identity(path) for path in (profile, *profile.rglob("*"))}


def dsh_profile_has_identity(path, identity):
    try:
        return os.path.samestat(path.lstat(), identity)
    except FileNotFoundError:
        return False


def dsh_registry_lock_integrity(lock, version):
    key = re.escape(f"{DSH_PACKAGE}@{version}")
    resolution = re.search(
        rf"(?m)^packages:\n\n  {key}:\n    resolution: \{{integrity: (sha512-[A-Za-z0-9+/]{{86}}==)\}}\n"
        rf"(?:    engines: \{{[^{{}}\n]*\}}\n)?\nsnapshots:\n\n  {key}: \{{\}}\n\Z", lock)
    return resolution[1] if resolution and "://" not in lock else None


def dsh_registry_baseline(profile, selector, version):
    if sys.platform != "darwin":
        raise Unsupported("此 DSH 配置需要 macOS 的原子目录切换。")
    manifest = profile / "package.json"
    raw = manifest.read_bytes()
    registration = json.loads(raw)
    if (registration.get("dependencies") != {DSH_PACKAGE: selector}
            or any(registration.get(field) for field in DSH_DEPENDENCIES[1:])
            or any(registration.get(field) for field in ("pnpm", "workspaces", "packageManager"))
            or any(os.path.lexists(profile / name) for name in (".npmrc", "pnpm-workspace.yaml", "package-lock.json"))):
        raise Unsupported("DSH 公共 npm 自动更新仅支持没有额外依赖或定制 pnpm 设置的单插件配置，已保留原版。")
    link = profile / DSH_LINK
    wanted, active = (profile / lock for lock in DSH_LOCKS)
    modules = profile / "node_modules/.modules.yaml"
    if (any(path.is_symlink() for path in (wanted, active, modules, link.parent, active.parent))
            or not all(path.is_file() for path in (wanted, active))
            or not modules.is_file()
            or not link.is_symlink() or Path(os.readlink(link)) != dsh_registry_link(version)
            or link.resolve() != link.parent / dsh_registry_link(version)
            or not (link / "package.json").is_file()):
        raise Unsupported("该 DSH 公共 npm 安装没有受支持的原生 pnpm 锁和插件链接布局，已保留原版。")
    locks = wanted.read_bytes(), active.read_bytes()
    if locks[0] != locks[1] or not dsh_registry_lock_integrity(locks[0].decode("utf-8"), version):
        raise Unsupported("DSH 的原生 pnpm 锁不一致或包含额外依赖，已保留原版。")
    installed = sources._installation_digest(link.resolve())
    if installed is None:
        raise InstallError("无法读取当前 DSH 插件文件。")
    return raw, locks, installed


def verify_dsh_registry_package(profile, target, selector, raw, archive, digest, environment):
    active = (profile / DSH_ACTIVE_LOCK).read_text(encoding="utf-8")
    if ((profile / "package.json").read_bytes() != raw
            or (profile / DSH_WANTED_LOCK).read_text(encoding="utf-8") != active
            or dsh_registry_lock_integrity(active, target["version"]) != target["integrity"]):
        raise InstallError("DSH 原生安装没有保留原登记、目标版本和 SHA-512 锁定信息。")
    result = sources._dsh_inventory(Path(environment["HOME"]), profile / "package.json", environment,
                                   profile / DSH_ACTIVE_LOCK, selector, target["version"])
    link = profile / DSH_LINK
    expected = dsh_registry_link(target["version"])
    if (result.get("version") != target["version"] or result.get("resolved") != target["asset_url"]
            or not link.is_symlink() or Path(os.readlink(link)) != expected
            or link.resolve() != link.parent / expected
            or not sources._match_dsh_archive(link.resolve(), archive, digest, exact=True)):
        raise InstallError("DSH 实装版本、公共 npm 来源或插件文件与已确认的 TGZ 不符。")
    load_panel_assets(link.resolve() / "skills/worklog", "dashboard")


def install_dsh_registry(command, profile, row, target, archive, metadata, environment, guard, *, writer=None):
    if not target.get("integrity") or metadata is None:
        raise Unsupported("公共 npm 更新需要已确认的 SHA-512 和原始 Registry 元数据。")
    selector = row["channel"]["selector"]
    old_version = row["installed_version"]
    current = dsh_registry_baseline(profile, selector, old_version)
    raw, locks, _ = current
    manifest = metadata["versions"][target["version"]]
    data = archive.read_bytes()
    if "sha512-" + b64encode(sha512(data).digest()).decode("ascii") != target["integrity"]:
        raise InstallError("本机保存的 npm TGZ 与已确认的 SHA-512 不符。")
    with sources.open_tar(fileobj=BytesIO(data), mode="r:gz") as package:
        packaged = json.load(package.extractfile("package/package.json"))
    if any(item.get(field) for item in (manifest, packaged) for field in DSH_DEPENDENCIES):
        raise Unsupported("该 workLog npm 版本需要额外依赖，已保留原版。")
    digest = sha256(data).hexdigest()

    with TemporaryDirectory(prefix="dsh-registry-", dir=archive.parent) as temporary:
        stage = Path(temporary)
        staged_home = stage / "dsh"
        staged = staged_home / "profiles/desktop"
        staged.mkdir(parents=True)
        isolated = {"PATH": environment["PATH"], "HOME": str(stage), "DSH_HOME": str(staged_home),
                    "XDG_CACHE_HOME": str(stage / "cache"), "XDG_CONFIG_HOME": str(stage / "config"),
                    "XDG_DATA_HOME": str(stage / "data"), "XDG_STATE_HOME": str(stage / "state"),
                    "NO_PROXY": "127.0.0.1", "CI": "true"}
        (staged / "package.json").write_bytes(raw)
        (staged / DSH_WANTED_LOCK).write_bytes(locks[0])
        with dsh_registry_replay(metadata, target, data) as registry:
            run([*command, "update", DSH_PACKAGE, "--no-save", "--ignore-scripts",
                 "--fetch-retries=0", "--registry", registry], staged, isolated, include_stdout=True)
        verify_dsh_registry_package(staged, target, selector, raw, archive, digest, isolated)
        modules_file = Path("node_modules/.modules.yaml")
        guard()
        with dsh_profile_lock(profile / "package.json", command, environment):
            guard()
            if dsh_registry_baseline(profile, selector, old_version) != current:
                raise TargetChanged("暂存更新期间 DSH 原安装发生变化，请重新检查。")
            previous_modules, staged_modules = (sources._metadata(root / modules_file) for root in (profile, staged))
            expected_modules = {key: value for key, value in staged_modules.items() if key not in {"storeDir", "prunedAt"}}
            if ((profile / modules_file).is_symlink() or not expected_modules
                    or {key: value for key, value in previous_modules.items() if key not in {"storeDir", "prunedAt"}}
                    != expected_modules):
                raise Unsupported("DSH 原配置与原生暂存安装的 pnpm 布局不同，已保留原版。")
            original = profile.lstat()
            transaction = Path(mkdtemp(prefix=".worklog-dsh-backup-", dir=profile.parent))
            replacement = transaction / "desktop"
            retain_backup = False
            try:
                # Unchanged files retain their inode, permissions and attributes.
                # Only replace directory entries in this private copy.
                virtual_package = DSH_LINK.parent / dsh_registry_link(target["version"]).parents[1]
                if os.path.lexists(profile / virtual_package):
                    raise Unsupported("DSH 已有目标版本的缓存目录，请先核对其来源。")
                layout = dsh_profile_layout(profile)
                shutil.copytree(profile, replacement, symlinks=True, copy_function=os.link)
                shutil.copytree(staged / virtual_package, replacement / virtual_package)
                for lock in DSH_LOCKS:
                    write_atomic(replacement / lock, (staged / lock).read_bytes())
                (replacement / DSH_LINK).unlink()
                (replacement / DSH_LINK).symlink_to(dsh_registry_link(target["version"]))
                verify_dsh_registry_package(replacement, target, selector, raw, archive, digest, isolated)
                prepared = replacement.lstat()
                prepared_layout = dsh_profile_layout(replacement) if writer is None else None
                guard()
                if (not dsh_profile_has_identity(profile, original)
                        or dsh_registry_baseline(profile, selector, old_version) != current):
                    raise TargetChanged("DSH 配置在原子切换前发生变化。")
                after = {profile / name: tree_stamp(replacement / name, leaf_link=name == DSH_LINK)
                         for name in (*DSH_LOCKS, DSH_LINK, virtual_package)}
                try:
                    with writer(expected=after) if writer is not None else nullcontext():
                        if not dsh_profile_has_identity(profile, original) or dsh_profile_layout(profile) != layout:
                            raise TargetChanged("暂存后 DSH 配置目录发生变化，请重新预览。")
                        swap_dsh_profile(profile, replacement)
                    verify_dsh_registry_package(profile, target, selector, raw, archive, digest, isolated)
                    if not (dsh_profile_has_identity(profile, prepared)
                            and dsh_profile_has_identity(replacement, original)):
                        raise InstallError("原子切换后的 DSH 配置目录身份与已核验内容不符。")
                except BaseException:
                    if writer is not None:
                        raise
                    retain_backup = True
                    try:
                        if not dsh_profile_has_identity(profile, original):
                            if not (dsh_profile_has_identity(profile, prepared)
                                    and dsh_profile_has_identity(replacement, original)
                                    and dsh_profile_layout(profile) == prepared_layout
                                    and dsh_profile_layout(replacement) == layout):
                                raise InstallError("DSH 配置目录已变更。")
                            swap_dsh_profile(profile, replacement)
                        if not dsh_profile_has_identity(profile, original):
                            raise InstallError("无法从原路径确认已恢复的 DSH 配置。")
                        retain_backup = False
                    except (OSError, InstallError) as error:
                        raise InstallError(f"无法恢复先前的 DSH 配置。请核对备份 {replacement}。") from error
                    raise
            finally:
                if not retain_backup:
                    shutil.rmtree(transaction)


def dsh_command_for(config, environment):
    return [native_cli("dsh", environment), "plugin", "--profile", "desktop"], {
        **environment, "DSH_HOME": str(config.parents[2]),
    }


def dsh_release_store(profile):
    try:
        metadata = (profile / "node_modules/.modules.yaml").read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    try:
        store = sources._object(json.loads(metadata)).get("storeDir")
    except json.JSONDecodeError:
        # Older pnpm versions wrote YAML rather than JSON.
        match = re.search(r"(?m)^storeDir:[ \t]*([^\r\n]+)", metadata)
        store = match[1].strip() if match else ""
        if store.startswith("'") and store.endswith("'"):
            store = store[1:-1].replace("''", "'")
        elif store.startswith('"'):
            store = json.loads(store)
    if not isinstance(store, str) or any(char in store for char in "\0\r\n") or not Path(store).is_absolute():
        raise Unsupported("无法确认 DSH 当前使用的 pnpm 存储目录，已保留原版。")
    return store


def install_dsh(row, target, directory, archive, environment, guard, *, registry_metadata=None, writer=None, pass_fds=()):
    configs = {Path(name).resolve(strict=True) for name in row["evidence"]["config_paths"]}
    if len(configs) != 1:
        raise Unsupported("该 DSH 安装有多个配置登记，无法用一个原生配置独立更新。")
    config, = configs
    if config.parts[-3:] != ("profiles", "desktop", "package.json"):
        raise Unsupported("DSH 原生命令需要已登记的 profiles/desktop/package.json。")
    command, environment = dsh_command_for(config, environment)
    with locked(config.parent, ".worklog-update.lock"):
        release = row["channel"]["kind"] == "release"
        store = dsh_release_store(config.parent) if release else None
        # Keep the verified bytes available for the journal and for Release provenance.
        saved = dsh_saved_archive(directory, target)
        guard()
        with writer(saved) if writer is not None else nullcontext():
            saved.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            write_atomic(saved, archive.read_bytes())
        if not release:
            return install_dsh_registry(command, config.parent, row, target, saved, registry_metadata,
                                        environment, guard, writer=writer)
        store_args = ["--store-dir", store] if store is not None else []
        guard()
        with writer() if writer is not None else nullcontext():
            run([*command, "add", str(saved), "--ignore-scripts", "--registry", sources.NPM, *store_args],
                config.parent, environment, pass_fds=pass_fds, include_stdout=True)
        if store is not None and dsh_release_store(config.parent) != store:
            raise InstallError("DSH 安装后使用的 pnpm 存储目录与更新前不符。")
        installed = (config.parent / "node_modules" / DSH_PACKAGE).resolve()
        if not sources._match_dsh_archive(installed, saved, target["sha256"]):
            raise InstallError("DSH 安装后的文件与已确认的 TGZ 内容不符。")
        load_panel_assets(installed / "skills/worklog", "dashboard")


def opencode_registration(config, channel):
    metadata = sources._metadata(config, jsonc=True)
    settings = metadata.get("plugins", metadata.get("plugin"))
    if not isinstance(settings, list):
        return set()
    return {selector for item in settings if isinstance(selector := opencode_selector(item), str)
            and sources._opencode_git(selector, config) == (channel["source"], channel["ref"])}


def opencode_update(executable, selector, previous_revision, scratch, environment, *, cached_target=None):
    # The native command needs a service. Its only configured plugin is the
    # selected installation. User config, project scope and other plugins are absent.
    environment = {key: value for key, value in environment.items() if not key.startswith("OPENCODE_")}
    for variable, path in (("HOME", "home"), ("XDG_CONFIG_HOME", "config"),
                           ("XDG_STATE_HOME", "state"), ("XDG_DATA_HOME", "data")):
        location = scratch / path
        location.mkdir()
        environment[variable] = str(location)
    config = scratch / "config/opencode.json"
    config.write_text(json.dumps({"plugins": [selector]}), encoding="utf-8")
    environment.update(OPENCODE_CONFIG=str(config), OPENCODE_PASSWORD=token_urlsafe(24),
                       XDG_CONFIG_DIRS=str(scratch / "config"), XDG_DATA_DIRS=str(scratch / "data"),
                       NO_PROXY="127.0.0.1,localhost,::1", no_proxy="127.0.0.1,localhost,::1")
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    log = scratch / "opencode.log"
    with log.open("wb") as output, subprocess.Popen(
        [executable, "serve", "--hostname", "127.0.0.1", "--port", str(port)],
        cwd=scratch, env=environment, stdin=subprocess.DEVNULL, stdout=output, stderr=output,
    ) as service:
        try:
            deadline = monotonic() + 12
            while monotonic() < deadline and service.poll() is None:
                if url in log.read_text(encoding="utf-8", errors="replace"):
                    try:
                        listing = run([executable, "plugin", "list", "--server", url], scratch, environment, timeout=2)
                    except (InstallError, subprocess.TimeoutExpired):
                        sleep(0.2)
                        continue
                    revisions = [parts[1] for line in listing.splitlines() if len(parts := line.split()) == 3
                                 and parts[0] == OPENCODE_PACKAGE and parts[2] == selector
                                 and 7 <= len(parts[1]) <= 40]
                    if len(revisions) == 1:
                        if cached_target and cached_target.startswith(revisions[0]):
                            return "reused"
                        if previous_revision.startswith(revisions[0]):
                            break
                sleep(0.2)
            else:
                raise InstallError("OpenCode 的独立原生命令服务未读到已确认的插件登记。")
            run([executable, "plugin", "update", "--server", url, selector], scratch, environment, timeout=90)
            return "updated"
        finally:
            if service.poll() is None:
                service.terminate()
                try:
                    service.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    service.kill()
                    service.wait()


def resource_version(entry, declaration):
    versions = re.findall(declaration, entry.read_text(encoding="utf-8"), re.MULTILINE)
    if len(versions) != 1:
        raise InstallError(f"无法核对插件声明的共享资源版本：{entry}")
    return int(versions[0])


def opencode_resource_version(entry):
    return resource_version(entry, r"^const guiResourceVersion = ([0-9]+);\s*$")


def verify_shared_skill(expected, skill, home, environment):
    scripts = skill / "scripts"
    if not (scripts / "panel_bridge.py").is_file() or not (scripts / "worklog.py").is_file():
        raise InstallError("无法核对插件与当前公用 CLI／Skill 的资源契约。")
    for surface in ("dashboard", "project"):
        rendered = run([sys.executable, "-E", "-s", "-B", str(scripts / "panel_assets.py"),
                        "--skill", str(skill), "--surface", surface], home, environment, timeout=15)
        reply = json.loads(rendered)
        if (not isinstance(reply, dict) or not isinstance(reply.get("html"), str)
                or sources._object(reply.get("config")).get("version") != expected):
            raise InstallError("插件与当前公用 CLI／Skill 的面板资源版本不兼容。")


def tree_stamp(path, *, leaf_link=False):
    """Hash typed entries with length-prefixed names and fixed-size payload digests."""
    if not os.path.lexists(path):
        return None
    digest = sha256()
    children = [] if path.is_symlink() else sorted(path.rglob("*"))
    for entry in (path, *children):
        mode = entry.lstat().st_mode
        name = os.fsencode(entry.relative_to(path))
        content = sha256()
        if stat.S_ISREG(mode):
            with entry.open("rb") as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    content.update(block)
        elif leaf_link and entry == path and stat.S_ISLNK(mode):
            content.update(os.fsencode(os.readlink(entry)))
        elif not stat.S_ISDIR(mode):
            raise Unsupported(f"安装目录包含无法验证的链接或文件类型：{entry}")
        digest.update(len(name).to_bytes(8, "big") + name + mode.to_bytes(8, "big") + content.digest())
    return digest.hexdigest()


def install_opencode(row, target, scratch, environment, repository, home, guard, *, writer=None):
    configs = {Path(name): Path(name).read_bytes() for name in row["evidence"]["config_paths"]}
    selectors = [opencode_registration(config, row["channel"]) for config in configs]
    if any(len(items) != 1 for items in selectors) or len(set().union(*selectors)) != 1:
        raise Unsupported("同一个 OpenCode 安装使用多个不一致的 Git selector，无法单独更新。")
    selector = next(iter(selectors[0]))
    live_cache = Path(environment["XDG_CACHE_HOME"]).resolve()
    staged_cache = scratch / "plugin-cache"
    scoped = pinned_git_environment({**environment, "XDG_CACHE_HOME": str(staged_cache)}, repository, selector)
    expected = (selector, target["revision"], target["version"])
    previous = (selector, row["installed_revision"], row["installed_version"])

    def matches(cache_environment, key):
        return [item for item in sources._opencode_locks(home, cache_environment) if item[:3] == key]

    def verify(item):
        _, revision, _, _, installed = item
        if any(git_blob(Path(installed) / filename) != sources._update_git(
            repository, "rev-parse", f"{revision}:gui/opencode/{filename}")
               for filename in ("package.json", "gui-experimental.cjs")):
            raise InstallError("OpenCode 缓存插件的清单或 GUI 入口与已确认 Git 提交不符。")

    with locked(live_cache / "opencode", ".worklog-update.lock"):
        guard()
        old = matches(environment, previous)
        cached = matches(environment, expected)
        if len(old) != 1 or len(cached) > 1:
            raise TargetChanged("OpenCode 无法绑定唯一的已确认旧缓存或目标缓存。")
        if cached:
            verify(cached[0])
        for item in old + cached:
            folder = Path(item[3]).parent
            shutil.copytree(folder, staged_cache / folder.relative_to(live_cache), symlinks=True)
        action = opencode_update(native_cli("opencode", environment), selector, row["installed_revision"], scratch,
                                 scoped, cached_target=target["revision"] if cached else None)
        candidates = matches(scoped, expected)
        if len(candidates) != 1 or any(config.read_bytes() != initial for config, initial in configs.items()):
            raise InstallError("OpenCode 未留下唯一的目标提交缓存，或更新期间插件配置发生变化。")
        if writer is not None:
            tree_stamp(Path(candidates[0][3]).parent)
        verify(candidates[0])
        if writer is not None:
            expected_contract = opencode_resource_version(Path(candidates[0][4]) / "gui-experimental.cjs")
            verify_shared_skill(expected_contract, home / ".agents/skills/worklog", home, environment)
        guard()
        if cached:
            if action != "reused":
                with TemporaryDirectory(prefix="verified-runtime-", dir=scratch) as temporary:
                    opencode_update(native_cli("opencode", environment), selector, target["revision"],
                                    Path(temporary), scoped, cached_target=target["revision"])
            active = cached[0]
        else:
            folder = Path(candidates[0][3]).parent
            destination = live_cache / folder.relative_to(staged_cache)
            destination.parent.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(prefix=".worklog-opencode-", dir=destination.parent) as temporary:
                staged = Path(temporary) / "cache"
                shutil.copytree(folder, staged, symlinks=True)
                if writer is not None:
                    tree_stamp(staged)
                with writer(destination) if writer is not None else nullcontext():
                    staged.rename(destination)
            observed = matches(environment, expected)
            if len(observed) != 1:
                raise InstallError("OpenCode 目标缓存未能从已登记的实装位置读回。")
            active = observed[0]
            verify(active)
    _, revision, version, lock, installed = active
    evidence = {**row["evidence"], "lock_paths": [lock], "installed_paths": [installed]}
    channel = row["channel"]
    return sources._installation("opencode", f"{channel['source']}#{channel['ref']}", version,
                                 channel, evidence, revision=revision,
                                 content=[sources._installation_digest(Path(installed))])


def execute(confirmation, *, home=None, journal_write=None, ensure_hosts=None, lock_fd=None, retained_contracts=()):
    directory = update_directory(home)
    account = (Path.home() if home is None else Path(home)).expanduser().resolve()
    receipt = {"state": "target_changed", "before": None, "after": None, "target": None,
               "message": None, "host_reload": None}
    if not isinstance(confirmation, dict) or not isinstance(confirmation.get("installation_id"), str):
        return {**receipt, "message": "更新需要已确认的完整本机目标。"}

    with ExitStack() as locks:
        def confirmed_opencode(config):
            channel = confirmation.get("channel")
            paths = confirmation.get("config_paths")
            if (not isinstance(channel, dict) or channel.get("kind") != "git" or channel.get("ref") != "main"
                or channel.get("source") != sources.GITHUB or not isinstance(paths, list) or str(config) not in paths):
                return ""
            staging_env = environment_for(account, directory, explicit_home=home is not None)
            selectors = opencode_registration(config, channel)
            revision, version = confirmation.get("installed_revision"), confirmation.get("installed_version")
            # This lookup only binds a still-present cache. The isolated native
            # process proves the selected revision before the live cache changes.
            return "\n".join(f"{OPENCODE_PACKAGE} {commit} {selector}"
                             for selector, commit, installed, _, _ in sources._opencode_locks(account, staging_env)
                             if selector in selectors and (commit, installed) == (revision, version))

        def current():
            matches = [row for row in inventory(home, directory, opencode_inventory=confirmed_opencode)
                   if row["installation_id"] == confirmation["installation_id"]]
            return matches[0] if len(matches) == 1 else None

        try:
            locks.enter_context(check_lock(directory))
            row = current()
            receipt.update(before=row, after=row)
            if row is None:
                return {**receipt, "message": "找不到唯一且仍登记的 workLog 安装。"}
            kind = row["channel"]["kind"]
            if kind == "fixed":
                return {**receipt, "message": "当前安装已固定在指定版本或 Git ref。"}
            if kind == "unknown":
                return {**receipt, "message": "无法确认当前安装的原渠道或唯一实际版本。"}
            history = history_for(row, read_histories(directory / "update-status.json"))
            last_success = history.get("last_success", {})
            latest = history.get("last_attempt", {})
            current_target = confirmed_target({**row, "status": latest.get("status"), "target": last_success.get("target")})
            if current_target is None or confirmation != current_target or last_success.get("channel") != row["channel"]:
                return {**receipt, "message": "当前安装、检查结果或已确认目标发生变化，请重新检查。"}
            component = row["component"]
            target = confirmation["target"]
            receipt["target"] = target
            if component in BUNDLE_IDS and running(component, account):
                return {**receipt, "state": "waiting_for_exit", "message": "请完全退出受影响的宿主，再重试该项。"}

            def guard():
                if current() != row:
                    raise TargetChanged("准备更新时已确认的安装发生变化，请重新检查。")
                if component in BUNDLE_IDS and running(component, account):
                    raise WaitingForExit("请完全退出受影响的宿主，再重试该项。")
                if ensure_hosts is not None:
                    ensure_hosts()

            def writer(path=None, *, expected=None):
                guard()
                if expected is not None:
                    return journal_write(path, expected=expected)
                return journal_write(path)

            journal = {"writer": writer} if journal_write is not None else {}
            inherited_lock = {"pass_fds": (lock_fd,)} if lock_fd is not None else {}

            environment = environment_for(account, directory, explicit_home=home is not None)

            def verify_candidate(candidate):
                for version in retained_contracts:
                    verify_shared_skill(version, candidate, account, environment)

            with TemporaryDirectory(prefix="worklog-update-target-") as storage:
                scratch = Path(storage).resolve()
                repository = None
                options = {}
                registry_metadata = None
                if kind == "registry":
                    registry_metadata = sources._read_registry()
                    options["registry"] = lambda: registry_metadata
                if kind == "git":
                    repository = scratch / "git"
                    repository.mkdir()
                    channel = row["channel"]
                    sources.fetch_git_ref(repository, channel["source"], channel["ref"])
                    options["git_reader"] = lambda _source, ref, paths: sources.read_git_ref(repository, ref, paths)
                fresh, = sources.query_updates([row], **options)
                if fresh["status"] == "failed":
                    return {**receipt, "state": "failed", "message": fresh["message"]}
                if confirmed_target(fresh) != confirmation:
                    return {**receipt, "message": "渠道当前发布的资产、版本或 Git 提交已经变化，请重新确认。"}
                archive = None if kind == "git" else fetch_asset(component, target, scratch)
                guard()
                if component == "cli":
                    install_skill_archive(account, archive, True, expected_version=target["version"],
                                          previous_version=row["installed_version"], before_mutation=guard,
                                          verify_candidate=verify_candidate if retained_contracts else None, **journal)
                elif component == "codex":
                    install_codex(row, target, account, scratch, environment, archive, repository, guard,
                                  **journal, **inherited_lock)
                elif component == "dsh":
                    install_dsh(row, target, directory, archive, environment, guard,
                                registry_metadata=registry_metadata, **journal, **inherited_lock)
                elif component == "opencode":
                    receipt["after"] = install_opencode(row, target, scratch, environment, repository, account, guard,
                                                          **journal)
                if component != "opencode":
                    receipt["after"] = current()
                after = receipt["after"]
                if (after is None or after["installed_version"] != target["version"]
                        or after["channel"]["kind"] != kind
                        or after["evidence"]["config_paths"] != row["evidence"]["config_paths"]
                        or after["evidence"].get("enabled") != row["evidence"].get("enabled")
                        or (kind == "registry" and after["channel"] != row["channel"])
                        or (kind == "git" and after["channel"] != row["channel"])):
                    raise InstallError("更新后的实际安装登记与已确认目标不符。")
                if component == "codex" and kind == "git":
                    after["installed_revision"] = target["revision"]
        except Unsupported as error:
            return {**receipt, "state": "unsupported", "message": str(error)}
        except WaitingForExit as error:
            return {**receipt, "state": "waiting_for_exit", "message": str(error)}
        except TargetChanged as error:
            return {**receipt, "message": str(error)}
        except ERRORS as error:
            try:
                receipt["after"] = current()
            except ERRORS:
                receipt["after"] = None
            return {**receipt, "state": "failed", "message": str(error) or "无法完成已确认的更新。"}
    return {**receipt, "state": "installed",
            "host_reload": "required" if component in BUNDLE_IDS else None}
