"""读取当前聊天或本机登记中的 workLog 项目。"""

from collections import defaultdict
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
import sqlite3
from uuid import UUID

from materials import collect_materials, history_materials
from worklog_context import inspect
from worklog_followup import database_file_id, directory_id, read_restore_version, require_database_target
from worklog_projects import read_registry, registered_projects, registry_path
from worklog_update_guard import blocked, directory as update_directory
from worklog_store import (
    ENTRY_FIELDS, SCHEMA_VERSION, TERMINAL_TASK_STATES, WorklogError, connect, json_text,
    effective_blockers, effective_todos, entry_query, latest_entry, metadata, project_db, require_project_id,
    run_history, schema_version, task_row,
)
from worklog_summaries import dashboard_category, latest_work_update, project_tasks, task_summary, tasks_sql


class PanelError(Exception):
    def __init__(self, message, code="unavailable"):
        super().__init__(message)
        self.code = code


class UnsupportedSchema(PanelError):
    def __init__(self, version):
        self.version = version
        if 0 < version < SCHEMA_VERSION:
            help_text = "在 macOS 上，可从 workLog 更新详情选择已登记项目并确认升级。也可使用 CLI 的 backup 和 upgrade。"
        else:
            help_text = "请核对项目库版本，并使用与它兼容的插件和 CLI／Skill。"
        super().__init__(
            f"项目数据库 schema 为 {version}，当前支持 schema {SCHEMA_VERSION}。{help_text}",
            "unsupported_schema",
        )


def locate_project(cwd):
    registered = read_registry(registry_path())
    cwd = cwd.resolve()
    for root in (cwd, *cwd.parents):
        if str(root) in registered:
            return root, registered[str(root)]["project_id"]
        if project_db(root).is_file():
            return root, None
        if (root / ".git").exists():
            break
    raise PanelError("当前聊天未找到 workLog 项目。请从项目目录建立本地聊天。", "not_initialized")


@contextmanager
def open_project(root, expected_id=None):
    if root.resolve() != root:
        raise PanelError("项目目录已变化。请核对实际目录和 workLog 登记后刷新。", "invalid_project_path")
    database = project_db(root)
    if not database.is_file() or database.resolve() != database:
        raise PanelError("workLog 数据库不可用。请核对项目目录中的数据库后刷新。", "invalid_database")
    with closing(connect(database, "ro")) as db, db:
        db.execute("BEGIN")
        version = schema_version(db)
        if version != SCHEMA_VERSION:
            raise UnsupportedSchema(version)
        project = metadata(db)
        if expected_id is not None:
            require_project_id(project, expected_id)
        yield db, project



def task_card(db, task, stored):
    task_id = task["task_id"]
    handoff = latest_entry(db, task_id, "HANDOFF")
    progress = latest_work_update(db, task_id)
    next_record = progress if task["status"] not in TERMINAL_TASK_STATES else None
    return {
        "id": task_id,
        "number": task["number"],
        "title": task["title"],
        "status": task["display_status"],
        "lifecycle": task["status"],
        "blocked": task["blocked"],
        "priority": task["priority"],
        "revision": stored["revision"],
        "pausedFromStatus": stored["paused_from_status"],
        "tags": task["tags"],
        "updatedAt": task["updated_at"],
        "progress": {
            "summary": progress["summary"], "at": progress["recorded_at"],
            "client": progress["client"], "sessionId": progress["session_id"],
        } if progress else None,
        "nextStep": next_record["next_step"] if next_record else None,
        "handoff": {
            "id": handoff["entry_id"], "summary": handoff["summary"], "at": handoff["recorded_at"],
            "client": handoff["client"], "sessionId": handoff["session_id"], "nextStep": handoff["next_step"],
        } if handoff else None,
    }



def project_view(root, expected_id=None, *, dashboard=False, bindings=None):
    database = project_db(root)
    file_id = database_file_id(database) if bindings is not None and database.is_file() else None
    root_id = directory_id(root.stat()) if file_id is not None else None
    with open_project(root, expected_id) as (db, project):
        stored = {row["task_id"]: row for row in db.execute(
            "SELECT task_id, revision, paused_from_status FROM tasks"
        )}
        database = project_db(root)
        view = {
            "state": "ready",
            "id": project["project_id"],
            "generation": project["data_generation"],
            "materialActions": True,
            "projectName": project["name"],
            "path": str(root),
            "writable": os.access(database, os.W_OK) and os.access(database.parent, os.W_OK | os.X_OK),
            "tasks": [task_card(db, task, stored[task["task_id"]]) for task in project_tasks(db)],
        }
        archived = {"DONE": [], "CANCELLED": []}
        for task in map(task_summary, db.execute(
            tasks_sql(db) + " WHERE archived = 1 AND status IN ('DONE', 'CANCELLED') ORDER BY number"
        )):
            archived[task["status"]].append({**task_card(db, task, stored[task["task_id"]]), "archived": True})
        view.update(archivedCompleted=archived["DONE"], archivedCancelled=archived["CANCELLED"])
        if dashboard:
            counts = dict.fromkeys(("done", "pending", "blocked"), 0)
            for task in (*view["tasks"], *archived["DONE"]):
                category = dashboard_category(task["lifecycle"], task["blocked"])
                if category is not None:
                    counts[category] += 1
            view["counts"] = counts
        if bindings is not None:
            try:
                restored = read_restore_version(database, project)
                require_database_target(database, project, file_id, restored)
                if directory_id(root.stat()) != root_id:
                    raise WorklogError("stale_view", "The project directory changed while reading.")
            except WorklogError as error:
                view.update(writable=False, writeBlocked=error.code)
            else:
                bindings[project["project_id"]] = {
                    "root": str(root), "rootFile": list(root_id),
                    "file": list(file_id), "generation": project["data_generation"], "restore": restored,
                }
        return view, project_key(project)


def view_project(cwd, *, bindings=None):
    return project_view(*locate_project(cwd), bindings=bindings)


def view_dashboard(*, weekly=None, daily=None, bindings=None):
    registry = registry_path()
    try:
        registered = registered_projects(registry)
    except WorklogError:
        raise PanelError("workLog 项目登记格式有误。请检查登记文件后刷新。", "invalid_registry") from None
    except OSError:
        raise PanelError("无法访问 workLog 项目登记。请检查文件读取权限后刷新。", "registry_unreadable") from None

    projects = []
    for item in registered:
        path, expected_id = item["path"], item["project_id"]
        root = Path(path)
        try:
            if item["status"] == "duplicate_project":
                raise PanelError("多个登记目录读取到相同项目 ID。请核对项目登记后刷新。", "duplicate_project")
            view, _ = project_view(root, expected_id, dashboard=True, bindings=bindings)
        except READ_ERRORS as error:
            view = {**unavailable(error), "id": expected_id, "path": path,
                    "projectName": item.get("name") or root.name or path, "writable": False}
        projects.append(view)
    totals = dict.fromkeys(("done", "pending", "blocked"), 0)
    for view in projects:
        if view["state"] == "ready":
            for key in totals:
                totals[key] += view["counts"][key]
    return {"state": "ready", "projects": projects, "totals": totals,
            "readAt": datetime.now(timezone.utc).isoformat(), "weekly": weekly, "daily": daily}


def registered_target(root, expected_project):
    registered = read_registry(registry_path())
    item = registered.get(str(root))
    if item is None or item["project_id"] != expected_project[0]:
        raise PanelError("项目登记已变化。请刷新 Dashboard 后再试。", "project_mismatch")



def dashboard_target(project_id):
    if project_id is None:
        raise PanelError("请先在 Dashboard 选择项目。", "project_mismatch")
    candidates = registered_projects(registry_path(), project_id=project_id)
    if any(item["status"] == "duplicate_project" for item in candidates):
        raise PanelError("多个登记目录读取到相同项目 ID。请核对项目登记后刷新。", "duplicate_project")
    available = [item for item in candidates if item["status"] == "available"]
    if len(available) != 1:
        raise PanelError("此项目当前不可用。请先刷新 Dashboard。", "project_mismatch")
    root = Path(available[0]["path"])
    with open_project(root, project_id) as (_, project):
        return root, project_key(project)


STALE_VIEW = "项目或视图已变化。请重新打开面板后确认本次操作。"


def panel_view_path(view_id):
    try:
        if str(UUID(view_id)) != view_id:
            raise ValueError
    except (ValueError, AttributeError, TypeError):
        raise PanelError(STALE_VIEW, "stale_view") from None
    return registry_path().with_name("panel-task-views") / view_id


@contextmanager
def panel_view_lock(folder):
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with os.fdopen(os.open(folder / ".lock", os.O_CREAT | os.O_RDWR, 0o600), "r+b") as lock:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def open_panel_view(source, directory):
    path = panel_view_path(source[1])
    with panel_view_lock(path.parent):
        if path.exists():
            raise PanelError(STALE_VIEW, "stale_view")
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w",
                       encoding="utf-8") as output:
            output.write(json_text({
                "source": list(source), "initial_directory": str(directory) if directory else None,
                "projects": {},
            }))


def read_panel_view(source, *, allow_closed=False):
    try:
        path = panel_view_path(source[1])
        record = json.loads(path.read_text(encoding="utf-8"))
        if (record["source"] != list(source) or not isinstance(record["projects"], dict)
                or (record.get("closed") and not allow_closed)):
            raise ValueError("Invalid panel view.")
        return record
    except (KeyError, OSError, TypeError, ValueError):
        raise PanelError(STALE_VIEW, "stale_view") from None


def close_panel_view(source):
    path = panel_view_path(source[1])
    with panel_view_lock(path.parent):
        if path.exists():
            record = read_panel_view(source, allow_closed=True)
            if not record.get("closed"):
                # The compact marker prevents a late open from reactivating this view ID.
                path.write_text(json_text({"source": list(source), "projects": {}, "closed": True}), encoding="utf-8")


def bind_task_view(data, bindings, source, *, dashboard):
    path = panel_view_path(source[1])
    projects = data["projects"] if dashboard else [data]
    with panel_view_lock(path.parent):
        record = read_panel_view(source)
        initial_targets = record["projects"]
        for view in projects:
            if view["state"] != "ready":
                continue
            project_id = view["id"]
            binding = bindings.get(project_id)
            if binding is None or (
                (project_id in initial_targets and initial_targets[project_id] != binding)
                or (not dashboard and initial_targets and project_id not in initial_targets)
            ):
                label = {key: view[key] for key in ("id", "path", "projectName")}
                view.clear()
                view.update(label, **unavailable(PanelError(STALE_VIEW, "stale_view")), writable=False)
                continue
            initial_targets[project_id] = binding
            if blocked(update_directory()):
                view.update(writable=False, writeBlocked="update_verification_pending")
        # Keep the original data identity for every project ever displayed by this view.
        # A refresh may add targets but cannot rebind an existing card to a different database.
        file = NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, prefix=".view-", delete=False)
        temporary = Path(file.name)
        try:
            with file:
                file.write(json_text(record))
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
    data["taskViewId"] = source[1]
    if dashboard:
        counts = dict.fromkeys(("done", "pending", "blocked"), 0)
        for view in projects:
            if view["state"] == "ready":
                for key in counts:
                    counts[key] += view["counts"][key]
        data["totals"] = counts


def project_choices():
    projects = []
    for item in registered_projects(registry_path()):
        if item["status"] != "available":
            continue
        root = Path(item["path"])
        try:
            with open_project(root, item["project_id"]) as (_, info):
                projects.append({"id": info["project_id"], "name": info["name"], "path": str(root)})
        except READ_ERRORS:
            continue
    return projects


def view_panel_project(source, project_id=None):
    record = read_panel_view(source)
    bindings = {}
    if record["projects"]:
        if project_id is not None:
            raise PanelError(STALE_VIEW, "stale_view")
        selected, binding = next(iter(record["projects"].items()))
        root = Path(binding["root"])
    elif project_id is not None:
        root, (selected, _) = dashboard_target(project_id)
    else:
        directory = record.get("initial_directory")
        if not directory:
            return {"state": "project_required", "projects": project_choices()}
        try:
            root, selected = locate_project(Path(directory))
        except PanelError as error:
            if error.code != "not_initialized":
                raise
            return {"state": "project_required", "projects": project_choices()}
    data, _ = project_view(root, selected, bindings=bindings)
    try:
        require_sidebar_target(root, data["id"])
    except PanelError as error:
        if error.code == "duplicate_project" and not record["projects"] and project_id is None:
            return {"state": "project_required", "projects": project_choices()}
        raise
    bind_task_view(data, bindings, source, dashboard=False)
    data["projectChoices"] = project_choices()
    return data


def require_sidebar_target(root, project_id):
    known = read_registry(registry_path())
    if str(root) in known:
        if dashboard_target(project_id)[0] != root:
            raise PanelError(STALE_VIEW, "stale_view")
    elif any(item["project_id"] == project_id for item in known.values()):
        raise PanelError("多个目录读取到相同项目 ID。请核对项目登记。", "duplicate_project")


def task_view_target(view_id, project_id, source):
    dashboard = source[0].endswith("-dashboard")
    if (dashboard and project_id is None) or (not dashboard and project_id is not None):
        raise PanelError("请选择此面板关联的项目。", "project_mismatch")
    try:
        if view_id != source[1]:
            raise ValueError("View belongs to a different panel.")
        targets = read_panel_view(source)["projects"]
        if not dashboard and len(targets) != 1:
            raise ValueError("Invalid sidebar target.")
        selected = project_id if dashboard else next(iter(targets))
        if dashboard and selected not in targets:
            raise PanelError("请选择此面板关联的项目。", "project_mismatch")
        binding = targets[selected]
        root = Path(binding["root"])
        expected = selected, binding["generation"]
        database = project_db(root)
    except (KeyError, OSError, TypeError, ValueError, WorklogError):
        raise PanelError(STALE_VIEW, "stale_view") from None

    def guard(db_path, project):
        try:
            if read_panel_view(source)["projects"].get(selected) != binding:
                raise ValueError("The panel was closed or changed.")
            if dashboard:
                if dashboard_target(selected) != (root, expected):
                    raise ValueError("The Dashboard registry changed.")
            else:
                require_sidebar_target(root, selected)
            if db_path != database or project_key(project) != expected:
                raise ValueError("The project identity changed.")
            if list(directory_id(root.stat())) != binding["rootFile"]:
                raise ValueError("The project directory changed.")
            require_database_target(database, project, tuple(binding["file"]), binding["restore"])
            return tuple(binding["file"])
        except (KeyError, OSError, TypeError, ValueError, PanelError, WorklogError):
            raise WorklogError("stale_view", STALE_VIEW) from None

    with open_project(root, selected) as (_, project):
        guard(database, project)
    return root, expected, guard


def project_key(project):
    return project["project_id"], project["data_generation"]


@contextmanager
def task_reader(cwd, task_id, expected_project, *, exact=False, archived_completed=False, archived_history=False):
    root, registered_id = (cwd, expected_project[0]) if exact else locate_project(cwd)
    with open_project(root, registered_id) as (db, project):
        if project_key(project) != expected_project:
            raise PanelError("当前项目数据已更换，请刷新任务列表后再试。", "project_mismatch")
        try:
            task = task_row(db, task_id)
        except WorklogError as error:
            if error.code == "task_not_found":
                raise PanelError("这项任务已变化或不可用，请刷新任务列表后再试。") from error
            raise
        can_read_archive = archived_history and task["status"] in TERMINAL_TASK_STATES
        if task["archived"] and not (can_read_archive or (archived_completed and task["status"] == "DONE")):
            raise PanelError("这项任务已归档，请刷新任务列表。")
        yield db, task, root


def read_handoff(cwd, task_id, entry_id, expected_project, *, exact=False, archived_completed=False):
    with task_reader(cwd, task_id, expected_project, exact=exact, archived_completed=archived_completed,
                     archived_history=True) as (db, _, _root):
        handoff = latest_entry(db, task_id, "HANDOFF")
        if not handoff or handoff["entry_id"] != entry_id:
            raise PanelError("这条交接已变化或不可用，请刷新任务列表后再试。")
        row = db.execute("SELECT body_md FROM entries WHERE task_id = ? AND entry_id = ? AND kind = 'HANDOFF'",
                         (task_id, entry_id)).fetchone()
        body, next_step = row["body_md"], handoff["next_step"]
        return {"state": "ready", "body": body, "nextStep": next_step,
                "materials": history_materials(body, next_step)}


TASK_STATUS_LABELS = {
    "TODO": "待开始",
    "IN_PROGRESS": "进行中",
    "BLOCKED": "受阻",
    "PAUSED": "已暂停",
    "DONE": "已完成",
    "CANCELLED": "已取消",
}


def task_changes(db, task_id):
    rows = db.execute(
        "SELECT seq, change_id, payload, task_v2_json FROM changes"
        " WHERE json_extract(payload, '$.task.task_id') = ? ORDER BY seq",
        (task_id,),
    )
    for row in rows:
        change = json.loads(row["payload"])
        projection = row["task_v2_json"]
        display = json.loads(projection)["display_status"] if projection else change["task"]["status"]
        yield row["change_id"], change, display, row["seq"]


def status_events(changes):
    previous_base = previous_display = None
    for change_id, change, display, position in changes:
        task = change["task"]
        base = task["status"]
        command = change["kind"]
        claim = task.get("active_run") if command == "claim" else None
        if claim:
            summary = "接手任务"
        elif command in ("task-archive", "task-unarchive"):
            summary = "任务已归档" if command == "task-archive" else "任务已恢复显示"
        elif previous_display and (display != previous_display or base != previous_base):
            before, after = (previous_display, display) if display != previous_display else (previous_base, base)
            summary = f"{TASK_STATUS_LABELS[before]} → {TASK_STATUS_LABELS[after]}"
        else:
            summary = None
        previous_base, previous_display = base, display
        if summary is None:
            continue
        details = [summary, f"操作：{command}"]
        reason = change.get("lifecycle", {}).get("reason")
        if reason:
            details.extend(["", reason])
        if claim:
            details.extend(["", f"来源会话：{claim['client']} · {claim['session_id']}"])
        completion = task.get("completion") if command == "task-complete" else None
        if completion:
            details.extend(["", "完成范围", completion["completed_scope"], "", "完成依据"])
            details.extend(f"{item['command']} {item['id']}" for item in completion["evidence"])
            if completion["todo_dispositions"]:
                details.extend(["", "待办处置", *completion["todo_dispositions"].values()])
        yield ({
            "id": change_id, "kind": "STATUS", "source": "change",
            "summary": summary, "at": change["committed_at"],
            "client": claim["client"] if claim else None, "sessionId": claim["session_id"] if claim else None,
            "superseded": False, "position": position,
        }, "\n".join(details))


def todos_view(db, task, changes):
    task_id = task["task_id"]
    open_ids = {row["record_id"] for row in effective_todos(db, task_id)}
    dispositions = {}
    for _, change, _, _ in changes:
        if change["kind"] == "task-complete":
            dispositions.update(change["task"].get("completion", {}).get("todo_dispositions", {}))
    open_items, processed_items = [], []
    rows = db.execute(
        "SELECT record_id, summary, status, details_json FROM context_index"
        " WHERE task_id = ? AND kind = 'TODO' AND superseded_by IS NULL"
        " ORDER BY recorded_at DESC, position DESC",
        (task_id,),
    )
    for row in rows:
        key = row["record_id"]
        status = row["status"]
        details = json.loads(row["details_json"])
        outcome = details.get("outcome_md")
        if status == "OPEN":
            if key in dispositions and (task["status"] == "DONE" or key not in open_ids):
                status, outcome = "DISPOSED", dispositions[key]
            elif key not in open_ids:
                status = "INACTIVE"
        elif status == "RESOLVED" and details.get("outcome_kind") == "DISPOSED":
            status = "DISPOSED"
        item = {"summary": row["summary"], "status": status, "outcome": outcome}
        (open_items if status == "OPEN" else processed_items).append(item)
    return {"open": open_items, "processed": processed_items}


HISTORY_RECORDS = "(task_id = ? OR related_task_id = ?) AND kind IN ('PROGRESS', 'DECISION', 'BLOCKER')"
HISTORY_GOAL = "(scope = 'TASK' AND kind = 'GOAL' AND task_id = ?)"


def history_view(db, task_id, status_history):
    entries = db.execute(entry_query(ENTRY_FIELDS + ", e.position") + " WHERE e.task_id = ?", (task_id,))
    history = [{
        "id": row["entry_id"], "kind": row["kind"], "source": "entry",
        "summary": row["summary"], "at": row["recorded_at"], "client": row["client"],
        "sessionId": row["session_id"], "superseded": False, "position": row["position"],
    } for row in entries]
    rows = db.execute(
        "SELECT record_id, kind, scope, summary, recorded_at, client, session_id, superseded_by, position,"
        " CASE WHEN kind = 'GOAL' THEN body_md END AS original FROM context_index"
        f" WHERE ({HISTORY_RECORDS}) OR {HISTORY_GOAL}",
        (task_id, task_id, task_id),
    )
    for row in rows:
        item = {
            "id": row["record_id"], "kind": row["kind"], "source": "record",
            "summary": row["summary"], "at": row["recorded_at"], "client": row["client"],
            "sessionId": row["session_id"], "projectRecord": row["scope"] == "PROJECT",
            "superseded": row["superseded_by"] is not None, "position": row["position"],
        }
        if isinstance(row["original"], str):
            item["original"] = row["original"]
        history.append(item)
    history.extend(item for item, _ in status_history)
    return sorted(history, key=history_order, reverse=True)


def history_order(item):
    return item["at"], item.get("position", 0)


def history_contents(db, task_id, status_history):
    rows = db.execute(
        "SELECT 'entry', entry_id, body_md, CASE WHEN kind = 'HANDOFF' THEN next_step END"
        " FROM entries WHERE task_id = ?"
        " UNION ALL SELECT 'record', record_id, body_md, NULL FROM context_records WHERE " + HISTORY_RECORDS,
        (task_id, task_id, task_id),
    )
    contents = {(source, record_id): (body, next_step) for source, record_id, body, next_step in rows}
    contents.update({("change", item["id"]): (body, None) for item, body in status_history})
    return contents


def history_file_refs(db, task_id, record_id=None):
    selected = " AND records.record_id = ?" if record_id is not None else ""
    parameters = (task_id, task_id, record_id) if record_id is not None else (task_id, task_id)
    rows = db.execute(
        "SELECT records.record_id, json_extract(refs.reference_json, '$.path')"
        " FROM context_records records JOIN context_record_refs refs ON records.record_id = refs.record_id"
        " WHERE " + HISTORY_RECORDS + " AND json_extract(refs.reference_json, '$.type') = 'FILE'" + selected,
        parameters,
    )
    paths = defaultdict(set)
    for identifier, path in rows:
        paths[identifier].add(path)
    return paths


def participating_sessions(db, task_id):
    pairs = {(row["client"], row["session_id"]) for row in run_history(db, task_id)}
    pairs.update(tuple(row) for row in db.execute(
        "SELECT client, session_id FROM context_records"
        " WHERE (task_id = ? OR related_task_id = ?) AND kind = 'PROGRESS'",
        (task_id, task_id),
    ))
    return [{"client": client, "sessionId": session} for client, session in sorted(
        (client, session) for client, session in pairs if client and session
    )]


def task_definition_details(db, task_id, root, history):
    try:
        result = inspect(db, metadata(db), root, task_id=task_id)
    except WorklogError as error:
        if error.code != "invalid_database":
            raise
        original = error.details.get("body_md")
        return {"state": "invalid", "original": original if isinstance(original, str) else None}, history

    originals = {record["record_id"]: record for record in result["history"]}
    versions = {version["record_id"]: version for version in result["definition_history"]}
    for entry in history:
        if entry["source"] != "record" or entry["id"] not in originals:
            continue
        identifier = entry["id"]
        entry["refs"] = originals[identifier]["refs"]
        if identifier in versions:
            version = versions[identifier]
            entry.update(summary=version["summary"], changes=version["changes"])
    goal = result["goal"]
    definition = {**result["definition"], "decisions": result["decisions"]}
    if goal is not None:
        definition["source"] = goal
    return definition, history


def task_sections(cwd, task_id, expected_project, *, exact=False, archived_completed=False):
    with task_reader(cwd, task_id, expected_project, exact=exact, archived_completed=archived_completed,
                     archived_history=True) as (db, task, root):
        changes = list(task_changes(db, task_id))
        status_history = list(status_events(changes))
        history = history_view(db, task_id, status_history)
        blockers = []
        for blocker in effective_blockers(db, task_id):
            details = json.loads(blocker["details_json"])
            blockers.append({"summary": blocker["summary"], "blockedWork": details.get("blocked_work"),
                             "unblockCondition": details.get("unblock_condition")})
        work_history = [item for item in history if item["kind"] != "GOAL"]
        materials = collect_materials(work_history, history_contents(db, task_id, status_history),
                                     project_root=root, file_refs=history_file_refs(db, task_id))
        definition, history = task_definition_details(db, task_id, root, history)
        return {
            "state": "ready",
            "todos": todos_view(db, task, changes),
            "definition": definition,
            "history": history,
            "materials": materials,
            "blockers": blockers,
            "sessions": participating_sessions(db, task_id),
        }


def read_history(cwd, task_id, source, record_id, expected_project, *,
                 exact=False, archived_completed=False, archived_history=False):
    with task_reader(cwd, task_id, expected_project, exact=exact, archived_completed=archived_completed,
                     archived_history=archived_history) as (db, _, root):
        result = None
        if source == "entry":
            row = db.execute(
                "SELECT body_md, kind, next_step FROM entries WHERE task_id = ? AND entry_id = ?",
                (task_id, record_id),
            ).fetchone()
            if row:
                result = {"body": row["body_md"], "nextStep": row["next_step"] if row["kind"] == "HANDOFF" else None}
        elif source == "record":
            row = db.execute(
                "SELECT body_md FROM context_records WHERE record_id = ?"
                f" AND (({HISTORY_RECORDS}) OR {HISTORY_GOAL})",
                (record_id, task_id, task_id, task_id),
            ).fetchone()
            if row:
                result = {"body": row["body_md"]}
        elif source == "change":
            for item, body in status_events(task_changes(db, task_id)):
                if item["id"] == record_id:
                    result = {"body": body}
                    break
        if result is None:
            raise PanelError("这条历史记录不可用，请刷新任务列表后再试。")
        refs = history_file_refs(db, task_id, record_id).get(record_id, ()) if source == "record" else ()
        return {"state": "ready", **result, "materials": history_materials(
            result["body"], result.get("nextStep"), project_root=root, file_refs=refs,
        )}


def unavailable(error):
    if isinstance(error, UnsupportedSchema):
        return {"state": "unavailable", "code": error.code, "message": str(error), "schemaVersion": error.version,
                "supportedSchemas": [SCHEMA_VERSION]}
    code = getattr(error, "code", "unavailable")
    if isinstance(error, PanelError):
        message = str(error)
    elif isinstance(error, WorklogError) and error.code == "project_mismatch":
        message = "数据库身份与 workLog 项目登记不一致。请核对项目登记。"
    elif code == "invalid_project_path":
        message = "找不到登记的项目目录。请恢复目录或修正项目登记后刷新。"
    elif code == "invalid_registry":
        message = "无法读取 workLog 项目登记。请检查登记文件的格式和读取权限后刷新。"
    elif isinstance(error, sqlite3.Error):
        message = "workLog 数据库读取失败。请检查数据库是否可读、格式是否完整，再刷新。"
    elif isinstance(error, OSError):
        message = "无法访问当前项目的 workLog 文件。请检查文件和读取权限，再刷新。"
    else:
        message = "workLog 项目数据或登记格式无法读取。请检查项目后再刷新。"
    return {"state": "unavailable", "code": code, "message": message}


READ_ERRORS = (PanelError, WorklogError, sqlite3.Error, OSError, ValueError, RuntimeError)
