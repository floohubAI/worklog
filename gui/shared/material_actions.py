"""Open or copy a material selected from the original text of a task."""

import os
import subprocess
import sys
from urllib.parse import quote, unquote, urlsplit

from materials import project_file_target
from project_panel import PanelError, read_history


def open_target(material):
    address, kind = material["address"], material["kind"]
    if kind == "web":
        # Launch Services can escape existing percent sequences when the URL also contains Unicode.
        return quote(address, safe=":/?#[]@!$&'()*+,;=%")
    if kind == "file-url":
        address = unquote(urlsplit(address).path, errors="strict")
        if "\0" in address:
            raise PanelError("文件地址不可用。", "material_invalid_path")
    path = address
    resolved = None
    if kind == "relative-path":
        base = material["baseDirectory"]
        if not base or not os.path.isdir(base):
            raise PanelError("相对路径缺少可用的基准目录。", "material_base_missing")
        path = os.path.join(base, address)
        if material.get("projectFileReference"):
            resolved = project_file_target(base, address)
            if resolved is None:
                raise PanelError("文件地址不可用。", "material_invalid_path")
    if not os.path.isfile(path) or not os.access(path, os.R_OK):
        raise PanelError("此文件已移动、缺失或无法访问。", "material_file_unavailable")
    return os.fspath(resolved) if resolved is not None else path


def access_material(root, project, args, *, archived_completed):
    if args["dataGeneration"] != project[1]:
        raise PanelError("当前项目数据已更换，请刷新任务列表后再试。", "project_mismatch")
    history = read_history(root, args["taskId"], args["source"], args["recordId"], project,
                           exact=True, archived_completed=archived_completed)
    position = (args["field"], args["start"], args["end"])
    material = next((ref for ref in history["materials"]
                     if (ref["field"], ref["start"], ref["end"]) == position), None)
    if material is None:
        raise PanelError("这条资料的位置已变化，请刷新任务列表后再试。", "material_mismatch")

    action = args["action"]
    if action == "copy-path" and material["kind"] == "web":
        raise PanelError("只能复制本地文件的原路径。", "material_invalid_action")
    if sys.platform != "darwin":
        raise PanelError("当前系统不支持此资料操作。", "material_unsupported_platform")

    if action == "copy-path":
        command = ["/usr/bin/pbcopy"]
        options = {"input": material["address"].encode("utf-8"), "env": {**os.environ, "LC_ALL": "en_US.UTF-8"}}
        state, code, message = "copied", "material_copy_failed", "无法复制原路径，可以手动选中并复制。"
    else:
        try:
            target = open_target(material)
        except (OSError, UnicodeError) as error:
            raise PanelError("文件地址不可用。", "material_invalid_path") from error
        command = ["/usr/bin/open", "--", target]
        options = {"stdin": subprocess.DEVNULL}
        state, code, message = "opened", "material_open_failed", "系统未能打开这条资料，请重试。"
    try:
        subprocess.run(command, **options, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       check=True, timeout=5)
    except (OSError, subprocess.SubprocessError) as error:
        raise PanelError(message, code) from error
    return {"state": state}
