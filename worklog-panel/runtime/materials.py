"""Find material addresses in the original text of a task history entry."""

import os
from pathlib import Path
import re
from urllib.parse import unquote, urlsplit


_BASE = re.compile(r"\s*基准目录\s*[：:]\s*(.*)")
_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")
_LIST_MARKER = re.compile(r"\s*(?:[-*+]|[0-9]{1,9}[.)])\s+")
_EXCLUDED = re.compile(r"\s*(?:未采用网页|临时草稿)\s*[：:]\s*")
_NON_FILE_LABEL = r"(?:分支(?:名称|名)?|目录|文件夹|\bbranch(?: name)?|\bdirectory|\bfolder)"
_NON_FILE_PREFIX = re.compile(_NON_FILE_LABEL + r"\s*(?:[：:=]|是|为|位于|\bis)?\s*$", re.IGNORECASE)
_MARKDOWN_DESTINATION = re.compile(r'''(<[^>]+>|.+?)(?:\s+(?:"[^"]*"|'[^']*'|\([^()]*\)))?''')
_REFERENCE = re.compile(
    r"(?P<link>\[)"
    r"|`(?P<code>[^`\n]+)`"
    r"|(?P<url>(?<![a-z0-9_])(?:https?://|file:/)(?:[^\s<>(){}\x22`，。；、（）「」『』“”‘’《》！？]|\([^()\s]*\))+)",
    re.IGNORECASE,
)
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_FILE_EXTENSION = re.compile(r"\.[^\W\d_][\w+-]*\Z")
_MARKDOWN_FILENAME = re.compile(r"[\w.+-]+\Z")
_EXTENSIONLESS_FILES = {"AUTHORS", "CHANGELOG", "COPYING", "Dockerfile", "LICENSE", "Makefile", "NOTICE", "README"}


def _absolute_path(address):
    return address.startswith("/") and not _CONTROL.search(address)


def _base_directory(fields):
    declarations = set()
    for lines in fields.values():
        fence = None
        for raw in lines:
            line = raw.rstrip("\r\n")
            marker = _FENCE.fullmatch(line)
            if marker and fence is None:
                fence = marker[1]
                continue
            if fence is not None:
                if marker and marker[1].startswith(fence) and not marker[2].strip():
                    fence = None
                continue
            match = _BASE.fullmatch(line)
            if match:
                value = match[1].strip()
                if value.startswith("`") and value.endswith("`"):
                    value = value[1:-1]
                declarations.add(value if _absolute_path(value) and "`" not in value else None)
    base = next(iter(declarations)) if len(declarations) == 1 else None
    return base, bool(declarations)


def project_file_target(root, address):
    root = Path(root)
    relative = Path(address)
    if relative.is_absolute() or ".." in relative.parts:
        return None
    try:
        target = (root / relative).resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    return target if target.is_relative_to(root) else None


def _address_kind(address, *, markdown=False, code=False, file_refs=()):
    if _CONTROL.search(address):
        return None
    if address.lower().startswith(("http://", "https://", "file:/")):
        if any(char.isspace() for char in address):
            return None
        try:
            parts = urlsplit(address)
        except ValueError:
            return None
        if parts.scheme in ("http", "https") and parts.netloc:
            return "web"
        if parts.scheme == "file" and parts.netloc.lower() in ("", "localhost") and _absolute_path(parts.path):
            return "file-url"
        return None
    if _absolute_path(address):
        return "absolute-path"
    if markdown and address in file_refs:
        return "relative-path"
    if any(char in address for char in ':：\\`<>'):
        return None
    if ("/" in address or _FILE_EXTENSION.search(address.rstrip())
            or (markdown and _MARKDOWN_FILENAME.fullmatch(address.strip()))
            or (code and address.strip() in _EXTENSIONLESS_FILES)):
        return "relative-path"
    return None


def _balanced_end(line, start, opening, closing):
    depth = 1
    for index in range(start, len(line)):
        if line[index] == opening:
            depth += 1
        elif line[index] == closing:
            depth -= 1
            if depth == 0:
                return index + 1
    return None


def _inline_references(line, file_refs):
    end = 0
    while match := _REFERENCE.search(line, end):
        end = match.end()
        label = None
        markdown = match["link"] is not None
        if markdown:
            label_end = _balanced_end(line, end, "[", "]")
            if label_end is None or not line.startswith("(", label_end):
                continue
            target_start = label_end + 1
            scan_start = target_start
            if line[target_start:].lstrip().startswith("<"):
                angle_end = line.find(">", target_start)
                if angle_end != -1:
                    scan_start = angle_end + 1
            target_end = _balanced_end(line, scan_start, "(", ")")
            if target_end is None:
                continue
            end = target_end
            destination = _MARKDOWN_DESTINATION.fullmatch(line[target_start:end - 1].strip())
            if destination is None:
                continue
            address = destination[1]
            if address.startswith("<") and address.endswith(">"):
                address = address[1:-1]
            label = line[match.end():label_end - 1]
        else:
            address = match["code"] or match["url"]
        kind = _address_kind(address, markdown=markdown, code=match["code"] is not None, file_refs=file_refs)
        if kind:
            yield match.start(), end, address, kind, label


def _references(line, file_refs):
    inline = list(_inline_references(line, file_refs))
    if inline:
        yield from inline
        return
    value = line.strip()
    kind = _address_kind(value)
    first_segment = value.partition("/")[0]
    relative = kind == "relative-path" and (value.startswith(("./", "../")) or (
        _FILE_EXTENSION.search(value) and ("/" not in value or not any(char.isspace() for char in first_segment))
    ))
    if relative or kind in ("absolute-path", "file-url"):
        start = len(line) - len(line.lstrip())
        yield start, start + len(value), value, kind, None


def history_materials(body, next_step=None, *, project_root=None, file_refs=()):
    """Return ordered spans measured in Unicode code points of body or nextStep."""
    fields = {"body": body.splitlines(keepends=True)}
    if next_step is not None:
        fields["nextStep"] = next_step.splitlines(keepends=True)
    base, declares_base = _base_directory(fields)
    materials = []
    for field, lines in fields.items():
        offset = 0
        for raw in lines:
            line = raw.rstrip("\r\n")
            if not _BASE.fullmatch(line) and not _FENCE.fullmatch(line):
                marker = _LIST_MARKER.match(line)
                start = marker.end() if marker else 0
                excluded = _EXCLUDED.match(line, start)
                if excluded:
                    start = excluded.end()
                for first, end, address, kind, label in _references(line[start:], file_refs):
                    position = start + first
                    if kind != "web":
                        if line[position] in "`[" and _NON_FILE_PREFIX.search(line[:position]):
                            continue
                        path = unquote(urlsplit(address).path) if kind == "file-url" else address
                        if path.endswith(("/", "/.")) and not _FILE_EXTENSION.search(path.removesuffix("/.").rstrip("/")):
                            continue
                        label = path.rstrip("/").rsplit("/", 1)[-1] or "/"
                    base_directory = base if kind == "relative-path" else None
                    project_reference = False
                    if kind == "relative-path" and not declares_base and project_root is not None and address in file_refs:
                        target = project_file_target(project_root, address)
                        if target is not None:
                            if os.path.isdir(target):
                                continue
                            base_directory = str(project_root)
                            project_reference = True
                    materials.append({
                        "field": field, "start": offset + start + first, "end": offset + start + end,
                        "address": address, "kind": kind, "label": label or address,
                        "baseDirectory": base_directory,
                        "excluded": excluded is not None,
                        **({"projectFileReference": True} if project_reference else {}),
                    })
            offset += len(raw)
    return materials


def collect_materials(history, contents, *, project_root, file_refs):
    materials = {}
    for item in history:
        source, record_id = item["source"], item["id"]
        refs = file_refs.get(record_id, ()) if source == "record" else ()
        for ref in history_materials(*contents[(source, record_id)], project_root=project_root, file_refs=refs):
            if ref["excluded"]:
                continue
            address, kind, base = (ref[field] for field in ("address", "kind", "baseDirectory"))
            origin = (source, record_id) if kind == "relative-path" and base is None else None
            material = materials.setdefault((address, base, origin), {
                "address": address, "kind": kind, "label": ref["label"], "baseDirectory": base, "sources": [],
            })
            material["sources"].append({
                "source": source, "recordId": record_id,
                **{field: ref[field] for field in ("field", "start", "end")},
            })
    return list(materials.values())
