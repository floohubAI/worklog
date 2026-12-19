#!/bin/bash
set -euo pipefail

if [ "$#" -ne 0 ]; then
    printf '%s\n' '用法：bash install-cli.sh（安装同目录交付包中的公共 CLI／Skill）'
    if [ "$#" -eq 1 ] && [ "$1" = "--help" ]; then
        exit 0
    fi
    exit 2
fi

delivery_dir="$(cd "$(dirname "$0")" && pwd)"
if [ ! -f "$delivery_dir/install-worklog.pyz" ] || [ ! -f "$delivery_dir/delivery.json" ]; then
    printf '%s\n' '请下载并核对完整交付包，再在包内运行 install-cli.sh。' >&2
    exit 1
fi

exec python3 "$delivery_dir/install-worklog.pyz" --manifest "$delivery_dir/delivery.json" --mode install
