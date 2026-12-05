#!/usr/bin/env python3
"""按页面骨架中的顺序内联源码，生成可独立使用的共享面板。"""

from pathlib import Path
import re
import sys


SOURCE = Path(__file__).resolve().with_name("panel")
INCLUDE = re.compile(rb"^<!-- include ([\w.-]+) -->\r?\n", re.MULTILINE)


def build_panel():
    shell = (SOURCE / "shell.html").read_bytes()
    return INCLUDE.sub(lambda match: (SOURCE / match[1].decode("ascii")).read_bytes(), shell)


if __name__ == "__main__":
    sys.stdout.buffer.write(build_panel())
