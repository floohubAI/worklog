"""Read Agy conversation identity and local workspace directories."""

from contextlib import closing
import json
import os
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


def _read_workspace_row(uri, conversation):
    with closing(sqlite3.connect(uri, uri=True, timeout=0.2)) as db:
        return db.execute("SELECT workspace_uris FROM conversation_summaries WHERE conversation_id = ?",
                          (conversation,)).fetchone()


def _wal_main_file_state(database):
    with database.open("rb") as file:
        # Both SQLite file format versions are 2 only for WAL databases.
        if file.read(20)[18:20] != b"\x02\x02":
            return None
        state = os.fstat(file.fileno())
    return state.st_dev, state.st_ino, state.st_size, state.st_mtime_ns, state.st_ctime_ns


def _has_sidecars(database):
    for suffix in ("-wal", "-shm", "-journal"):
        try:
            database.with_name(database.name + suffix).lstat()
        except FileNotFoundError:
            continue
        return True
    return False


def _workspace_row(database, conversation):
    uri = database.as_uri() + "?mode=ro"
    for _ in range(2):
        try:
            return _read_workspace_row(uri, conversation)
        except sqlite3.OperationalError as error:
            # A lock or a failing query is not a reason to bypass SQLite locking.
            if str(error) not in ("unable to open database file", "attempt to write a readonly database"):
                raise
            before = _wal_main_file_state(database)
            if before is None or _has_sidecars(database):
                continue
        try:
            row = _read_workspace_row(uri + "&immutable=1", conversation)
        except sqlite3.Error:
            continue
        # The host can create a WAL or checkpoint it while the fallback is reading.
        if not _has_sidecars(database) and _wal_main_file_state(database) == before:
            return row
    return None


def workspace_directories(conversation):
    if conversation is None:
        return []
    database = Path.home() / ".gemini/antigravity/conversation_summaries.db"
    try:
        row = _workspace_row(database, conversation)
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
