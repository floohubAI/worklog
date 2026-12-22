"""Read native host configuration locations and OpenCode plugin registrations."""

import json
import os
from pathlib import Path
import re
from urllib.parse import unquote, urlsplit


OPENCODE_PACKAGE = "worklog-opencode-gui"
JSON_COMMENTS = re.compile(r'("(?:\\.|[^"\\])*")|//[^\r\n]*|/\*[\s\S]*?\*/')
JSON_TRAILING_COMMA = re.compile(r'("(?:\\.|[^"\\])*")|,(?=\s*[}\]])')


def config_paths(client, home, *, environ=None):
    environ = os.environ if environ is None else environ
    if client == "codex":
        return [Path(environ.get("CODEX_HOME", home / ".codex")) / "config.toml"]
    if client == "dsh":
        return [Path(environ.get("DSH_HOME", home / ".dsh")) / "profiles/desktop/package.json"]
    root = Path(environ.get("XDG_CONFIG_HOME", home / ".config")) / "opencode"
    paths = [root / "opencode.json", root / "opencode.jsonc"]
    override = environ.get("OPENCODE_CONFIG")
    return [Path(override), *paths] if override else paths


def opencode_selector(spec):
    if isinstance(spec, list):
        return spec[0] if spec else None
    if isinstance(spec, dict):
        return spec.get("package")
    return spec


def opencode_worklog(spec, config):
    spec = opencode_selector(spec)
    if not isinstance(spec, str):
        return False
    normalized = spec.lower().split("#")[0].removesuffix(".git")
    if normalized in {"github:floohubai/worklog", "https://github.com/floohubai/worklog",
                      "git+https://github.com/floohubai/worklog", "floohubai/worklog"}:
        return "::path:gui/opencode" in spec
    if spec.partition("@")[0] == OPENCODE_PACKAGE:
        return True
    if spec.startswith("git+file://") and "::path:gui/opencode" in spec:
        source = Path(unquote(urlsplit(spec[4:]).path))
        return package_name(source / "gui/opencode/package.json") == OPENCODE_PACKAGE
    if spec.startswith(("file://", "/", "./", "../")) and "::" not in spec:
        raw = unquote(urlsplit(spec).path) if spec.startswith("file://") else spec
        path = config.parent / raw
        return package_name(path / "package.json") == OPENCODE_PACKAGE
    return False


def package_name(path):
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("name")
    except FileNotFoundError:
        return None


def unique_config_keys(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("OpenCode configuration contains duplicate JSON keys.")
    return values


def parse_opencode_config(text):
    text = JSON_COMMENTS.sub(lambda match: match[1] or "", text)
    text = JSON_TRAILING_COMMA.sub(lambda match: match[1] or "", text)
    config = json.loads(text, object_pairs_hook=unique_config_keys)
    if not isinstance(config, dict):
        raise ValueError("OpenCode configuration must be an object.")
    return config


def opencode_registrations(path, *, include=None):
    """Find workLog registrations in both supported configuration keys."""
    try:
        config = parse_opencode_config(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    found = []
    for key in ("plugin", "plugins"):
        specs = config.get(key, [])
        if not isinstance(specs, list):
            raise ValueError(f"Invalid OpenCode {key} registrations: {path}")
        for spec in specs:
            selector = opencode_selector(spec)
            if opencode_worklog(spec, path) or (include and isinstance(selector, str) and include(selector)):
                found.append((key, spec, selector))
    return found
