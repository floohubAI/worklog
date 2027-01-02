"""Per-user follow-up permission and exact work directory bindings."""

from contextlib import ExitStack, closing, contextmanager, nullcontext
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory
from uuid import UUID, uuid4

from worklog_projects import canonical_root, read_identity, read_registry, registered_projects, registry_path
from worklog_update_guard import business_write, require_business_writes_enabled
from worklog_store import (
    json_text, WorklogError, connect, project_db, require_project, require_project_id, schema_version, unique_keys,
)

START = b"<!-- workLog:followup:start -->"
END = b"<!-- workLog:followup:end -->"
LEGACY_INSTRUCTIONS = b"\n".join((
    START,
    b"## workLog follow-up",
    b"",
    b"Load the installed workLog Skill and follow its project follow-up instructions.",
    b"Use `followup status --work-dir <session work root>` to check this directory's",
    b"binding and local permission. Use the returned management project path and",
    b"identity when the Skill permits automatic follow-up. Verify the task and",
    b"source session before saving. Task completion requires explicit confirmation.",
    END,
    b"",
))
PREVIOUS_INSTRUCTIONS = b"\n".join((
    START,
    b"## workLog follow-up",
    b"",
    b"Load the installed workLog Skill and follow its ordinary chat instructions.",
    b"Use the native worklog tool in OpenCode. In Codex and DeepSeek Harness, use",
    b'`python3 -B "<skill directory>/scripts/worklog.py"` with the loaded SKILL.md directory.',
    b"Run the Skill's separate release check, then check this directory's binding, permission",
    b"and native chat session. Follow up on new decisions before implementation and",
    b"use the Skill's confirmation workflow to save them. Task completion requires",
    b"explicit confirmation.",
    END,
    b"",
))
PROPOSAL_INSTRUCTIONS = b"\n".join((
    START,
    b"## workLog follow-up",
    b"",
    b"Load the installed workLog Skill and follow its ordinary chat instructions.",
    b"Use the native worklog tool in OpenCode. In Codex and DeepSeek Harness, use",
    b'`python3 -B "<skill directory>/scripts/worklog.py"` with the loaded SKILL.md directory.',
    b"Run the Skill's release check on first use. Check the binding, permission and",
    b"native session for new outcomes, save requests, scope clarifications and replies",
    b"to displayed proposals. Check before preparing or saving.",
    b"For advice, discussion and repetition without a new outcome, answer in chat.",
    b"Read only the relevant records if asked about saved work. Follow the Skill's",
    b"confirmation workflow for new decisions. Task completion requires explicit confirmation.",
    END,
    b"",
))
INSTRUCTIONS = b"\n".join((
    START,
    b"## workLog follow-up",
    b"",
    b"Load the installed workLog Skill. Keep the actual chat directory as the working directory.",
    b'Run `python3 -B "<skill directory>/scripts/worklog.py" --chat followup_get` to check the binding.',
    b"Use the loaded Skill and its public CLI for every workLog chat action.",
    b"Follow the Skill's instruction and confirmation rules before saving.",
    END,
    b"",
))
STALE_BINDING = {
    "invalid_project_path", "not_initialized", "project_not_registered",
    "project_mismatch", "generation_mismatch", "work_directory_changed",
}
SESSION_VARIABLES = {
    "codex": "CODEX_THREAD_ID",
    "opencode": "OPENCODE_SESSION_ID",
    "dsh": "DSH_SESSION_ID",
    "agy": "ANTIGRAVITY_CONVERSATION_ID",
}
ROOT_SESSION_VARIABLES = {
    "codex": "CODEX_SESSION_ID",
    "agy": "ANTIGRAVITY_ROOT_CONVERSATION_ID",
}
CONFIG_ID_UNSET = object()
CONFIG_VERSION_TOKEN = re.compile(r"[0-9a-f]{32}\Z")
AUTHORIZATION_FIELDS = ("project_id", "data_generation")
BINDING_TARGET_FIELDS = ("project_path", "project_id", "data_generation", "work_device", "work_inode")
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
RAW_HTML = re.compile(r"^ {0,3}<(pre|script|style|textarea)(?:[\s>]|$)", re.IGNORECASE)
HTML_DELIMITERS = (("<!--", "-->"), ("<?", "?>"), ("<![cdata[", "]]>"), ("<!", ">"))


def config_path():
    return registry_path().with_name("followup.sqlite3")


def config_file_id(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise WorklogError("invalid_followup_config", "Follow-up configuration must be a regular file.",
                           path=str(path))
    return directory_id(info)


def require_config_file(path, expected):
    if config_file_id(path) != expected:
        raise WorklogError("invalid_followup_config", "Follow-up configuration changed during the operation.",
                           path=str(path))


def config_format_path(path):
    return path.with_name("followup-format")


def read_config_format(path):
    marker = config_format_path(path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        with os.fdopen(os.open(marker, flags), "rb") as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise ValueError("Format marker must be a regular file.")
            return source.read(128)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise WorklogError("invalid_followup_config", "Cannot read the follow-up configuration format marker.",
                           path=str(marker)) from exc


def config_format_value(file_id, phase):
    return f"2 {phase} {file_id[0]} {file_id[1]}\n".encode("ascii")


def write_config_format(path, marker):
    output = NamedTemporaryFile(dir=path.parent, prefix=".followup-format-", delete=False)
    temporary = Path(output.name)
    try:
        with output:
            output.write(marker)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, config_format_path(path))
    finally:
        temporary.unlink(missing_ok=True)


def require_config_format(db, path, file_id, *, migrating=False):
    version = schema_version(db)
    marker = read_config_format(path)
    # The marker remains separate from the SQLite file so restoring an old
    # version 1 copy cannot silently reinstate a revoked grant.
    expected = {1: None, 2: config_format_value(file_id, "ready")}
    pending = migrating and marker == config_format_value(file_id, "migrating")
    if version not in expected or (marker != expected[version] and not pending):
        raise WorklogError("invalid_followup_config", "Follow-up configuration format is inconsistent or incomplete.",
                           path=str(path))
    authorizations = AUTHORIZATION_FIELDS
    bindings = ("work_dir", *BINDING_TARGET_FIELDS)
    if version == 2:
        authorizations += ("enabled", "authorization_version")
        bindings += ("binding_version",)
    auth_columns = {row["name"] for row in db.execute("PRAGMA table_info(authorizations)")}
    binding_columns = {row["name"] for row in db.execute("PRAGMA table_info(directory_bindings)")}
    if auth_columns != set(authorizations) or binding_columns != set(bindings):
        raise WorklogError("invalid_followup_config", "Follow-up configuration columns do not match its version.",
                           path=str(path))


@contextmanager
def config_transaction(*, writing=False, create=True, expected_id=CONFIG_ID_UNSET, migrating=False):
    """Hold the write lock through any dependent project record commit."""
    path = config_path()
    changing = writing and (create or migrating)
    if changing:
        require_business_writes_enabled()
    try:
        found = config_file_id(path)
        if expected_id is not CONFIG_ID_UNSET and found != expected_id:
            require_config_file(path, expected_id)
        if found is None and read_config_format(path) is not None:
            raise WorklogError("invalid_followup_config", "The versioned follow-up configuration is missing.",
                               path=str(path))
        if found is None and writing and create:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            try:
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                pass
            else:
                os.close(fd)
            found = config_file_id(path)
            if found is None:
                raise WorklogError("invalid_followup_config", "Follow-up configuration disappeared during setup.",
                                   path=str(path))
        db = connect(path, "rw" if writing else "ro") if found is not None else None
    except OSError as exc:
        raise WorklogError("followup_config_failed", "Cannot open the local follow-up configuration.",
                           path=str(path), reason=str(exc)) from exc
    if db is None:
        yield None
        return
    with ExitStack() as update_guard, closing(db), db:
        require_config_file(path, found)
        db.execute("BEGIN IMMEDIATE" if writing else "BEGIN")
        if changing:
            update_guard.enter_context(business_write())
        require_config_file(path, found)
        version = schema_version(db)
        if version == 0 and not db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
            if read_config_format(path) is not None:
                raise WorklogError("invalid_followup_config", "The versioned follow-up configuration is empty.",
                                   path=str(path))
            # A concurrent first writer may have reserved the file but not committed its schema.
            if not (writing and create):
                yield None
                return
            db.execute("CREATE TABLE authorizations (project_id TEXT NOT NULL, data_generation TEXT NOT NULL,"
                       " PRIMARY KEY (project_id, data_generation))")
            db.execute("CREATE TABLE directory_bindings (work_dir TEXT PRIMARY KEY NOT NULL,"
                       " project_path TEXT NOT NULL, project_id TEXT NOT NULL, data_generation TEXT NOT NULL,"
                       " work_device INTEGER NOT NULL, work_inode INTEGER NOT NULL)")
            db.execute("PRAGMA user_version = 1")
        require_config_format(db, path, found, migrating=migrating)
        yield db
        # Dependent project saves and migration check identity at their own
        # commit boundary. A post-commit check could obscure their result.
        if expected_id is CONFIG_ID_UNSET:
            require_config_file(path, found)


def migrate_config(*, before_upgrade=None, after_upgrade=None):
    """Upgrade the installed configuration and capture its new version under the migration lock."""
    path = config_path()
    file_id = config_file_id(path)
    with config_transaction(writing=True, create=False, expected_id=file_id, migrating=True) as db:
        if db is None:
            return
        marker = read_config_format(path)
        ready = config_format_value(file_id, "ready")
        if marker == ready:
            return
        pending = config_format_value(file_id, "migrating")
        upgraded = None
        if schema_version(db) == 1:
            if before_upgrade:
                before_upgrade(db)
            if marker is None:
                write_config_format(path, pending)
            try:
                db.execute("ALTER TABLE authorizations ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1"
                           " CHECK (enabled IN (0,1))")
                db.execute("ALTER TABLE authorizations ADD COLUMN authorization_version TEXT NOT NULL DEFAULT ''")
                db.execute("ALTER TABLE directory_bindings ADD COLUMN binding_version TEXT NOT NULL DEFAULT ''")
                db.execute("UPDATE authorizations SET authorization_version = lower(hex(randomblob(16)))")
                db.execute("UPDATE directory_bindings SET binding_version = lower(hex(randomblob(16)))")
                db.execute(
                    "INSERT OR IGNORE INTO authorizations (project_id, data_generation, enabled, authorization_version)"
                    " SELECT project_id, data_generation, 0, lower(hex(randomblob(16)))"
                    " FROM directory_bindings GROUP BY project_id, data_generation"
                )
                db.execute("PRAGMA user_version = 2")
                require_config_file(path, file_id)
                require_config_format(db, path, file_id, migrating=True)
                if after_upgrade:
                    upgraded = after_upgrade(db)
                db.commit()
            except (OSError, sqlite3.Error, WorklogError):
                # Clear the pending mark only when this transaction is still
                # able to roll back. A possibly committed migration is retried
                # explicitly on the same database and never reopened as v1.
                if db.in_transaction and config_file_id(path) == file_id and read_config_format(path) == pending:
                    config_format_path(path).unlink()
                raise
        require_config_file(path, file_id)
        write_config_format(path, ready)
        return upgraded


def read_restore_state(db_path, project):
    """Read and validate the project-wide marker without creating it."""
    path = db_path.resolve().with_name("restore-state.json")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        with os.fdopen(os.open(path, flags), "rb") as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise ValueError("Marker must be a regular file.")
            state = json.load(source, object_pairs_hook=unique_keys)
        version = state["restore_version"]
        if (set(state) != {"project_id", "data_generation", "restore_version", "state"}
                or any(state[key] != project[key] for key in ("project_id", "data_generation"))
                or not isinstance(version, str) or str(UUID(version)) != version
                or state["state"] not in ("restoring", "ready")):
            raise ValueError("Restore marker fields or project identity are invalid.")
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
        raise WorklogError("invalid_restore_state", "Check the project's restore state before writing.",
                           path=str(path)) from exc
    return state


def read_restore_version(db_path, project):
    state = read_restore_state(db_path, project)
    if state is None:
        return None
    if state["state"] == "restoring":
        raise WorklogError("project_restoring", "The project is being restored. Wait for recovery before writing.")
    return state["restore_version"]


def require_restore_authority(restore_version, requested_version):
    if restore_version != requested_version:
        raise WorklogError("restore_version_changed", "Read the current restore version before starting a new operation.")


def database_file_id(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or path.resolve(strict=True) != path:
        raise WorklogError("project_file_changed", "Use the original project database path without file aliases.")
    return directory_id(info)


def require_database_file(path, expected):
    try:
        actual = database_file_id(path)
    except OSError as exc:
        raise WorklogError("project_file_changed", "The project database path changed before commit.") from exc
    if actual != expected:
        raise WorklogError("project_file_changed", "The project database path changed before commit.")


def require_database_target(path, project, file_id, restored_version):
    require_database_file(path, file_id)
    if read_restore_version(path, project) != restored_version:
        raise WorklogError("restore_version_changed", "The project was restored. Read the project again before writing.")


def work_root(path):
    if not path:
        raise WorklogError("invalid_project_path", "Select the exact work directory explicitly.")
    root = canonical_root(path)
    try:
        info = os.stat(root)
    except (FileNotFoundError, NotADirectoryError):
        info = None
    if info is None or not stat.S_ISDIR(info.st_mode):
        raise WorklogError("invalid_project_path", "The work directory must be an existing directory.", path=root)
    if sys.platform == "darwin":
        import fcntl

        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            # F_GETPATH returns the filesystem's spelling, including on case-insensitive volumes.
            name = fcntl.fcntl(fd, getattr(fcntl, "F_GETPATH", 50), bytes(1024))
            root = os.fsdecode(name.split(b"\0", 1)[0])
            info = os.fstat(fd)
        finally:
            os.close(fd)
    return root, directory_id(info)


def directory_id(info):
    return info.st_dev, info.st_ino


def require_work_dir(root, expected):
    try:
        info = os.lstat(root)
    except (FileNotFoundError, NotADirectoryError):
        info = None
    if info is None or not stat.S_ISDIR(info.st_mode) or directory_id(info) != expected:
        raise WorklogError("work_directory_changed", "The work directory has changed. Preview and confirm it again.",
                           path=root)


def selected_project(project_path, work_dir):
    if work_root(project_path)[0] != project_path:
        raise WorklogError("invalid_project_path", "The management project path has changed.", path=project_path)
    project = read_identity(project_path)
    if project_path != work_dir:
        projects = read_registry(registry_path())
        entries = [projects[project_path]] if project_path in projects else []
        if not entries and sys.platform == "darwin":
            project_info = os.stat(project_path)
            for path, entry in projects.items():
                try:
                    same_directory = os.path.samestat(os.lstat(path), project_info)
                except OSError:
                    continue
                if same_directory and canonical_root(path) == path:
                    entries.append(entry)
        if not entries:
            raise WorklogError("project_not_registered", "Register the management project before binding a separate directory.",
                               path=project_path)
        for entry in entries:
            require_project_id(project, entry["project_id"])
    return project


def instruction_file(work_dir):
    return Path(work_dir) / "AGENTS.md"


def unfinished_markdown_block(lines):
    fence, html_end = "", ""
    for line in lines:
        if html_end:
            if html_end in line.lower():
                html_end = ""
            continue
        match = FENCE.match(line)
        if fence:
            if match and match[1].startswith(fence) and not match[2].strip():
                fence = ""
            continue
        if match and (match[1][0] == "~" or "`" not in match[2]):
            fence = match[1]
        else:
            tag = RAW_HTML.match(line)
            if tag:
                closing_tag = f"</{tag[1].lower()}>"
                if closing_tag not in line.lower():
                    html_end = closing_tag
            elif len(line) - len(line.lstrip(" ")) <= 3:
                markup = line.lstrip(" ").lower()
                for opening, closing in HTML_DELIMITERS:
                    if markup.startswith(opening):
                        if closing not in markup[len(opening):]:
                            html_end = closing
                        break
    return bool(fence or html_end)


def read_instruction_bytes(path, info):
    if not stat.S_ISREG(info.st_mode):
        raise WorklogError("invalid_followup_instructions", "AGENTS.md must be a regular file.", path=str(path))
    # A workspace file can be replaced while the config writer is locked.
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as source:
        opened = os.fstat(source.fileno())
        if os.name == "nt" and hasattr(info, "st_birthtime_ns") and hasattr(opened, "st_birthtime_ns"):
            # Windows lstat and fstat can report creation and change time respectively
            # as ctime. Compare explicit creation times only across these two sources.
            same_version = (os.path.samestat(info, opened) and info.st_size == opened.st_size
                            and info.st_mtime_ns == opened.st_mtime_ns
                            and info.st_birthtime_ns == opened.st_birthtime_ns)
        else:
            same_version = file_version(opened) == file_version(info)
        if not stat.S_ISREG(opened.st_mode) or not same_version:
            raise WorklogError("invalid_followup_instructions", "AGENTS.md changed before it could be read.",
                               path=str(path))
        content = source.read()
        if os.name == "nt" and file_version(os.fstat(source.fileno())) != file_version(opened):
            raise WorklogError("invalid_followup_instructions", "AGENTS.md changed while reading.", path=str(path))
    if os.name == "nt" and file_version(path.lstat()) != file_version(info):
        raise WorklogError("invalid_followup_instructions", "AGENTS.md changed while reading.", path=str(path))
    return content


def instruction_state(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return b"", None, False
    content = read_instruction_bytes(path, info)
    try:
        markdown = content.decode("utf-8-sig").replace("\r\n", "\n")
    except UnicodeDecodeError as exc:
        raise WorklogError("invalid_followup_instructions", "AGENTS.md must use UTF-8 text.", path=str(path)) from exc
    if "\0" in markdown or "\r" in markdown:
        raise WorklogError("invalid_followup_instructions", "AGENTS.md must use UTF-8 text with LF or CRLF lines.",
                           path=str(path))
    lines = markdown.split("\n")
    if START not in content and END not in content:
        if unfinished_markdown_block(lines):
            raise WorklogError("invalid_followup_instructions", "Close the Markdown code or HTML block in AGENTS.md.",
                               path=str(path))
        return content, info, False
    marker = START.decode()
    if content.count(START) == 1 and content.count(END) == 1 and marker in lines:
        start = lines.index(marker)
        if (start == 0 or not lines[start - 1].strip()) and not unfinished_markdown_block(lines[:start]):
            for instructions in (INSTRUCTIONS, PROPOSAL_INSTRUCTIONS, PREVIOUS_INSTRUCTIONS, LEGACY_INSTRUCTIONS):
                managed = instructions.decode().splitlines()
                if lines[start:start + len(managed)] == managed:
                    return content, info, True
    raise WorklogError("invalid_followup_instructions", "AGENTS.md needs one intact workLog section outside Markdown code or HTML blocks.",
                       path=str(path))


def describe_instructions(path):
    try:
        content, _, ready = instruction_state(path)
        template = "missing"
        if ready:
            template = "current" if INSTRUCTIONS.rstrip(b"\n") in content.replace(b"\r\n", b"\n") else "legacy"
        return {"instructions_ready": ready, "instructions_template": template}
    except (OSError, WorklogError) as exc:
        return {"instructions_ready": False, "instructions_error": str(exc)}


@contextmanager
def locked_work_dir(work_dir, expected):
    if os.name == "nt":
        import msvcrt

        # Windows cannot flock a directory. Keep the same lock file across replacements.
        lock_path = Path(work_dir) / ".worklog-followup.lock"
        with lock_path.open("a+b") as lock:
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            require_work_dir(work_dir, expected)
            yield None
    else:
        import fcntl

        fd = os.open(work_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            if directory_id(os.fstat(fd)) != expected:
                raise WorklogError("work_directory_changed", "The work directory has changed. Preview and confirm it again.",
                                   path=work_dir)
            require_work_dir(work_dir, expected)
            yield fd
        finally:
            os.close(fd)


def copy_instruction_permissions(path, output, info):
    if sys.platform != "darwin":
        Path(output.name).chmod(stat.S_IMODE(info.st_mode))
        return
    import ctypes

    source = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        if file_version(os.fstat(source)) != file_version(info):
            raise WorklogError("followup_instructions_changed", "AGENTS.md changed during setup. Retry after reviewing it.",
                               path=str(path))
        copy_security = 3  # COPYFILE_STAT | COPYFILE_ACL from macOS copyfile.h.
        fcopyfile = ctypes.CDLL(None, use_errno=True).fcopyfile
        if fcopyfile(source, output.fileno(), None, copy_security) != 0:
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error), str(path))
        copied = os.fstat(output.fileno())
        if (copied.st_uid, copied.st_gid, stat.S_IMODE(copied.st_mode)) != (
                info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)):
            raise WorklogError("invalid_followup_instructions", "Cannot preserve the access permissions on AGENTS.md.",
                               path=str(path))
    finally:
        os.close(source)


def write_instruction_file(path, content, info, work_fd, expected, *, replacement=None, instructions=INSTRUCTIONS):
    newline = b"\r\n" if b"\r\n" in content else b"\n"
    separator = b""
    if content and not content.endswith(newline * 2):
        separator = newline if content.endswith(newline) else newline * 2
    require_work_dir(str(path.parent), expected)
    with TemporaryDirectory(prefix=".worklog-agents-", dir=path.parent) as staging:
        temporary = Path(staging) / path.name
        with temporary.open("xb") as output:
            output.write(replacement if replacement is not None
                         else content + separator + instructions.replace(b"\n", newline))
            output.flush()
            if info is not None:
                copy_instruction_permissions(path, output, info)
            os.fsync(output.fileno())
        require_work_dir(str(path.parent), expected)
        destination = path if work_fd is None else path.name
        if info is None:
            try:
                os.link(temporary, destination, dst_dir_fd=work_fd)
            except FileExistsError as exc:
                raise WorklogError("followup_instructions_changed", "AGENTS.md was created during setup. Retry after reviewing it.",
                                   path=str(path)) from exc
            return
        try:
            current = path.lstat()
            unchanged = file_version(current) == file_version(info)
            if unchanged and os.name == "nt":
                # Equal-length edits can preserve every path timestamp on Windows.
                unchanged = read_instruction_bytes(path, current) == content
        except (FileNotFoundError, WorklogError):
            unchanged = False
        if not unchanged:
            raise WorklogError("followup_instructions_changed", "AGENTS.md changed during setup. Retry after reviewing it.",
                               path=str(path))
        os.replace(temporary, destination, dst_dir_fd=work_fd)


def file_version(info):
    if info is None:
        return None
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def binding_for(db, work_dir, expected):
    if db is None:
        return None
    exact = None
    for binding in db.execute(
            "SELECT *"
            " FROM directory_bindings WHERE work_dir = ? OR (work_device = ? AND work_inode = ?)"
            " ORDER BY (work_dir = ?) DESC", (work_dir, *expected, work_dir)):
        if binding["work_dir"] == work_dir:
            exact = binding
            if (binding["work_device"], binding["work_inode"]) == expected:
                return binding
        else:
            try:
                if work_root(binding["work_dir"]) == (work_dir, expected):
                    return binding
            except (OSError, WorklogError):
                continue
    return exact


def bound_project(work_dir, binding):
    require_work_dir(work_dir, (binding["work_device"], binding["work_inode"]))
    project = selected_project(binding["project_path"], work_dir)
    require_project(project, binding["project_id"], binding["data_generation"])
    return project


def binding_target(binding):
    return tuple(binding[field] for field in BINDING_TARGET_FIELDS)


def check_binding(db, work_dir, target, replace_binding=None):
    binding = binding_for(db, work_dir, target[-2:])
    if binding is None:
        if replace_binding is not None:
            raise WorklogError("followup_binding_conflict", "The binding displayed for replacement no longer exists.")
        return binding
    current = binding_target(binding)
    if current == target or replace_binding is not None and current[:3] == replace_binding:
        return binding
    if replace_binding is not None:
        raise WorklogError("followup_binding_conflict", "The binding changed. Review the current binding again.")
    try:
        bound_project(work_dir, binding)
    except WorklogError as exc:
        if exc.code not in STALE_BINDING:
            raise
        # An explicitly confirmed target may repair a stale binding.
        return binding
    raise WorklogError("followup_binding_conflict", "The work directory is already bound to another valid project.",
                       binding=dict(binding))


def status_in_config(db, work_dir):
    """Check the binding, project identity and grant within the caller's transaction."""
    work_dir, expected = work_root(work_dir)
    path = instruction_file(work_dir)
    state = {"work_dir": work_dir, "instructions_path": str(path), "project": None,
             "enabled": False, "instructions_ready": False, "can_write": False}
    binding = binding_for(db, work_dir, expected)
    if binding is None:
        return None, {**state, "reason": "binding_missing"}
    try:
        project = bound_project(work_dir, binding)
    except (OSError, sqlite3.Error, WorklogError) as exc:
        return None, {**state, "reason": "binding_invalid", "binding": dict(binding), "detail": str(exc)}
    grant = db.execute("SELECT * FROM authorizations WHERE project_id = ? AND data_generation = ?",
                       (project["project_id"], project["data_generation"])).fetchone()
    versioned = schema_version(db) == 2
    enabled = grant is not None and (not versioned or bool(grant["enabled"]))
    state.update(project={"path": binding["project_path"], **project}, enabled=enabled)
    if versioned:
        state.update(binding_version=binding["binding_version"],
                     authorization_version=grant["authorization_version"] if grant is not None else None)
        if not all(isinstance(state[key], str) and CONFIG_VERSION_TOKEN.fullmatch(state[key])
                   for key in ("binding_version", "authorization_version")):
            return project, {**state, "reason": "configuration_version_missing"}
    state.update(describe_instructions(path))
    try:
        require_work_dir(work_dir, expected)
    except WorklogError as exc:
        return None, {"work_dir": work_dir, "instructions_path": str(path), "project": None,
                      "enabled": False, "instructions_ready": False, "can_write": False,
                      "reason": "binding_invalid", "detail": str(exc)}
    if "instructions_error" in state:
        return project, {**state, "reason": "instructions_invalid", "detail": state["instructions_error"]}
    if not state["instructions_ready"]:
        return project, {**state, "reason": "instructions_missing"}
    if not os.access(work_dir, os.W_OK):
        return project, {**state, "reason": "work_directory_not_writable"}
    return project, {**state, "can_write": enabled, "reason": "ready" if enabled else "disabled"}


def status(work_dir, *, project_path=None):
    with config_transaction() as db:
        project, result = status_in_config(db, work_dir)
    if project_path is not None:
        expected = work_root(project_path)[0]
        actual = result["project"]["path"] if project else None
        if expected != actual:
            raise WorklogError("project_mismatch", "The work directory does not resolve to the selected management project.",
                               expected_path=expected, actual_path=actual)
    return project, result


def chat_source(*, required=False):
    """Classify the entry before looking at any business JSON."""
    native = {client: os.environ[variable] for client, variable in SESSION_VARIABLES.items()
              if variable in os.environ}
    hosts = set(native)
    if any(os.environ.get(key) for key in ("WORKLOG_CODEX_SKILL", "CODEX_SESSION_ID", "CODEX_SHELL")):
        hosts.add("codex")
    if os.environ.get("OPENCODE") == "1" or os.environ.get("AI_AGENT") == "opencode":
        hosts.add("opencode")
    if os.environ.get("DSH_SHELL") == "1" or os.environ.get("DSH_PTY_SESSION_ID"):
        hosts.add("dsh")
    if os.environ.get("ANTIGRAVITY_ROOT_CONVERSATION_ID"):
        hosts.add("agy")
    if "WORKLOG_CHAT_HOST" in os.environ:
        hosts.add(os.environ["WORKLOG_CHAT_HOST"])
    if not hosts and not required:
        return None
    if len(hosts) == len(native) == 1:
        client, session = next(iter(native.items()))
        if session.strip():
            return client, session
    raise WorklogError("invalid_followup_source", "Use the single native host session that matches the request.")


def chat_provenance():
    client, session_id = chat_source(required=True)
    root_name = ROOT_SESSION_VARIABLES.get(client)
    root = os.environ.get(root_name, "").strip() if root_name else ""
    return {"client": client, "session_id": session_id, "root_session_id": root or None}


def chat_project(config, work_dir, project_path=None):
    """Read only the project authorized by the actual directory binding."""
    project, state = status_in_config(config, work_dir)
    if project is None:
        raise WorklogError("followup_not_authorized", "No valid project binding in the current directory.",
                           reason=state["reason"])
    root = state["project"]["path"]
    if project_path is not None and work_root(project_path)[0] != root:
        raise WorklogError("project_mismatch", "The selected project does not match the current directory binding.")
    path = project_db(root)
    return project, state, path


def affected_bindings(project_path, project_id):
    root = canonical_root(project_path)
    with config_transaction() as config:
        if config is None:
            return []
        return [row["work_dir"] for row in config.execute(
            "SELECT work_dir FROM directory_bindings WHERE project_path = ? AND project_id = ? ORDER BY work_dir",
            (root, project_id),
        )]


def chat_versions(config, state, path, project, source):
    """Bind a read to actual local identities and the session; the token grants no permission."""
    def digest(value):
        return hashlib.sha256(json_text(value).encode()).hexdigest()

    work_dir, work_id = work_root(state["work_dir"])
    binding = digest([source["client"], source["session_id"], work_dir, work_id,
                      state.get("binding_version"), config_file_id(config_path()), str(path),
                      project["project_id"], project["data_generation"], database_file_id(path),
                      read_restore_version(path, project)])
    grant = digest([schema_version(config), state["enabled"], state.get("authorization_version")])
    return binding + "." + grant


def require_chat_versions(config, state, path, project, source, token, *, automatic):
    current = chat_versions(config, state, path, project, source)
    if current.partition(".")[0] != token.partition(".")[0]:
        raise WorklogError("work_directory_changed", "Project or binding changed. Read it again before saving.")
    if automatic and current != token:
        raise WorklogError("followup_not_authorized", "Automatic authorization changed. Read it again before saving.")
    if state["reason"] != "ready" and (automatic or state["reason"] != "disabled"):
        raise WorklogError("followup_not_authorized", "This directory cannot save these records.", reason=state["reason"])
    if any(entry["status"] == "duplicate_project" for entry in
           registered_projects(registry_path(), project_id=project["project_id"])):
        raise WorklogError("project_mismatch", "Multiple registered directories have this project identity.",
                           reason="duplicate_project")
    return current

def preview(project_path, work_dir):
    work_dir, _ = work_root(work_dir)
    project_path, _ = work_root(project_path)
    project = selected_project(project_path, work_dir)
    path = instruction_file(work_dir)
    return project, {"work_dir": work_dir, "project": {"path": project_path, **project},
                     "instructions_path": str(path), **describe_instructions(path)}


MEMORY_START = b"<!-- workLog:memory:start -->"
MEMORY_END = b"<!-- workLog:memory:end -->"
MEMORY_INSTRUCTIONS = b"\n".join((
    MEMORY_START,
    b"## workLog shared memory",
    b"",
    b"Use shared memory when the user asks to resume work or verify earlier project context.",
    b"In Codex and OpenCode, use the installed workLog Skill and its public chat CLI.",
    b"Keep the actual chat directory as the working directory. Use `--chat memory_locate` for project clues,",
    b"and `--chat memory_context` for available memory and effective originals in the current bound project.",
    b"The response indicates whether memory is available. Verify current facts and reasons against original records.",
    b"For a different project, open a session in its bound work directory before reading originals.",
    MEMORY_END,
    b"",
))


def memory_instruction_state(path):
    content, info, _ = instruction_state(path)
    markdown = content.decode("utf-8-sig").replace("\r\n", "\n")
    lines = markdown.split("\n")
    if not unfinished_markdown_block(lines):
        if MEMORY_START not in content and MEMORY_END not in content:
            return content, info, False
        marker = MEMORY_START.decode()
        if content.count(MEMORY_START) == content.count(MEMORY_END) == 1 and marker in lines:
            start = lines.index(marker)
            managed = MEMORY_INSTRUCTIONS.decode().splitlines()
            if ((start == 0 or not lines[start - 1].strip())
                    and not unfinished_markdown_block(lines[:start]) and lines[start:start + len(managed)] == managed):
                return content, info, True
    raise WorklogError("invalid_memory_instructions",
                       "AGENTS.md needs one intact memory section outside Markdown code or HTML blocks.",
                       path=str(path))


def require_memory_binding(db, work_dir, target):
    binding = binding_for(db, work_dir, target[-2:])
    if binding is None or binding_target(binding) != target:
        raise WorklogError("memory_binding_invalid",
                           "Check the work directory binding through the existing followup setup before adding memory instructions.")
    bound_project(work_dir, binding)


def memory_preview(project_path, work_dir):
    work_dir, expected = work_root(work_dir)
    project_path, _ = work_root(project_path)
    project = selected_project(project_path, work_dir)
    path = instruction_file(work_dir)
    target = (project_path, project["project_id"], project["data_generation"], *expected)
    with config_transaction() as db:
        require_memory_binding(db, work_dir, target)
        _, _, ready = memory_instruction_state(path)
    require_work_dir(work_dir, expected)
    return project, {"work_dir": work_dir, "project": {"path": project_path, **project},
                     "instructions_path": str(path), "memory_instructions_ready": ready,
                     "memory_instructions": MEMORY_INSTRUCTIONS.decode()}


def memory_apply(project_path, work_dir, project_id, data_generation):
    work_dir, expected = work_root(work_dir)
    project_path, _ = work_root(project_path)
    path = instruction_file(work_dir)
    target = (project_path, project_id, data_generation, *expected)
    with business_write(), locked_work_dir(work_dir, expected) as work_fd:
        # The existing configuration is locked against a concurrent binding change.
        with config_transaction(writing=True, create=False) as db:
            project = selected_project(project_path, work_dir)
            require_project(project, project_id, data_generation)
            require_memory_binding(db, work_dir, target)
            content, info, ready = memory_instruction_state(path)
            if not ready:
                if not os.access(work_dir, os.W_OK) or info is not None and not os.access(path, os.W_OK):
                    raise WorklogError("invalid_memory_instructions", "AGENTS.md or its directory is not writable.",
                                       path=str(path))
                write_instruction_file(path, content, info, work_fd, expected, instructions=MEMORY_INSTRUCTIONS)
    return project, {"work_dir": work_dir, "project": {"path": project_path, **project},
                     "instructions_path": str(path), "memory_instructions_ready": True,
                     "status": "already_present" if ready else "written"}


def save_authorization(db, project_id, data_generation, enabled):
    if schema_version(db) == 1:
        if enabled:
            return db.execute("INSERT OR IGNORE INTO authorizations VALUES (?, ?)",
                              (project_id, data_generation)).rowcount != 0
        return db.execute("DELETE FROM authorizations WHERE project_id = ? AND data_generation = ?",
                          (project_id, data_generation)).rowcount != 0
    if not enabled:
        return db.execute(
            "UPDATE authorizations SET enabled = 0, authorization_version = ?"
            " WHERE project_id = ? AND data_generation = ? AND enabled = 1",
            (uuid4().hex, project_id, data_generation),
        ).rowcount != 0
    return db.execute(
        "INSERT INTO authorizations (project_id, data_generation, enabled, authorization_version)"
        " VALUES (?, ?, 1, ?) ON CONFLICT (project_id, data_generation) DO UPDATE"
        " SET enabled = 1, authorization_version = excluded.authorization_version"
        " WHERE authorizations.enabled = 0",
        (project_id, data_generation, uuid4().hex),
    ).rowcount != 0


def apply(project_path, work_dir, project_id, data_generation, *, write_instructions, enable, replace_binding=None):
    if not (write_instructions or enable):
        raise WorklogError("invalid_input", "Select --write-instructions, --enable, or both.")
    work_dir, expected = work_root(work_dir)
    project_path, _ = work_root(project_path)
    project = selected_project(project_path, work_dir)
    require_project(project, project_id, data_generation)
    path = instruction_file(work_dir)
    target = (project_path, project_id, data_generation, *expected)
    steps = {"instructions": "not_completed" if write_instructions else "not_requested",
             "binding": "not_completed" if write_instructions else "not_requested",
             "authorization": "not_completed" if enable else "not_requested"}
    result = {"work_dir": work_dir, "project": {"path": project_path, **project},
              "instructions_path": str(path), "steps": steps}
    failed_step = "instructions" if write_instructions else "authorization"
    require_business_writes_enabled()
    try:
        lock = locked_work_dir(work_dir, expected) if write_instructions else nullcontext()
        with business_write(), lock as work_fd:
            if write_instructions:
                # Detect a valid conflicting binding before restoring or appending shared instructions.
                failed_step = "binding"
                try:
                    with config_transaction() as db:
                        check_binding(db, work_dir, target, replace_binding)
                except (OSError, sqlite3.Error, WorklogError) as exc:
                    if isinstance(exc, WorklogError) and exc.code == "followup_binding_conflict":
                        raise
                    # Shared instructions can be completed even when the local config needs repair.
                failed_step = "instructions"
                content, info, ready = instruction_state(path)
                if ready:
                    previous = next((old for old in (PROPOSAL_INSTRUCTIONS, PREVIOUS_INSTRUCTIONS, LEGACY_INSTRUCTIONS)
                                     if old.rstrip(b"\n") in content.replace(b"\r\n", b"\n")), None)
                    if previous:
                        newline = b"\r\n" if b"\r\n" in content else b"\n"
                        old = previous.rstrip(b"\n").replace(b"\n", newline)
                        current = INSTRUCTIONS.rstrip(b"\n").replace(b"\n", newline)
                        replacement = content.replace(old, current, 1)
                        write_instruction_file(path, content, info, work_fd, expected, replacement=replacement)
                        ready = False
                else:
                    write_instruction_file(path, content, info, work_fd, expected)
                steps["instructions"] = "already_present" if ready else "written"

            bind = write_instructions
            if not bind and project_path == work_dir:
                instructions = describe_instructions(path)
                result.update(instructions)
                bind = instructions["instructions_ready"]
            failed_step = "binding" if bind else "authorization"
            if bind:
                steps["binding"] = "not_completed"
            with config_transaction(writing=True) as db:
                require_project(selected_project(project_path, work_dir), project_id, data_generation)
                binding_step = "not_requested"
                if bind:
                    require_work_dir(work_dir, expected)
                    binding = check_binding(db, work_dir, target, replace_binding)
                    if binding is None or binding_target(binding) != target:
                        if schema_version(db) == 1:
                            db.execute("REPLACE INTO directory_bindings VALUES (?, ?, ?, ?, ?, ?)", (work_dir, *target))
                        else:
                            db.execute("REPLACE INTO directory_bindings VALUES (?, ?, ?, ?, ?, ?, ?)",
                                       (work_dir, *target, uuid4().hex))
                            db.execute(
                                "INSERT OR IGNORE INTO authorizations"
                                " (project_id, data_generation, enabled, authorization_version)"
                                " VALUES (?, ?, 0, ?)", (project_id, data_generation, uuid4().hex),
                            )
                        binding_step = "saved"
                    else:
                        binding_step = "already_present"
                if enable:
                    failed_step = "authorization"
                    save_authorization(db, project_id, data_generation, True)
                if bind:
                    require_work_dir(work_dir, expected)
        steps.update(binding=binding_step, authorization="enabled" if enable else "not_requested")
    except (OSError, sqlite3.Error, WorklogError) as exc:
        raise WorklogError("followup_setup_failed", f"Follow-up setup failed at {failed_step}. Review the error and retry.",
                           **result, failed_step=failed_step, reason=str(exc),
                           reason_code=getattr(exc, "code", "storage_error"),
                           reason_details=getattr(exc, "details", {})) from exc
    return project, result


def disable(project_path, project_id, data_generation):
    project_path, _ = work_root(project_path)
    project = read_identity(project_path)
    require_project(project, project_id, data_generation)
    with config_transaction(writing=True) as db:
        require_project(read_identity(project_path), project_id, data_generation)
        removed = save_authorization(db, project_id, data_generation, False)
    return project, {"project": {"path": project_path, **project}, "enabled": False, "revoked": removed}
