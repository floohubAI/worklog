#!/usr/bin/env python3
"""Build the offline workLog Skill release ZIP from tracked source files."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import plistlib
import re
import stat
import subprocess
import sys
from tempfile import NamedTemporaryFile
from zipfile import ZipFile, ZipInfo, ZIP_STORED

ROOT = Path(__file__).resolve().parents[1]
SHARED = ROOT / "gui/shared"
sys.path.insert(0, str(SHARED))

from build_panel import build_panel
from panel_assets import CONFIG_FILE, CONTRACT_VERSION, PANEL_FILE, render_panel

NATIVE_EXECUTABLE = "worklog/native/workLog Updates.app/Contents/MacOS/worklog-updates"

FILES = (
    ("worklog/SKILL.md", "skills/worklog/SKILL.md"),
    ("worklog/INSTALL.md", "docs/skill.md"),
    ("worklog/references/commands.md", "skills/worklog/references/commands.md"),
    ("worklog/references/after-install.md", "skills/worklog/references/after-install.md"),
    ("worklog/scripts/schema.sql", "schema.sql"),
    ("worklog/scripts/schema_context.sql", "schema_context.sql"),
    ("worklog/scripts/schema_lifecycle.sql", "schema_lifecycle.sql"),
    ("worklog/scripts/schema_v4.sql", "schema_v4.sql"),
    ("worklog/scripts/schema_v5.sql", "schema_v5.sql"),
    ("worklog/scripts/worklog.py", "worklog.py"),
    ("worklog/scripts/worklog_store.py", "worklog_store.py"),
    ("worklog/scripts/worklog_context.py", "worklog_context.py"),
    ("worklog/scripts/worklog_summaries.py", "worklog_summaries.py"),
    ("worklog/scripts/worklog_upgrade.py", "worklog_upgrade.py"),
    ("worklog/scripts/worklog_projects.py", "worklog_projects.py"),
    ("worklog/scripts/worklog_followup.py", "worklog_followup.py"),
    ("worklog/scripts/worklog_schedule.py", "worklog_schedule.py"),
    ("worklog/scripts/worklog_weekly.py", "worklog_weekly.py"),
    ("worklog/scripts/worklog_daily.py", "worklog_daily.py"),
    ("worklog/scripts/worklog_update.py", "worklog_update.py"),
    ("worklog/scripts/worklog_update_execution.py", "worklog_update_execution.py"),
    ("worklog/scripts/worklog_codex_install.py", "gui/codex/install.py"),
    ("worklog/scripts/worklog_update_native.py", "worklog_update_native.py"),
    ("worklog/scripts/worklog_update_sources.py", "worklog_update_sources.py"),
    ("worklog/scripts/worklog_update_transaction.py", "worklog_update_transaction.py"),
    ("worklog/scripts/worklog_release.py", "worklog_release.py"),
    ("worklog/scripts/release-version.json", "release-version.json"),
    ("worklog/scripts/material_actions.py", "gui/shared/material_actions.py"),
    ("worklog/scripts/materials.py", "gui/shared/materials.py"),
    ("worklog/scripts/panel_assets.py", "gui/shared/panel_assets.py"),
    ("worklog/scripts/panel_bridge.py", "gui/shared/panel_bridge.py"),
    ("worklog/scripts/panel_tools.py", "gui/shared/panel_tools.py"),
    ("worklog/scripts/project_panel.py", "gui/shared/project_panel.py"),
    ("worklog/scripts/task_actions.py", "gui/shared/task_actions.py"),
)


def verify_macos_app(app):
    try:
        subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", str(app)],
                       check=True, capture_output=True, timeout=15)
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError("预编译的 macOS 更新详情 App 签名无法验证。") from error


def macos_payload(app):
    app = Path(app)
    expected = Path(NATIVE_EXECUTABLE).parts[2]
    executable = app / "Contents/MacOS/worklog-updates"
    manifest = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    if (app.name != expected or app.is_symlink() or not executable.is_file() or not os.access(executable, os.X_OK)
            or not isinstance(manifest, dict)
            or manifest.get("CFBundleExecutable") != executable.name
            or manifest.get("CFBundlePackageType") != "APPL"):
        raise ValueError(f"请提供预编译的 {expected}。")
    payload = {}
    for path in sorted(app.rglob("*")):
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise ValueError("原生更新详情 App 包含不受支持的文件。")
        if path.is_file():
            payload[f"worklog/native/{app.name}/{path.relative_to(app).as_posix()}"] = path.read_bytes()
    verify_macos_app(app)
    return payload


def build_package(output_dir, *, candidate_version=None, macos_update_app=None):
    output_dir.mkdir(parents=True, exist_ok=True)
    manifest = json.loads((ROOT / "release-version.json").read_text(encoding="utf-8"))
    release_version = manifest["version"]
    if candidate_version is not None:
        if not re.fullmatch(r"v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", candidate_version):
            raise ValueError("本机 CLI／Skill 候选包需要 vX.Y.Z 格式的版本。")
        manifest["version"] = candidate_version
    panel = build_panel()
    render_panel(panel, "project")
    config = {"version": CONTRACT_VERSION, "panelSha256": sha256(panel).hexdigest()}
    payload = {member: (ROOT / source).read_bytes() for member, source in FILES}
    if macos_update_app is not None:
        payload.update(macos_payload(macos_update_app))
    payload[f"worklog/{PANEL_FILE.as_posix()}"] = panel
    payload[f"worklog/{CONFIG_FILE.as_posix()}"] = (json.dumps(config, indent=2) + "\n").encode("utf-8")
    if candidate_version is not None:
        payload["worklog/scripts/release-version.json"] = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        instructions = payload["worklog/INSTALL.md"].decode("utf-8").replace(release_version, candidate_version)
        instructions = instructions.replace(
            "scripts/package_skill.py --output-dir",
            f"scripts/package_skill.py --candidate-version {candidate_version} --output-dir",
        )
        payload["worklog/INSTALL.md"] = instructions.replace("当前发布版本", "本地候选版本").encode("utf-8")
    destination = output_dir / f"worklog-skill-{manifest['version']}.zip"
    with NamedTemporaryFile(prefix=".worklog-skill-", dir=output_dir, delete=False) as temporary:
        temporary_path = Path(temporary.name)
    try:
        with ZipFile(temporary_path, "w", compression=ZIP_STORED) as archive:
            for member, data in payload.items():
                info = ZipInfo(member, date_time=(1980, 1, 1, 0, 0, 0))
                info.create_system = 3
                mode = 0o755 if member == NATIVE_EXECUTABLE else 0o644
                info.external_attr = (stat.S_IFREG | mode) << 16
                archive.writestr(info, data)
        temporary_path.replace(destination)
    finally:
        temporary_path.unlink(missing_ok=True)
    return destination


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "dist")
    parser.add_argument("--candidate-version", help="指定本机 CLI／Skill 候选包版本（vX.Y.Z）")
    parser.add_argument("--macos-update-app", type=Path, help="加入预编译的 macOS 更新详情 App。")
    args = parser.parse_args()
    print(build_package(args.output_dir.resolve(), candidate_version=args.candidate_version,
                        macos_update_app=args.macos_update_app))


if __name__ == "__main__":
    main()
