#!/usr/bin/env python3
"""Build a fixed workLog delivery from a clean Git commit."""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from zipapp import create_archive

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gui.codex.build_local import assembled_payload, write_full_package, write_marketplace
from gui.opencode.build import GUI_ENTRY, build_bundle as build_opencode, gui_identity
from gui.shared.panel_assets import RUNTIME_BATCH
from plugins.dsh.build import build_bundle as build_dsh
from scripts.package_skill import build_package
from worklog_install_manifest import (
    CHANNELS, COMMIT, COMPONENTS, archive_files, check_files, digest, digests, json_bytes, read_manifest, tree_files,
)
from worklog_release import VERSION_NUMBER


PROFILES = ("release", "local-test")
CODEX_REQUIREMENTS = {"minimum": "26.1120.50957"}
OPENCODE_REQUIREMENTS = {"minimum": "2.4.2"}
INSTALLER_MODULES = (
    "worklog_host_config.py", "worklog_install_manifest.py", "worklog_store.py", "worklog_update_guard.py",
    "gui/codex/install.py", "gui/codex/marketplace_launcher.py", "gui/agy/install.py",
)


def git(root, *args):
    environment = {
        "PATH": os.environ["PATH"], "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_AUTHOR_DATE": "2000-01-01T00:00:00Z", "GIT_COMMITTER_DATE": "2000-01-01T00:00:00Z",
    }
    return subprocess.check_output(
        ["git", "-c", "core.hooksPath=" + os.devnull, "-C", root, *args],
        env=environment, text=True, timeout=30,
    ).strip()


def valid_versions(batch, revision, product, versions):
    if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}", batch)
            or not COMMIT.fullmatch(revision) or not re.fullmatch("v" + VERSION_NUMBER, product)
            or set(versions) != set(COMPONENTS)):
        raise ValueError("交付批次、产品版本、Git 提交或组件列表无效。")
    for name, value in versions.items():
        if not re.fullmatch(("v" if name == "skill" else "") + VERSION_NUMBER, value):
            raise ValueError(f"{name} 的版本无效。")


def profile_options(profile, overrides):
    if profile not in PROFILES:
        raise ValueError(f"未知打包配置 {profile}。")
    options = json.loads((ROOT / "scripts/delivery" / f"{profile}.json").read_bytes())
    if set(options) != set(COMPONENTS):
        raise ValueError("打包配置缺少组件声明。")
    for name, entry in options.items():
        if name in overrides:
            entry.update(overrides[name])
        if (entry.keys() - {"channel", "source", "bundle_skill", "registry"}
                or entry["channel"] not in CHANNELS[name]
                or entry["bundle_skill"] is not (name == "dsh")):
            raise ValueError(f"{name} 的渠道、配置或 bundle_skill 无效。")
    if overrides.keys() - options.keys():
        raise ValueError("指定了未知组件的打包覆盖项。")
    return options


def seal(repository, folder, name):
    git(repository, "init", "-q", "-b", "candidate")
    git(repository, "add", folder)
    git(repository, "-c", "user.name=workLog", "-c", "user.email=delivery@example.invalid",
        "commit", "-qm", f"Frozen {name} delivery")
    return git(repository, "rev-parse", "HEAD")


def https_source(source):
    url = urlsplit(source)
    return url.scheme == "https" and bool(url.hostname) and not (url.username or url.password or url.fragment)


def check_source(channel, source, path, version, metadata, options):
    if channel == "npm":
        valid = source == f"worklog-dsh@{version}" and https_source(options.get("registry", ""))
    elif channel == "git":
        origin, _, ref = source.partition("#")
        valid = (origin.startswith("git+") and https_source(origin[4:])
                 and ref == f"{metadata['revision']}::path:gui/opencode")
    elif channel == "marketplace":
        valid = https_source(source)
    elif channel == "local-git":
        valid = source == metadata["sourcePath"]
    elif channel == "agy-zip":
        valid = source == f"standalone/agy/{path.name}" or https_source(source)
    elif channel in ("local-marketplace", "local-tgz"):
        valid = source == path.name
    else:
        valid = source == path.name or https_source(source)
    if not valid:
        raise ValueError(f"{channel} 渠道的来源或固定版本无效：{source}。")


def component(path, files, version, code_revision, compatibility, options, product, **metadata):
    archive = {"sha256": digest(path.read_bytes())} if path.is_file() else {
        "treeSha256": digest(json_bytes(digests(tree_files(path)))),
    }
    source = options["source"].format(productVersion=product, path=path.name, version=version, **metadata)
    check_source(options["channel"], source, path, version, metadata, options)
    return {
        **options, **archive, **metadata,
        "source": source, "path": path.name, "version": version,
        "sourceCommit": code_revision, "files": digests(files), "compatibility": compatibility,
    }


def dsh_supported(package_json):
    versions = [version.strip() for version in package_json["engines"]["dsh"].split("||")]
    if not versions or not all(
        re.fullmatch(VERSION_NUMBER + r"(?:-[A-Za-z0-9]+(?:\.[A-Za-z0-9]+)*)?", version) for version in versions
    ):
        raise ValueError("DSH 插件须声明其明确支持的宿主版本。")
    return {"versions": versions}


def codex_delivery(output, public, version, skill_version, options, product, code_revision):
    archive_root, payload = assembled_payload(
        output, candidate_version=version, candidate_cli_version=skill_version,
        skill_zip=public, bundle_skill=False,
    )
    market = write_marketplace(output, payload)
    archive = write_full_package(output, archive_root, payload)
    marketplace_files = tree_files(market)
    prefix = "worklog-panel/"
    files = {key.removeprefix(prefix): body for key, body in marketplace_files.items() if key.startswith(prefix)}
    archive_files_map = archive_files(archive, prefix=f"{archive_root}/")
    for name, body in marketplace_files.items():
        if archive_files_map.get(name) != body:
            raise ValueError(f"Codex Marketplace 与 ZIP 的插件文件不一致：{name}。")
    if "worklog-skill.zip" in files or json.loads(files["release-version.json"])["bundle_skill"] is not False:
        raise ValueError("统一 Codex 插件不得携带公共 Skill。")
    selected = archive if options["channel"] == "codex-zip" else market
    extra = {}
    if options["channel"] == "marketplace":
        repository = output / "codex-source"
        shutil.copytree(market, repository)
        extra["revision"] = seal(repository, ".", "Codex Marketplace")
        extra["sourcePath"] = repository.name
    return component(selected, files, version, code_revision, CODEX_REQUIREMENTS, options, product,
                     marketplaceFiles=digests(marketplace_files), **extra)


def standalone_assets(staging, public, versions):
    codex = staging / "standalone/codex"
    archive_root, payload = assembled_payload(
        codex, candidate_version=versions["codex"], candidate_cli_version=versions["skill"], skill_zip=public,
    )
    market = write_marketplace(codex, payload)
    archive = write_full_package(codex, archive_root, payload)
    agy = staging / "standalone/agy"
    result = subprocess.check_output(
        [sys.executable, "-B", str(ROOT / "gui/agy/build_local.py"), "--skill", str(public),
         "--version", versions["agy"], "--output-dir", str(agy)],
        text=True, timeout=30,
    )
    agy_archive = Path(result.strip())
    return {
        "codex": {"version": versions["codex"], "bundle_skill": True,
                  "zip": archive.relative_to(staging).as_posix(), "sha256": digest(archive.read_bytes()),
                  "marketplace": market.relative_to(staging).as_posix(),
                  "marketplaceFiles": digests(tree_files(market))},
        "agy": {"version": versions["agy"], "bundle_skill": True,
                "zip": agy_archive.relative_to(staging).as_posix(), "sha256": digest(agy_archive.read_bytes())},
    }


def build_installer(output, work):
    source = work / "installer"
    source.mkdir()
    shutil.copyfile(ROOT / "scripts/install-worklog.py", source / "__main__.py")
    for filename in INSTALLER_MODULES:
        path = source / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / filename, path)
    target = output / "install-worklog.pyz"
    create_archive(source, target, interpreter="/usr/bin/env python3", compressed=True)
    shutil.copyfile(ROOT / "scripts/install-cli-from-delivery.sh", output / "install-cli.sh")
    (output / "install-cli.sh").chmod(0o755)
    (output / "UPGRADE.md").write_bytes((ROOT / "UPGRADE.md").read_bytes())
    return target


def build_delivery(destination, batch, versions, *, profile="local-test", product_version=None, overrides=None):
    versions = {**versions}
    versions.setdefault("agy", versions["skill"].removeprefix("v"))
    revision = git(ROOT, "rev-parse", "HEAD")
    product = product_version or versions["skill"]
    valid_versions(batch, revision, product, versions)
    options = profile_options(profile, overrides or {})
    if git(ROOT, "status", "--porcelain") or destination.exists():
        raise ValueError("请从干净的固定源码提交构建，并使用新的候选输出目录。")
    with TemporaryDirectory(prefix=".worklog-delivery-", dir=destination.parent) as work:
        work = Path(work)
        staging = work / "delivery"
        public = build_package(staging, candidate_version=versions["skill"],
                               delivery_batch=batch, source_commit=revision,
                               product_version=product, delivery_profile=profile)
        files = archive_files(public, prefix="worklog/")
        identity = json.loads(files["scripts/release-version.json"])
        if (identity["runtimeBatch"], identity["version"], identity["sourceCommit"], identity["deliveryBatch"],
                identity["productVersion"], identity["deliveryProfile"]) != (
                RUNTIME_BATCH, versions["skill"], revision, batch, product, profile):
            raise ValueError("公共 Skill 的版本、运行时批次或来源不符。")
        components = {
            "skill": component(public, files, versions["skill"], revision, {}, options["skill"], product),
            "codex": codex_delivery(staging, public, versions["codex"], versions["skill"], options["codex"],
                                    product, revision),
        }
        dsh = build_dsh(staging, candidate_plugin_version=versions["dsh"], skill_zip=public)
        dsh_files = archive_files(dsh, prefix="package/", tar=True)
        prefix = "skills/worklog/"
        check_files({name.removeprefix(prefix): body for name, body in dsh_files.items() if name.startswith(prefix)},
                    digests(files), "DSH 随包公共 Skill")
        components["dsh"] = component(dsh, dsh_files, versions["dsh"], revision,
                                      dsh_supported(json.loads(dsh_files["package.json"])), options["dsh"], product)

        opencode, repository = build_opencode(staging, work, versions["opencode"], batch, revision)
        opencode_files = archive_files(opencode, prefix="package/", tar=True)
        if (opencode_files[GUI_ENTRY].count(gui_identity(batch, revision)) != 1
                or any(name.startswith("skills/") for name in opencode_files)):
            raise ValueError("OpenCode 插件必须使用同批公共 Skill。")
        check_files(tree_files(repository / "gui/opencode"), digests(opencode_files), "OpenCode 原生 Git 来源")
        components["opencode"] = component(
            opencode, opencode_files, versions["opencode"], revision, OPENCODE_REQUIREMENTS,
            options["opencode"], product, sourcePath=repository.name, revision=seal(repository, "gui/opencode", "OpenCode"),
        )

        standalone = standalone_assets(staging, public, versions)
        agy = staging / standalone["agy"]["zip"]
        components["agy"] = component(
            agy, {name.removeprefix("plugin/"): body for name, body in archive_files(agy).items()
                  if name.startswith("plugin/")}, versions["agy"], revision,
            {"registration": "plugin"}, options["agy"], product,
        )
        components["agy"]["path"] = standalone["agy"]["zip"]
        installer = build_installer(staging, work)
        manifest = staging / "delivery.json"
        manifest.write_bytes(json_bytes({
            "schema": 3, "profile": profile, "productVersion": product, "deliveryBatch": batch,
            "runtimeBatch": RUNTIME_BATCH, "sourceCommit": revision, "components": components,
            "standalone": standalone,
            "installer": {"path": installer.name, "sha256": digest(installer.read_bytes())},
        }))
        read_manifest(manifest)
        staging.rename(destination)
    return destination / "delivery.json"


def overrides_from_cli(options):
    result = {}
    for key in ("channel", "source", "registry"):
        for override in getattr(options, key):
            name, delimiter, value = override.partition("=")
            if not delimiter or name not in COMPONENTS or not value:
                raise ValueError(f"覆盖项必须采用 COMPONENT=VALUE 格式：{override}")
            result.setdefault(name, {})[key] = value
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--batch", required=True)
    parser.add_argument("--profile", choices=PROFILES, default="local-test")
    parser.add_argument("--product-version", help="交付版本，默认采用 Skill 版本。")
    for name in COMPONENTS:
        parser.add_argument("--" + name + "-version", required=name != "agy")
    for key in ("channel", "source", "registry"):
        parser.add_argument("--" + key, metavar="COMPONENT=VALUE", action="append", default=[])
    options = parser.parse_args()
    versions = {name: vars(options)[name + "_version"] for name in COMPONENTS
                if vars(options)[name + "_version"] is not None}
    print(build_delivery(options.output_dir.resolve(), options.batch, versions, profile=options.profile,
                         product_version=options.product_version, overrides=overrides_from_cli(options)))


if __name__ == "__main__":
    main()
