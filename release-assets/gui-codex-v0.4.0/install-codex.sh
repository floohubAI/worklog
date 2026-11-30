#!/bin/bash
set -euo pipefail

# The release build fills these values from the completed ZIP.
release_tag='gui-codex-v0.4.0'
archive_name='worklog-codex-gui-v0.4.0-full.zip'
archive_sha256='b52f1d7b387097811a834ced15b1f203f32602a1c3d7ae26ddcaaf9a14d868bd'

if [[ "$archive_sha256" == @* ]]; then
    printf '%s\n' '请从 Codex GUI 的 GitHub Release 下载 install-codex.sh 后运行。' >&2
    printf '%s\n' 'https://github.com/floohubAI/worklog/releases' >&2
    exit 1
fi
if [[ "$(uname -s)" != Darwin ]]; then
    printf '%s\n' 'workLog Codex GUI 安装脚本支持 macOS。' >&2
    exit 1
fi
if ! command -v python3 >/dev/null || ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))'; then
    printf '%s\n' '安装需要 Python 3.9 或更新版本。' >&2
    exit 1
fi

worklog_tmpdir="$(mktemp -d "${TMPDIR:-/tmp}/worklog-codex-install.XXXXXXXX")"
trap 'rm -rf -- "$worklog_tmpdir"' EXIT

archive="$worklog_tmpdir/$archive_name"
release_url="https://github.com/floohubAI/worklog/releases/download/$release_tag"
curl -fsSL --proto '=https' --proto-redir '=https' --output "$archive" "$release_url/$archive_name"

downloaded_sha256="$(shasum -a 256 "$archive")"
if [[ "${downloaded_sha256%% *}" != "$archive_sha256" ]]; then
    printf '%s\n' 'workLog 完整包 SHA-256 校验失败。安装已停止。' >&2
    exit 1
fi

unzip -q "$archive" -d "$worklog_tmpdir"
python3 -B "$worklog_tmpdir/${archive_name%-full.zip}/install.py" "$@"
