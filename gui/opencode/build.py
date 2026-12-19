"""Prepare OpenCode's package assets before npm packaging and Git sealing."""

import json
from pathlib import Path

from scripts.build_npm import pack, stage_package


SOURCE = Path(__file__).resolve().parent
GUI_ENTRY = "gui-experimental.cjs"
IDENTITY_PLACEHOLDER = b"const deliveryIdentity = null;"


def gui_identity(batch, source_commit):
    identity = json.dumps({"sourceCommit": source_commit, "deliveryBatch": batch}, separators=(",", ":"))
    return f"const deliveryIdentity = {identity};".encode()


def build_bundle(output, work, version, batch, source_commit):
    repository = output / "opencode-source"
    bundle = repository / "gui/opencode"
    template = (SOURCE / GUI_ENTRY).read_bytes()
    if template.count(IDENTITY_PLACEHOLDER) != 1:
        raise ValueError("OpenCode GUI 缺少唯一的交付批次声明。")
    stage_package(SOURCE, bundle, version, replacements={
        GUI_ENTRY: template.replace(IDENTITY_PLACEHOLDER, gui_identity(batch, source_commit)),
    })
    return pack(bundle, output, work / "opencode-npm-cache"), repository
