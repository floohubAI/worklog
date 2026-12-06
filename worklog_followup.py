"""Per-user follow-up permission and exact work directory bindings."""

from contextlib import closing, contextmanager, nullcontext
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
from tempfile import TemporaryDirectory

from worklog_context import record
from worklog_projects import canonical_root, read_identity, read_registry, registry_path
from worklog_store import WorklogError, connect, metadata, project_db, require_project, require_project_id

START = b"<!-- workLog:followup:start -->"
END = b"<!-- workLog:followup:end -->"
INSTRUCTIONS = b"\n".join((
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
STALE_BINDING = {
    "invalid_project_path", "not_initialized", "project_not_registered",
    "project_mismatch", "generation_mismatch", "work_directory_changed",
}
SESSION_VARIABLES = {
    "codex": "CODEX_THREAD_ID",
    "opencode": "OPENCODE_SESSION_ID",
    "dsh": "DSH_SESSION_ID",
}
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
RAW_HTML = re.compile(r"^ {0,3}<(pre|script|style|textarea)(?:[\s>]|$)", re.IGNORECASE)
HTML_DELIMITERS = (("<!--", "-->"), ("<?", "?>"), ("<![cdata[", "]]>"), ("<!", ">"))


def config_path():
    return registry_path().with_name("followup.sqlite3")


@contextmanager
def config_transaction(*, writing=False, create=True):
    """Hold the write lock through any dependent project record commit."""
    path = config_path()
    try:
        if writing and create:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            try:
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                pass
            else:
                os.close(fd)
        try:
            mode = path.lstat().st_mode
        except FileNotFoundError:
            if writing and create:
                raise
            db = None
        else:
            if not stat.S_ISREG(mode):
                raise WorklogError("invalid_followup_config", "Follow-up configuration must be a regular file.",
                                   path=str(path))
            db = connect(path, "rw" if writing else "ro")
    except OSError as exc:
        raise WorklogError("followup_config_failed", "Cannot open the local follow-up configuration.",
                           path=str(path), reason=str(exc)) from exc
    if db is None:
        yield None
        return
    with closing(db), db:
        db.execute("BEGIN IMMEDIATE" if writing else "BEGIN")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version == 0 and not db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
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
        elif version != 1:
            raise WorklogError("invalid_followup_config", "Unsupported follow-up configuration format.",
                               path=str(path))
        yield db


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


def instruction_state(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return b"", None, False
    if not stat.S_ISREG(info.st_mode):
        raise WorklogError("invalid_followup_instructions", "AGENTS.md must be a regular file.", path=str(path))
    # A workspace file can be replaced while the config writer is locked.
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as source:
        opened = os.fstat(source.fileno())
        if not stat.S_ISREG(opened.st_mode) or file_version(opened) != file_version(info):
            raise WorklogError("invalid_followup_instructions", "AGENTS.md changed before it could be read.",
                               path=str(path))
        content = source.read()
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
    managed = INSTRUCTIONS.decode().splitlines()
    if content.count(START) == 1 and content.count(END) == 1 and managed[0] in lines:
        start = lines.index(managed[0])
        if ((start == 0 or not lines[start - 1].strip()) and lines[start:start + len(managed)] == managed
                and not unfinished_markdown_block(lines[:start])):
            return content, info, True
    raise WorklogError("invalid_followup_instructions", "AGENTS.md needs one intact workLog section outside Markdown code or HTML blocks.",
                       path=str(path))


def describe_instructions(path):
    try:
        return {"instructions_ready": instruction_state(path)[2]}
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


def write_instruction_file(path, content, info, work_fd, expected):
    newline = b"\r\n" if b"\r\n" in content else b"\n"
    separator = b""
    if content and not content.endswith(newline * 2):
        separator = newline if content.endswith(newline) else newline * 2
    require_work_dir(str(path.parent), expected)
    with TemporaryDirectory(prefix=".worklog-agents-", dir=path.parent) as staging:
        temporary = Path(staging) / path.name
        with temporary.open("xb") as output:
            output.write(content + separator + INSTRUCTIONS.replace(b"\n", newline))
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
        except FileNotFoundError:
            current = None
        if file_version(current) != file_version(info):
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
            "SELECT work_dir, project_path, project_id, data_generation, work_device, work_inode"
            " FROM directory_bindings WHERE work_dir = ? OR (work_device = ? AND work_inode = ?)"
            " ORDER BY (work_dir = ?) DESC", (work_dir, *expected, work_dir)):
        if binding["work_dir"] == work_dir:
            exact = binding
            if tuple(binding)[-2:] == expected:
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


def check_binding(db, work_dir, target):
    binding = binding_for(db, work_dir, target[-2:])
    if binding is None or tuple(binding)[1:] == target:
        return binding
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
    enabled = db.execute("SELECT 1 FROM authorizations WHERE project_id = ? AND data_generation = ?",
                         (project["project_id"], project["data_generation"])).fetchone() is not None
    state.update(project={"path": binding["project_path"], **project}, enabled=enabled)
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


def require_automatic_target(config, work_dir, target):
    bound, state = status_in_config(config, work_dir)
    if bound is not None and state["project"]["path"] != target:
        raise WorklogError("project_mismatch", "The work directory does not resolve to the selected management project.",
                           expected_path=target, actual_path=state["project"]["path"])
    if not state["can_write"]:
        raise WorklogError("followup_not_authorized", "Automatic follow-up is unavailable for this work directory.",
                           reason=state["reason"])
    return bound


def automatic_record(project_path, work_dir, request):
    sources = [(client, session) for client, variable in SESSION_VARIABLES.items()
               if (session := os.environ.get(variable))]
    if len(sources) != 1:
        raise WorklogError("invalid_followup_source", "Use the single native host session that matches the request.")
    return automatic_record_from_host(project_path, work_dir, request, sources[0])


def automatic_record_from_host(project_path, work_dir, request, host_source):
    if host_source != (request.get("client"), request.get("session_id")):
        raise WorklogError("invalid_followup_source", "Use the single native host session that matches the request.")
    target, _ = work_root(project_path)
    with config_transaction(writing=True, create=False) as config:
        require_automatic_target(config, work_dir, target)
        with closing(connect(project_db(target), "rw")) as db, db:
            db.execute("BEGIN IMMEDIATE")
            # The project lock may have blocked while the workspace or its instructions changed.
            bound = require_automatic_target(config, work_dir, target)
            project = metadata(db)
            require_project(project, bound["project_id"], bound["data_generation"])
            return project, record(db, project, request, automatic=True)


def preview(project_path, work_dir):
    work_dir, _ = work_root(work_dir)
    project_path, _ = work_root(project_path)
    project = selected_project(project_path, work_dir)
    path = instruction_file(work_dir)
    return project, {"work_dir": work_dir, "project": {"path": project_path, **project},
                     "instructions_path": str(path), **describe_instructions(path)}


def apply(project_path, work_dir, project_id, data_generation, *, write_instructions, enable):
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
    try:
        lock = locked_work_dir(work_dir, expected) if write_instructions else nullcontext()
        with lock as work_fd:
            if write_instructions:
                # Detect a valid conflicting binding before restoring or appending shared instructions.
                failed_step = "binding"
                try:
                    with config_transaction() as db:
                        check_binding(db, work_dir, target)
                except (OSError, sqlite3.Error, WorklogError) as exc:
                    if isinstance(exc, WorklogError) and exc.code == "followup_binding_conflict":
                        raise
                    # Shared instructions can be completed even when the local config needs repair.
                failed_step = "instructions"
                content, info, ready = instruction_state(path)
                if not ready:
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
                    binding = check_binding(db, work_dir, target)
                    if binding is None or tuple(binding)[1:] != target:
                        db.execute("REPLACE INTO directory_bindings VALUES (?, ?, ?, ?, ?, ?)", (work_dir, *target))
                        binding_step = "saved"
                    else:
                        binding_step = "already_present"
                if enable:
                    failed_step = "authorization"
                    db.execute("INSERT OR IGNORE INTO authorizations VALUES (?, ?)", (project_id, data_generation))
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
        removed = db.execute("DELETE FROM authorizations WHERE project_id = ? AND data_generation = ?",
                             (project_id, data_generation)).rowcount != 0
    return project, {"project": {"path": project_path, **project}, "enabled": False, "revoked": removed}
