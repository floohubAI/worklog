#!/bin/bash
set -euo pipefail

if ! command -v python3 >/dev/null; then
    printf '%s\n' '安装需要 Python 3.9 或更新版本。' >&2
    exit 1
fi

python3 -B - "$@" <<'PYTHON'
import fcntl
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile

if sys.version_info < (3, 9):
    sys.exit("安装需要 Python 3.9 或更新版本。")

version = "v0.10.0"
archive_name = f"worklog-skill-{version}.zip"
archive_sha256 = "7cc4dd462e8f901680fd35ca10ebc0b57271261c8c4b59d8c1c68f8601e8075a"
archive_url = f"https://github.com/floohubAI/worklog/releases/download/{version}/{archive_name}"
guide_url = "https://github.com/floohubAI/worklog/blob/main/docs/user-guide.md#6-检查更新与升级"

if sys.argv[1:] == ["--help"]:
    print(f"首次安装 workLog CLI／Skill {version} 到 ~/.agents/skills/worklog。")
    print("用法：bash install-cli.sh [--help]")
    print(f"已有安装会保留。升级步骤：{guide_url}")
    sys.exit(0)
if len(sys.argv) != 1:
    sys.exit("不支持该参数。请运行 bash install-cli.sh --help。")

user_home = Path.home()
skills_dir = user_home / ".agents/skills"
skill = skills_dir / "worklog"
codex_dir = Path(os.environ.get("CODEX_HOME") or user_home / ".codex").expanduser()
legacy_skill = codex_dir / "skills/worklog"

try:
    skills_dir.mkdir(parents=True, exist_ok=True)
    with (skills_dir / ".worklog-install.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for installed in (skill, legacy_skill):
            backup = installed.parent / ".worklog-install-previous"
            if os.path.lexists(backup):
                sys.exit(f"发现中断的安装备份：{backup}。请先恢复原安装。")
            if os.path.lexists(installed):
                print(f"已保留现有 CLI／Skill：{installed}")
                print(f"如需升级，请按指南核对并替换当前安装：{guide_url}")
                sys.exit(0)

        if shutil.which("curl") is None:
            sys.exit("首次安装需要 curl 来下载发布包。安装 curl 后重试。")

        with TemporaryDirectory(prefix=".worklog-install-", dir=skills_dir) as temporary:
            staging = Path(temporary)
            archive = staging / archive_name
            subprocess.run(
                ["curl", "-fsSL", "--proto", "=https", "--proto-redir", "=https",
                 "--output", str(archive), archive_url],
                check=True,
            )
            if hashlib.sha256(archive.read_bytes()).hexdigest() != archive_sha256:
                sys.exit("CLI／Skill 安装包的 SHA-256 校验失败。安装已停止。")

            with ZipFile(archive) as package:
                package.extractall(staging)
            native = staging / "worklog/native/workLog Updates.app/Contents/MacOS/worklog-updates"
            if native.is_file():
                native.chmod(0o755)
            (staging / "worklog").rename(skill)
except (OSError, subprocess.CalledProcessError, BadZipFile) as error:
    sys.exit(f"workLog CLI／Skill 安装失败：{error}")

print(f"workLog CLI／Skill {version} 已安装到 {skill}。")
print("请新建聊天并加载 worklog Skill。")
PYTHON
