"""Read Agy conversation identity and local workspace directories."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
from urllib.parse import urlsplit
from urllib.request import url2pathname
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


def workspace_directories(conversation):
    if conversation is None:
        return []
    database = Path.home() / ".gemini/antigravity/conversation_summaries.db"
    try:
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
            row = db.execute("SELECT workspace_uris FROM conversation_summaries WHERE conversation_id = ?",
                             (conversation,)).fetchone()
        uris = json.loads(row[0]) if row else None
    except (sqlite3.Error, OSError, TypeError, ValueError):
        return []
    if not isinstance(uris, list):
        return []
    directories = []
    for uri in uris:
        if not isinstance(uri, str):
            continue
        try:
            locator = urlsplit(uri)
            if (locator.scheme != "file" or locator.netloc not in ("", "localhost")
                    or locator.query or locator.fragment):
                continue
            path = url2pathname(locator.path)
            if path.startswith(("//", "\\\\")) or "\0" in path:
                continue
            directory = Path(path)
            if directory.is_absolute() and directory.is_dir():
                directories.append(directory)
        except (OSError, ValueError):
            continue
    return directories
