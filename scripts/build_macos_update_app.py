#!/usr/bin/env python3
"""Compile and sign the workLog native update detail for a macOS candidate."""

import argparse
from pathlib import Path
import platform
import plistlib
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from worklog_update_native import APP_NAME


def build(output, bundle_id):
    if sys.platform != "darwin":
        raise ValueError("需要在 macOS 构建原生更新详情。")
    if not re.fullmatch(r"[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+", bundle_id):
        raise ValueError("原生更新详情需要有效的 App 标识。")
    output.mkdir(parents=True, exist_ok=True)
    destination = output / APP_NAME
    if destination.exists():
        raise ValueError(f"目标已存在 {destination}，请使用新的目录。")
    with TemporaryDirectory(prefix=".worklog-macos-", dir=output) as temporary:
        app = Path(temporary) / APP_NAME
        executable = app / "Contents/MacOS/worklog-updates"
        executable.parent.mkdir(parents=True)
        manifest = {
            "CFBundleIdentifier": bundle_id, "CFBundleExecutable": executable.name,
            "CFBundleName": "workLog Updates", "CFBundleDisplayName": "workLog 更新",
            "CFBundlePackageType": "APPL", "CFBundleVersion": "1", "CFBundleShortVersionString": "1.0",
            "LSMinimumSystemVersion": "13.0", "LSUIElement": True,
        }
        (app / "Contents/Info.plist").write_bytes(plistlib.dumps(manifest))
        subprocess.run([
            "/usr/bin/xcrun", "swiftc", "-target", f"{platform.machine()}-apple-macosx13.0",
            "-module-cache-path", str(Path(temporary) / "modules"), "-O",
            str(ROOT / "gui/macos/UpdateDetail.swift"), "-o", str(executable),
        ], check=True)
        subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", str(app)], check=True)
        app.rename(destination)
    return destination


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--bundle-id", default="ai.floohub.worklog.updates")
    args = parser.parse_args()
    print(build(args.output_dir.resolve(), args.bundle_id))


if __name__ == "__main__":
    main()
