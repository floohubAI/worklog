"""Stage package metadata and pack the exact files for DSH and OpenCode."""

import json
from pathlib import Path
import re
import shutil
import subprocess

from worklog_release import VERSION_NUMBER


def stage_package(source, bundle, version, *, replacements=None, generated=()):
    bundle.mkdir(parents=True)
    manifest = json.loads((source / "package.json").read_bytes())
    if version is not None:
        if not re.fullmatch(VERSION_NUMBER, version):
            raise ValueError("插件版本须为 X.Y.Z。")
        manifest["version"] = version
    (bundle / "package.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    for name in manifest["files"]:
        if replacements and name in replacements:
            (bundle / name).write_bytes(replacements[name])
        elif name not in generated:
            shutil.copyfile(source / name, bundle / name)
    if (source / "README.md").is_file() and not (bundle / "README.md").is_file():
        shutil.copyfile(source / "README.md", bundle / "README.md")


def pack(bundle, output, cache):
    result = subprocess.run(
        ["npm", "pack", "--offline", "--ignore-scripts", "--cache", str(cache),
         "--pack-destination", str(output), "--json"],
        cwd=bundle, check=True, capture_output=True, text=True, timeout=60,
    )
    return Path(output) / json.loads(result.stdout)[0]["filename"]
