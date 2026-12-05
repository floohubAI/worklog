"""Confirm, apply and recover updates to locally installed workLog components."""

import argparse
from contextlib import ExitStack, contextmanager
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

import worklog_update as updates
import worklog_update_execution as execution
import worklog_update_sources as sources
from worklog_schedule import DSH_PACKAGE, CODEX_PLUGIN
from worklog_upgrade import PROJECT_READ_ERRORS, project_migration_candidates, upgrade_registered_project
from worklog_weekly import read_json, save_json


ORDER = ("cli", "codex", "opencode", "dsh")
RECEIPT = "update-transaction.json"
PROJECT_RECEIPT = "update-project-migration.json"
PREVIEW = "update-preview.json"
LOCK = "update-transaction.lock"
BACKUPS = "update-transaction-backups"
ERRORS = (*execution.ERRORS, RuntimeError)
RETRYABLE = {"waiting", "failed", "rolled_back", "recovery_required", "pending"}
RECONFIRM = "安装、渠道目标或本次更新范围已变化，请重新预览并确认。"


class Busy(Exception):
    pass


def result(state, items=(), **extra):
    return {"state": state, "items": list(items), **extra}


def scoped(path, home, *, link=False):
    path = Path(path)
    if (not path.is_absolute() or not path.is_relative_to(home) or path == home
            or ".." in path.parts or path.parent.resolve() != path.parent
            or (not link and path.resolve() != path)):
        raise execution.Unsupported(f"无法验证更新路径属于所选本机安装：{path}")
    return path


@contextmanager
def transaction_lock(directory, *, read_only=False):
    if not read_only:
        directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    flags = os.O_RDONLY if read_only else os.O_CREAT | os.O_RDWR
    try:
        fd = os.open(directory / LOCK, flags | os.O_NOFOLLOW, 0o600)
    except FileNotFoundError:
        if not read_only:
            raise
        yield None
        return
    with os.fdopen(fd, "rb") as file:
        try:
            fcntl.flock(fd, (fcntl.LOCK_SH if read_only else fcntl.LOCK_EX) | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise Busy from error
        # Closing this descriptor also leaves the lock held by an active
        # native writer inheriting it, even if the updater was interrupted.
        yield file.fileno()


def stamp(path, home, *, link=False):
    path = scoped(path, home, link=link)
    return execution.tree_stamp(path, leaf_link=link)


def dsh_versions(watch):
    return sorted(watch.glob(DSH_PACKAGE + "@*"))


def scope_for(row, target, home, cache):
    component = row["component"]
    evidence = row["evidence"]
    configs = [Path(name) for name in evidence["config_paths"]]
    writable, observed, links, watch = [], [], [], None
    registry_config = None
    if component == "cli":
        skill = home / ".agents/skills/worklog"
        if Path(evidence["installed_path"]) != skill or skill not in configs or not skill.is_dir():
            raise execution.Unsupported("无法验证共同 CLI／Skill 的实际安装位置。")
        if os.path.lexists(skill.parent / ".worklog-install-previous"):
            raise execution.Unsupported("检测到尚未恢复的 CLI／Skill 安装备份。")
        writable = [skill]
    elif component == "codex":
        [config] = configs
        plugin = evidence["plugin_id"]
        if config.name != "config.toml" or not CODEX_PLUGIN.fullmatch(plugin):
            raise execution.Unsupported("无法验证 Codex 的实际插件登记。")
        profile = config.parent
        active = sources._codex_cache_root(config, plugin)
        prior_version = row["installed_version"].removeprefix("gui-codex-v")
        next_version = target["version"].removeprefix("gui-codex-v")
        writable = [config, active / prior_version, active / next_version, active / "local",
                    profile / "plugins/installed_plugins.json"]
        if row["channel"]["kind"] == "git":
            market = profile / ".tmp/marketplaces" / execution.MARKET
            if Path(evidence["installed_path"]) != market / "worklog-panel":
                raise execution.Unsupported("找不到已登记的 workLog Marketplace checkout。")
            writable.append(market)
        else:
            installed = Path(evidence["installed_path"])
            release_root = profile / "worklog/codex/releases"
            if installed.parent.parent != release_root or installed.name != "worklog-panel":
                raise execution.Unsupported("找不到已登记的 workLog 本地发布目录。")
            observed.append(installed)
            writable.append(profile / "worklog/codex" / sources.CODEX_CATALOG)
    elif component == "opencode":
        [lock] = evidence["lock_paths"]
        [installed] = evidence["installed_paths"]
        folder = Path(lock).parent
        root = cache / "opencode/npm"
        if (folder.parent.parent != root or not folder.parent.name.startswith("git-")
                or Path(installed) != folder / "node_modules" / sources.OPENCODE_PACKAGE):
            raise execution.Unsupported("无法验证 OpenCode 的原缓存范围。")
        selectors = [execution.opencode_registration(config, row["channel"]) for config in configs]
        if any(len(items) != 1 for items in selectors) or len(set().union(*selectors)) != 1:
            raise execution.Unsupported("无法绑定同一个 OpenCode Git selector。")
        observed = [*configs, folder]
        selector = next(iter(selectors[0]))
        cached = [Path(lock).parent for name, revision, version, lock, _ in
                  sources._opencode_locks(home, {"XDG_CACHE_HOME": str(cache)})
                  if (name, revision, version) == (selector, target["revision"], target["version"])]
        if len(cached) > 1:
            raise execution.Unsupported("找不到唯一的 OpenCode 目标缓存。")
        observed.extend(cached)
    elif component == "dsh":
        [config] = set(path.resolve(strict=True) for path in configs)
        if config.parts[-3:] != ("profiles", "desktop", "package.json"):
            raise execution.Unsupported("找不到已登记的 DSH desktop 配置。")
        profile = config.parent
        modules = profile / "node_modules"
        package = modules / DSH_PACKAGE
        watch = modules / ".pnpm"
        scoped(watch, home)
        saved = Path(evidence["installed_path"])
        permitted = {version / "node_modules" / DSH_PACKAGE for version in dsh_versions(watch)}
        if package.resolve() != saved or saved not in ({package} | permitted):
            raise execution.Unsupported("无法验证 DSH 插件链接对应的实装版本目录。")
        if row["channel"]["kind"] == "registry":
            execution.dsh_registry_baseline(profile, row["channel"]["selector"], row["installed_version"])
            destination = modules / execution.dsh_registry_link(target["version"]).parents[1]
            if os.path.lexists(destination):
                raise execution.Unsupported("DSH 已有目标版本的缓存目录，请先核对其来源。")
            if not sources._metadata(modules / ".modules.yaml"):
                raise execution.Unsupported("无法识别此 DSH 配置的 pnpm 模块布局。")
            writable = [*(profile / name for name in execution.DSH_LOCKS), package, destination]
            observed = [config, modules / ".modules.yaml", saved.parents[1]]
            watch = None
            registry_config = str(config)
        else:
            settings = sources._metadata(config)
            if any(set(sources._object(settings.get(key))) - {DSH_PACKAGE}
                   for key in ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies")):
                raise execution.Unsupported("该 DSH profile 还有其他依赖，无法验证原生命令只修改 workLog。")
            writable = [config, profile / "pnpm-lock.yaml", profile / "package-lock.json",
                        modules / ".pnpm-workspace-state-v1.json", modules / ".modules.yaml",
                        watch / "lock.yaml", package, *dsh_versions(watch)]
            if not package.is_symlink():
                writable.append(modules / ".ignored" / DSH_PACKAGE)
        links.append(package)
    if component != "cli" and any(not config.is_file() for config in configs):
        raise execution.Unsupported("无法验证已登记的配置文件。")
    scope = {
        "writable": {str(path): stamp(path, home, link=path in links) for path in sorted(set(writable))},
        "observed": {str(path): stamp(path, home) for path in sorted(set(observed))},
        "links": list(map(str, links)),
        "watch": str(watch) if watch is not None else None,
    }
    if registry_config is not None:
        scope["registry_config"] = registry_config
    return scope


def retained_consumers(rows, approved, home):
    consumers = {}
    for row in rows:
        if row["installation_id"] in approved or row["component"] not in ("codex", "opencode"):
            continue
        evidence = row["evidence"]
        if row["component"] == "codex":
            [config] = evidence["config_paths"]
            paths = [folder / "runtime/panel_assets.py"
                     for folder, version in sources._codex_cached(Path(config), evidence["plugin_id"])
                     if "gui-codex-v" + version == row["installed_version"]]
            kind = "Codex"
            parse = lambda entry: execution.resource_version(entry, r"^CONTRACT_VERSION = ([0-9]+)\s*$")
        elif evidence.get("installed") is False:
            continue
        else:
            roots = evidence.get("installed_paths", [evidence.get("installed_path")])
            paths = [Path(root) / "gui-experimental.cjs" for root in roots if root]
            kind = "OpenCode"
            parse = execution.opencode_resource_version
        if not paths:
            raise execution.Unsupported(f"无法核对保留的 {kind} 插件使用的公共 Skill 资源。")
        for path in paths:
            current = stamp(path, home)
            consumers[str(path)] = {"stamp": current, "version": parse(path)}
    return consumers


def transaction_inventory(home, directory, *, scope=True):
    rows = updates.status(home=home)["installations"]
    cache = Path(execution.environment_for(home, directory, explicit_home=True)["XDG_CACHE_HOME"]).expanduser()
    approved, manual = {}, []
    for row in sorted(rows, key=lambda row: (ORDER.index(row["component"]), row["installation_id"])):
        target = row.get("target") or {}
        item = {
            "installation_id": row["installation_id"], "component": row["component"],
            "installed_version": row["installed_version"], "target_version": target.get("version"),
            "channel": row["channel"], "state": "manual", "message": None, "host_reload": None,
            "retryable": False, "installation_path": next(iter(row["evidence"]["config_paths"]), None),
        }
        confirmation = updates.confirmed_target(row)
        if row["status"] in ("locked", "manual") or row["channel"]["kind"] in ("fixed", "unknown"):
            item["message"] = row["message"] or "当前安装渠道需要手动核对。"
        elif row["status"] != "update_available":
            continue
        elif confirmation is None:
            item["message"] = "目标缺少可验证的发布资产校验值。"
        elif not scope:
            continue
        else:
            try:
                paths = scope_for(row, target, home, cache)
            except ERRORS as error:
                item["message"] = str(error) or "无法验证安装范围，请手动处理。"
            else:
                key = item["installation_id"]
                approved[key] = {"confirmation": confirmation, "scope": paths,
                                 "item": {**item, "state": "planned"}}
                continue
        manual.append(item)
    for key, entry in tuple(approved.items()):
        if entry["item"]["component"] != "cli":
            continue
        try:
            consumers = retained_consumers(rows, approved, home)
        except ERRORS as error:
            approved.pop(key)
            manual.append({**entry["item"], "state": "manual", "message": str(error)})
        else:
            entry["consumers"] = consumers
            entry["scope"]["observed"].update({path: detail["stamp"] for path, detail in consumers.items()})
    return approved, manual


def groups(approved):
    shared = [key for key, entry in approved.items() if entry["item"]["component"] != "dsh"]
    grouped = [shared] if any(key.startswith("cli:") for key in shared) else [[key] for key in shared]
    return grouped + [[key] for key in approved if key.startswith("dsh:")]


def wait_for_hosts(items, home):
    active = sorted({item["component"] for item in items
                     if item["component"] in execution.BUNDLE_IDS and execution.running(item["component"], home)})
    if active:
        names = {"codex": "Codex", "opencode": "OpenCode", "dsh": "DeepSeek Harness"}
        raise execution.WaitingForExit("请完全退出 " + "、".join(names[component] for component in active) + "，再重试。")


def save_receipt(directory, record):
    save_json(directory / RECEIPT, record)


def read_record(path):
    record = read_json(path, None)
    if record is not None and (not isinstance(record, dict) or record.get("schema") != 1):
        raise ValueError("本机更新记录无法识别。请保留现有更新记录和备份。")
    return record


def set_item(record, key, state, message=None, *, host_reload=None):
    item = record["items"][key]
    item.update(state=state, message=message, host_reload=host_reload, retryable=state in RETRYABLE)


def public_receipt(record, *, working=False):
    if record is None:
        return result("working" if working else "idle")
    active = record["active"]
    unfinished = set(active["changed"]) if active else set()
    if active and active["inflight"]:
        unfinished.add(active["inflight"]["key"])
    if active:
        unfinished.update(entry["key"] for entry in active["written"].values())
    items = []
    for group in record["groups"]:
        for key in group:
            item = dict(record["items"][key])
            if working and active is not None and key in active["group"]:
                item.update(state="planned", retryable=False, host_reload=None, message="正在处理这一组更新。")
            elif not working and key in unfinished:
                item.update(state="recovery_required", retryable=True, host_reload=None,
                            message=active.get("message") or "更新中断。请重试以恢复之前的安装。")
            elif not working and item["state"] == "planned":
                item.update(state="pending", retryable=True, message="上次更新尚未处理该项。")
            if (active is not None and key not in (unfinished or set(active["group"]))) or (
                active is None and record.get("reconfirm")
            ):
                item["retryable"] = False
            if item["retryable"]:
                item["retry_installation_ids"] = group
            items.append(item)
    states = {item["state"] for item in items}
    if working:
        state = "working"
    elif active is not None:
        state = "waiting" if active.get("waiting") else "partial"
    elif record.get("reconfirm") or "confirmation_required" in states:
        state = "confirmation_required"
    elif states <= {"installed"}:
        state = "complete"
    elif states <= {"waiting"}:
        state = "waiting"
    else:
        state = "partial"
    extra = {"message": RECONFIRM} if record.get("reconfirm") else {}
    return result(state, [*items, *record["manual"]], plan_id=record["plan_id"], **extra)


def status(home, directory):
    try:
        with transaction_lock(directory, read_only=True):
            record = read_record(directory / RECEIPT)
    except Busy:
        return public_receipt(read_record(directory / RECEIPT), working=True)
    if record is not None:
        return public_receipt(record)
    _, manual = transaction_inventory(home, directory, scope=False)
    return result("idle", manual)


def preview(home, directory):
    record = read_record(directory / RECEIPT)
    if record is not None and record["active"] is not None:
        return public_receipt(record)
    approved, manual = transaction_inventory(home, directory)
    if not approved:
        (directory / PREVIEW).unlink(missing_ok=True)
        return result("no_updates", manual)
    plan_id = uuid4().hex
    grouped = groups(approved)
    plan = {"schema": 1, "plan_id": plan_id, "approved": approved, "groups": grouped, "manual": manual}
    save_json(directory / PREVIEW, plan)
    items = []
    for group in grouped:
        selected = [approved[key]["item"] for key in group]
        try:
            wait_for_hosts(selected, home)
        except execution.WaitingForExit as error:
            selected = [{**item, "message": str(error)} for item in selected]
        items.extend(selected)
    return result("ready", [*items, *manual], plan_id=plan_id)


def backup_path(directory, active):
    identity = active["backup_id"]
    if not re.fullmatch(r"[0-9a-f]{32}", identity):
        raise ValueError("本机备份标识无法识别。")
    return directory / BACKUPS / identity


def copy_entry(source, destination):
    if source.is_dir() and not source.is_symlink():
        shutil.copytree(source, destination, symlinks=True)
    else:
        shutil.copy2(source, destination, follow_symlinks=False)


def add_backup(directory, active, name, expected, home, *, link=False):
    path = scoped(name, home, link=link)
    if name in active["entries"]:
        return
    if stamp(path, home, link=link) != expected:
        raise execution.TargetChanged("准备备份时安装范围发生变化，请重新预览。")
    copy = str(len(active["entries"]))
    if expected is not None:
        saved = backup_path(directory, active) / copy
        copy_entry(path, saved)
        if stamp(saved, home, link=link) != expected:
            raise execution.TargetChanged("核对安装备份时发现源文件发生变化。")
    active["entries"][name] = {"stamp": expected, "copy": copy, "link": link}


def begin_group(record, group, home, directory):
    active = {"group": group, "backup_id": uuid4().hex, "entries": {},
              "written": {}, "inflight": None, "changed": []}
    backup = backup_path(directory, active)
    scoped(backup, home)
    backup.parent.mkdir(exist_ok=True, mode=0o700)
    backup.mkdir(mode=0o700)
    record["active"] = active
    save_receipt(directory, record)
    try:
        for key in group:
            scope = record["approved"][key]["scope"]
            for name, expected in scope["writable"].items():
                add_backup(directory, active, name, expected, home, link=name in scope["links"])
    except ERRORS:
        finish_group(record, directory)
        raise
    save_receipt(directory, record)


def other_config(path, component, channel):
    if component == "dsh":
        document = json.loads(path.read_text(encoding="utf-8"))
        document["dependencies"].pop(DSH_PACKAGE, None)
        data = json.dumps(document, sort_keys=True).encode()
    else:
        text = path.read_text(encoding="utf-8")
        market = execution.MARKET + ("-local" if channel["kind"] == "release" else "")
        own = {f"[marketplaces.{market}]", f"[plugins.worklog-codex@{market}]"}
        parts = re.split(r"(?m)^[ \t]*(\[[^\r\n]+?\])[ \t]*(?:#[^\r\n]*)?$", text)
        data = (parts[0] + "".join(header + body for header, body in zip(parts[1::2], parts[2::2])
                                  if header.replace('"', "").replace("'", "") not in own)).encode()
    return sha256(data).hexdigest()


@contextmanager
def record_write(record, key, path, home, directory, *, expected=None):
    active = record["active"]
    approved = record["approved"][key]
    paths = approved["scope"]
    observations = {**paths["writable"], **paths["observed"]}
    observations.update({name: entry["stamp"] for name, entry in active["written"].items()
                         if name in observations or entry["key"] == key})
    if any(stamp(name, home, link=name in paths["links"]) != expected for name, expected in observations.items()):
        raise execution.TargetChanged("即将写入的安装配置已经变化，请重新预览。")
    confirmation = approved["confirmation"]
    component = approved["item"]["component"]
    registry_config = paths.get("registry_config")
    config = scoped(registry_config, home) if registry_config else Path(confirmation["config_paths"][0]).resolve()
    watch = Path(paths["watch"]) if paths["watch"] is not None and path is None else None
    if watch is not None:
        watch = scoped(watch, home)
        versions = {str(version) for version in dsh_versions(watch)}
        if versions != {name for name, value in paths["writable"].items()
                        if Path(name).parent == watch and Path(name).name.startswith(DSH_PACKAGE + "@")
                        and value is not None}:
            raise execution.TargetChanged("DSH 已登记的版本目录发生变化，请重新预览。")
    if path is not None:
        path = scoped(path, home)
        if component == "codex":
            valid = (path.parent == config.parent / "worklog/codex/releases"
                     and sources.LEGACY_CODEX_ROOT.fullmatch(path.name)
                     and path.name.startswith(confirmation["target"]["version"] + "-"))
        elif component == "dsh":
            valid = path == execution.dsh_saved_archive(directory, confirmation["target"])
        else:
            cache = Path(execution.environment_for(home, directory, explicit_home=True)["XDG_CACHE_HOME"]).expanduser()
            valid = path.parent.parent == cache / "opencode/npm" and path.parent.name.startswith("git-")
            if os.path.lexists(path):
                raise execution.TargetChanged("OpenCode 目标缓存已出现，请重新预览。")
        if not valid:
            raise execution.Unsupported(f"原生命令的目标超出已核对的更新范围：{path}")
        add_backup(directory, active, str(path), stamp(path, home), home)
    names = [str(path)] if path is not None else list(paths["writable"])
    config_before = (other_config(config, component, confirmation["channel"])
                     if component in ("codex", "dsh") and str(config) in names else None)
    before = {name: observations.get(name, active["entries"][name]["stamp"]) for name in names}
    if expected is not None:
        expected = {str(name): digest for name, digest in expected.items()}
        if (component != "dsh" or confirmation["channel"]["kind"] != "registry" or path is not None
                or expected.keys() != before.keys()):
            raise execution.Unsupported("事先核验的 DSH 配置切换范围与记录不符。")
    active["inflight"] = {"key": key, "before": before, "watch": str(watch) if watch is not None else None}
    if expected is not None:
        active["inflight"]["expected_after"] = expected
    save_receipt(directory, record)
    if (any(stamp(name, home, link=name in paths["links"]) != expected
            for name, expected in {**observations, **before}.items())
            or (watch is not None and {str(version) for version in dsh_versions(watch)} != versions)):
        active["inflight"] = None
        save_receipt(directory, record)
        raise execution.TargetChanged("原生命令开始前安装范围发生变化，请重新预览。")
    yield
    if expected is not None:
        observed_after = {name: stamp(name, home, link=name in paths["links"]) for name in names}
        if observed_after != expected:
            raise execution.InstallError("原子切换后的 DSH 文件与已核验的暂存文件不符。")
    if config_before is not None and other_config(config, component, confirmation["channel"]) != config_before:
        raise execution.InstallError(f"原生命令执行时出现未核对的配置改动：{config}")
    if watch is not None:
        target = confirmation["target"]
        package = config.parent / "node_modules" / DSH_PACKAGE
        ignored = package.parent / ".ignored" / DSH_PACKAGE
        if str(ignored) in before:
            displaced = stamp(ignored, home)
            if displaced not in (before[str(ignored)], before[str(package)]):
                raise execution.InstallError(f"无法确认 DSH 移到备用目录的文件归属：{ignored}")
        installed = package.resolve(strict=True)
        if installed != package:
            folder = scoped(installed.parents[1], home)
            asset = directory / "update-assets" / target["sha256"] / target["asset_url"].rsplit("/", 1)[-1]
            if (folder.parent != watch or not folder.name.startswith(DSH_PACKAGE + "@")
                    or installed != folder / "node_modules" / DSH_PACKAGE
                    or not sources._match_dsh_archive(installed, asset, target["sha256"])):
                raise execution.InstallError(f"无法确认 DSH 原生命令写入的新版本目录：{installed}")
            if str(folder) not in before:
                if str(folder) in versions:
                    raise execution.InstallError(f"无法确认已有 DSH 版本目录的归属：{folder}")
                active["entries"][str(folder)] = {"stamp": None, "copy": None, "link": False}
                before[str(folder)] = None
    changed = False
    for name, expected in before.items():
        own = stamp(name, home, link=name in paths["links"])
        if own != expected:
            active["written"][name] = {"stamp": own, "key": key}
            changed = True
    if changed and (path is None or component == "opencode") and key not in active["changed"]:
        active["changed"].append(key)
    active["inflight"] = None
    save_receipt(directory, record)


def recovery_entry(name, entry, written, backup, home):
    path = scoped(name, home, link=entry["link"])
    expected = entry["stamp"]
    current = stamp(path, home, link=entry["link"])
    if current == expected:
        return None
    if current != written["stamp"]:
        raise ValueError(f"更新后的文件已被另外修改，请核对当前文件和备份：{path}")
    if expected is not None:
        saved = backup / entry["copy"]
        if saved.parent != backup or stamp(saved, home, link=entry["link"]) != expected:
            raise ValueError(f"备份文件校验失败：{saved}")
    return path


def restore_entry(name, entry, written, backup, home, ensure_hosts):
    ensure_hosts()
    path = recovery_entry(name, entry, written, backup, home)
    if path is None:
        return
    expected = entry["stamp"]
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".worklog-recovery-", dir=path.parent) as temporary:
        replacement = Path(temporary) / "entry"
        if expected is None:
            ensure_hosts()
            if recovery_entry(name, entry, written, backup, home) is None:
                return
            path.rename(replacement)
        else:
            copy_entry(backup / entry["copy"], replacement)
            if stamp(replacement, home, link=entry["link"]) != expected:
                raise ValueError(f"恢复副本校验失败：{name}")
            ensure_hosts()
            if recovery_entry(name, entry, written, backup, home) is None:
                return
            if os.path.lexists(path):
                execution.exchange_paths(path, replacement)
            else:
                replacement.rename(path)
    if stamp(path, home, link=entry["link"]) != expected:
        raise ValueError(f"恢复结果与备份不一致：{path}")


def finish_group(record, directory):
    backup = backup_path(directory, record["active"])
    record["active"] = None
    save_receipt(directory, record)
    shutil.rmtree(backup, ignore_errors=True)


def restore_group(record, home, directory):
    active = record["active"]

    def ensure_hosts():
        wait_for_hosts([record["items"][key] for key in active["group"]], home)

    try:
        if active["written"] or active["inflight"]:
            with ExitStack() as locks:
                locks.enter_context(updates.check_lock(directory))
                ensure_hosts()
                for key in active["group"]:
                    scope = record["approved"][key]["scope"]
                    if registry_config := scope.get("registry_config"):
                        config = scoped(registry_config, home)
                        for name, expected in scope["observed"].items():
                            if stamp(name, home) != expected:
                                raise ValueError(f"DSH 配置或外部文件已另外修改，请核对后恢复：{name}")
                        environment = execution.environment_for(home, directory, explicit_home=True)
                        command, environment = execution.dsh_command_for(config, environment)
                        locks.enter_context(execution.dsh_profile_lock(config, command, environment))
                restore_installations(record, active, home, directory, ensure_hosts)
    except ERRORS as error:
        active["waiting"] = isinstance(error, execution.WaitingForExit)
        active["message"] = (str(error) if active["waiting"] else
                             f"恢复失败，已保留当前文件及备份 {backup_path(directory, active)}。{error}")
        save_receipt(directory, record)
        return False
    failure = active.get("failure")
    for key in active["group"]:
        record["completed"].pop(key, None)
        if failure is not None and key == failure["key"]:
            set_item(record, key, failure["state"], failure["message"])
        elif key in active["changed"]:
            set_item(record, key, "rolled_back", "已恢复更新前的配套版本。")
        else:
            set_item(record, key, "pending", "该安装尚未更新，可以重试。")
    finish_group(record, directory)
    return True


def restore_installations(record, active, home, directory, ensure_hosts):
    ensure_hosts()
    backup = backup_path(directory, active)
    scoped(backup, home)
    inflight = active["inflight"]
    if inflight is not None:
        before = inflight["before"]
        current = {name: stamp(name, home, link=active["entries"][name]["link"]) for name in before}
        if current != before:
            if current != inflight.get("expected_after"):
                changed = ", ".join(name for name in before if before[name] != current[name])
                raise ValueError(f"原生命令中断或未确认完成，无法确认该改动归属：{changed}")
            key = inflight["key"]
            active["written"].update({name: {"stamp": digest, "key": key}
                                      for name, digest in current.items() if digest != before[name]})
            if key not in active["changed"]:
                active["changed"].append(key)
            active["inflight"] = None
            save_receipt(directory, record)
        if inflight["watch"] is not None:
            watch = scoped(inflight["watch"], home)
            old = {name for name, value in inflight["before"].items()
                   if Path(name).parent == watch and Path(name).name.startswith(DSH_PACKAGE + "@")
                   and value is not None}
            if {str(path) for path in dsh_versions(watch)} != old:
                raise ValueError(f"原生命令中断或未确认完成，无法确认 DSH 版本目录的归属：{watch}")
    for name, written in active["written"].items():
        recovery_entry(name, active["entries"][name], written, backup, home)
    for name, written in reversed(list(active["written"].items())):
        restore_entry(name, active["entries"][name], written, backup, home, ensure_hosts)
    installed = {row["installation_id"]: row for row in updates.status(home=home)["installations"]}
    for key in active["changed"]:
        approved = record["approved"][key]
        row = installed.get(key)
        if row is None or row["fingerprint"] != approved["confirmation"]["fingerprint"]:
            raise ValueError("未能核对已恢复的安装登记及版本。")
        for name, expected in approved["scope"]["observed"].items():
            if stamp(name, home) != expected:
                raise ValueError(f"未能核对更新前的配置或缓存：{name}")


def revalidate(record, home, directory):
    current, _ = transaction_inventory(home, directory)
    expected = {key: approval for key, approval in record["approved"].items()
                if record["items"][key]["state"] != "installed"}
    for key, proof in record["completed"].items():
        entry = current.get(key)
        prior = record["approved"][key]
        if entry is None or entry["confirmation"] != prior["confirmation"]:
            continue
        # Until a verified OpenCode cache is loaded, its native inventory
        # can still name the old release. Preserve the one completed write.
        expected_scope = prior["scope"]
        actual = entry["scope"]
        observed = {path: value for path, value in actual["observed"].items()
                    if path not in proof or path in expected_scope["observed"]}
        if {**actual, "observed": observed} == expected_scope:
            try:
                if all(stamp(path, home) == value for path, value in proof.items()):
                    current.pop(key)
            except ERRORS:
                pass
    return current == expected


def require_confirmation(record, directory):
    record["reconfirm"] = True
    save_receipt(directory, record)
    return public_receipt(record)


def run_group(record, group, home, directory, fd):
    def ensure_hosts():
        wait_for_hosts([record["items"][key] for key in group], home)

    try:
        ensure_hosts()
        for key in group:
            set_item(record, key, "pending", "该安装尚未更新。")
        begin_group(record, group, home, directory)
    except execution.WaitingForExit as error:
        for key in group:
            set_item(record, key, "waiting", str(error))
        save_receipt(directory, record)
        return True
    except execution.TargetChanged:
        require_confirmation(record, directory)
        return False
    except ERRORS as error:
        for key in group:
            set_item(record, key, "failed", str(error))
        save_receipt(directory, record)
        return True

    active = record["active"]
    for key in group:
        approved = record["approved"][key]
        receipt = execution.execute(
            approved["confirmation"], home=home, ensure_hosts=ensure_hosts, lock_fd=fd,
            journal_write=lambda path, **kwargs: record_write(record, key, path, home, directory, **kwargs),
            retained_contracts=sorted({item["version"] for item in approved.get("consumers", {}).values()}),
        )
        if receipt["state"] == "installed":
            host = approved["item"]["component"] if receipt["host_reload"] else None
            if host == "opencode":
                try:
                    [lock] = receipt["after"]["evidence"]["lock_paths"]
                    path = str(Path(lock).parent)
                    cache = stamp(path, home)
                    if cache is None:
                        raise ValueError("写入后找不到已核验的 OpenCode 目标缓存。")
                    record["completed"][key] = {path: cache}
                except ERRORS as error:
                    receipt = {"state": "failed", "message": str(error), "host_reload": None}
        if receipt["state"] == "installed":
            set_item(record, key, "installed", "已核验目标版本写入。" if host else "已核验目标版本。", host_reload=host)
            save_receipt(directory, record)
            continue
        state = {"target_changed": "confirmation_required", "waiting_for_exit": "waiting"}.get(receipt["state"], "failed")
        if state == "confirmation_required":
            record["reconfirm"] = True
        active["failure"] = {"key": key, "state": state, "message": receipt["message"]}
        save_receipt(directory, record)
        if not restore_group(record, home, directory):
            return False
        return state != "confirmation_required"
    finish_group(record, directory)
    return True


def apply(plan_id, home, directory, fd):
    previous = read_record(directory / RECEIPT)
    if previous is not None and previous["active"] is not None:
        return public_receipt(previous)
    plan = read_record(directory / PREVIEW)
    if (plan is None or plan["plan_id"] != plan_id or (previous and previous["plan_id"] == plan_id)):
        return result("confirmation_required", message=RECONFIRM)
    record = {**plan, "active": None, "completed": {},
              "items": {key: dict(entry["item"]) for key, entry in plan["approved"].items()}}
    if not revalidate(record, home, directory):
        (directory / PREVIEW).unlink(missing_ok=True)
        return result("confirmation_required", message=RECONFIRM)
    save_receipt(directory, record)
    (directory / PREVIEW).unlink(missing_ok=True)
    for group in record["groups"]:
        if not revalidate(record, home, directory):
            return require_confirmation(record, directory)
        if not run_group(record, group, home, directory, fd):
            break
    return public_receipt(record)


def retry(plan_id, key, home, directory, fd):
    record = read_record(directory / RECEIPT)
    if (record is None or record["plan_id"] != plan_id or key not in record["items"]):
        return result("confirmation_required", message=RECONFIRM)
    if record["active"] is not None:
        if key not in record["active"]["group"] or not restore_group(record, home, directory):
            return public_receipt(record)
    item = record["items"][key]
    if record.get("reconfirm") or item["state"] not in RETRYABLE | {"planned"}:
        return public_receipt(record)
    if not revalidate(record, home, directory):
        return require_confirmation(record, directory)
    group = next(group for group in record["groups"] if key in group)
    run_group(record, group, home, directory, fd)
    return public_receipt(record)


def project_status(home, directory):
    response = project_migration_candidates(home)
    try:
        receipt = read_json(directory / PROJECT_RECEIPT, None)
        if receipt is not None and (
            not isinstance(receipt, dict) or receipt.get("state") not in ("upgraded", "failed")
            or not all(isinstance(receipt.get(key), str) for key in ("project_name", "message", "backup_path"))
        ):
            raise ValueError("Invalid project migration receipt.")
        response["last_migration"] = receipt
    except (OSError, ValueError):
        response["message"] = (response.get("message", "") + " 无法读取上次升级回执。").strip()
    return response


def migrate_project(home, directory, args):
    record = read_record(directory / RECEIPT)
    if record is not None and record["active"] is not None:
        return {"state": "busy", "message": "请先完成或恢复中断的软件更新，再升级项目数据库。"}
    response = upgrade_registered_project(home, args.project_path, args.project_id,
                                          args.data_generation, args.schema_version, args.target_schema)
    if response.get("backup_path"):
        try:
            save_json(directory / PROJECT_RECEIPT, response)
        except OSError:
            response["message"] += " 无法保存升级回执，请记下备份路径。"
    return response


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("status", "preview", "apply", "retry", "project-status", "project-upgrade"):
        commands.add_parser(name).add_argument("--home", type=Path, required=True)
    commands.choices["apply"].add_argument("--plan", required=True)
    commands.choices["retry"].add_argument("--plan", required=True)
    commands.choices["retry"].add_argument("--installation-id", required=True)
    project = commands.choices["project-upgrade"]
    project.add_argument("--project-path", required=True)
    project.add_argument("--project-id", required=True)
    project.add_argument("--data-generation", required=True)
    project.add_argument("--schema-version", type=int, required=True)
    project.add_argument("--target-schema", type=int, required=True)
    args = parser.parse_args(argv)
    try:
        home = args.home.expanduser().resolve(strict=True)
        directory = scoped(updates.update_directory(home), home)
        if args.command == "status":
            response = status(home, directory)
        elif args.command == "project-status":
            response = project_status(home, directory)
        else:
            with transaction_lock(directory) as fd:
                if args.command == "preview":
                    response = preview(home, directory)
                elif args.command == "apply":
                    response = apply(args.plan, home, directory, fd)
                elif args.command == "project-upgrade":
                    response = migrate_project(home, directory, args)
                else:
                    response = retry(args.plan, args.installation_id, home, directory, fd)
    except Busy:
        response = result("busy", message="另一个 workLog 更新操作正在执行。")
    except (*ERRORS, *PROJECT_READ_ERRORS) as error:
        response = result("unavailable", message=str(error) or "无法读取或执行本机更新。")
    print(json.dumps(response, ensure_ascii=False))
    return int(response["state"] == "unavailable")


if __name__ == "__main__":
    sys.exit(main())
