"""Join local workspace information from an Agy hook to MCP host metadata."""

import json
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile
from uuid import UUID


def conversation_id(value):
    if isinstance(value, str):
        try:
            canonical = UUID(value)
            if canonical.int and str(canonical) == value:
                return value
        except ValueError:
            pass
    return None


def mcp_conversation(meta):
    if isinstance(meta, dict):
        return conversation_id(meta.get("antigravity.google/conversation_id"))
    return None


def directory(path):
    if not isinstance(path, str) or not Path(path).is_absolute():
        raise ValueError("Agy workspace directory must be absolute.")
    canonical = Path(path).resolve(strict=True)
    info = canonical.stat()
    if not canonical.is_dir():
        raise ValueError("Agy workspace path is not a directory.")
    return [str(canonical), info.st_dev, info.st_ino]


def workspaces(cwd, roots):
    if not isinstance(roots, list) or not roots:
        raise ValueError("Agy conversation has no workspace.")
    current = directory(cwd)
    mounted = [directory(root) for root in roots]
    if not any(Path(current[0]).is_relative_to(root[0]) for root in mounted):
        raise ValueError("Agy working directory lies outside the workspace.")
    return {"cwd": current, "workspaces": mounted}


def session_file(session):
    data = os.environ.get("PLUGIN_DATA")
    if data and Path(data).is_absolute() and conversation_id(session):
        return Path(data) / "worklog-sessions" / (session + ".json")
    return None


def save_session(payload):
    event = payload.get("hookEventName")
    if event not in {"PreInvocation", "Stop"}:
        return
    destination = session_file(payload.get("conversationId"))
    if destination is None:
        return
    try:
        binding = workspaces(payload.get("cwd"), payload.get("workspacePaths"))
    except (OSError, ValueError, RuntimeError):
        destination.unlink(missing_ok=True)
        return
    binding["active"] = event == "PreInvocation"
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", dir=destination.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            json.dump(binding, output)
            output.close()
            temporary.replace(destination)
        finally:
            temporary.unlink(missing_ok=True)


def session_workspace(session, *, active_only=False):
    source = session_file(session)
    if source is None:
        return None
    try:
        data = json.loads(source.read_text())
        active = data.pop("active")
        if active_only and active is not True:
            return None
        cwd = data["cwd"][0]
        roots = [item[0] for item in data["workspaces"]]
        if data == workspaces(cwd, roots):
            return Path(cwd), [Path(root) for root in roots]
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, IndexError):
        pass
    return None


if __name__ == "__main__":
    try:
        save_session(json.load(sys.stdin))
    except (AttributeError, OSError, ValueError) as error:
        print(f"workLog Agy workspace hook: {error}", file=sys.stderr)
    print("{}")
