"""Coordinate the workLog memory setting, model dispatch, and maintenance schedule."""

from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
import math
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
from uuid import uuid4

from worklog_memory_backend import BACKENDS, MODEL_TIMEOUT_SECONDS, memory_adapter
from worklog_projects import registry_path
from worklog_store import WorklogError
from worklog_update_guard import business_write
from worklog_weekly import config_lock, read_json, save_json, timestamp

LEASE_SECONDS = MODEL_TIMEOUT_SECONDS + 60
DEFAULTS = {"enabled": True, "confirmed": False, "interval_hours": 4, "next_check_at": None}
SELECTION = {"backend": "codex", "model": None, "reasoning": None}
SETTINGS = {"enabled", "interval_hours", "confirm_backend", *SELECTION}
SYNTHETIC_PLAN = {"scope": "project", "mode": "first", "material": {
    "titles": ["检查示例项目的测试用例", "核对示例项目的交付说明"],
}}
RUN_ERRORS = (OSError, sqlite3.Error, ValueError, WorklogError)
STALE_CODE = "stale_memory_run"


def _now(now):
    return datetime.now(timezone.utc) if now is None else now


def _state_path(home):
    return registry_path(home).with_name("memory-runtime.json")


def _state(path):
    try:
        saved = read_json(path, {})
        if not isinstance(saved, dict):
            raise ValueError("settings are not a JSON object")
        state = {**DEFAULTS, **SELECTION, **saved}
        if state["backend"] not in BACKENDS or any(
                state[key] is not None and (not isinstance(state[key], str) or not state[key].strip())
                for key in ("model", "reasoning")):
            raise ValueError("invalid backend selection")
        if any(type(state[key]) is not bool for key in ("enabled", "confirmed")):
            raise ValueError("invalid switch")
        interval = state["interval_hours"]
        if type(interval) is not int or not 1 <= interval <= 24:
            raise ValueError("invalid interval")
        if state["next_check_at"] is not None:
            _due(state, _now(None))
        if "lease" in state:
            lease = state["lease"]
            if not isinstance(lease, dict) or not isinstance(lease.get("id"), str) or not lease["id"]:
                raise ValueError("invalid lease")
            pid, expires = lease.get("pid"), lease.get("expires_at")
            if type(pid) is not int or not 0 < pid <= 2**31 - 1:
                raise ValueError("invalid lease holder")
            if (type(expires) not in (int, float) or expires < 0
                    or (type(expires) is float and not math.isfinite(expires))):
                raise ValueError("invalid lease expiry")
        return state
    except (OSError, TypeError, ValueError) as error:
        raise WorklogError("invalid_memory_settings", "无法读取记忆设置，请核对 memory-runtime.json。") from error


def _due(state, now):
    when = state["next_check_at"]
    return when is None or datetime.fromisoformat(when) <= now


def _active(state):
    lease = state.get("lease")
    if not lease or lease["expires_at"] <= time.time():
        return None
    try:
        os.kill(lease["pid"], 0)
    except (ProcessLookupError, PermissionError):
        return None
    return lease


def _disabled(state):
    if not state["enabled"]:
        return "disabled", "记忆已关闭，仍可查询原始工作记录。"
    if not state["confirmed"]:
        return "not_confirmed", "请核对材料与后台配置来源，再确认首次启用。"
    return None


def _selection(state):
    return {key: state[key] for key in SELECTION}


def _auth_state(state, revision):
    return {"selection_id": state.get("selection_id"), "backend": state["backend"], "revision": revision}


def _gate(state, adapter, *, manual_retry=False):
    if problem := adapter.problem():
        return "unavailable", problem
    failed = state.get("auth_failed")
    if not manual_retry and failed and failed == _auth_state(state, adapter.credential_revision()):
        return "unavailable", "请修复所选后台的原生登录。修复后也可手动重试同一后台。"
    return None


def _options(backend, adapter):
    reason = adapter.problem()
    try:
        return {"backend": backend, "available": reason is None, "reason": reason,
                "backend_config": str(adapter.config_path), **adapter.options()}
    except (OSError, ValueError, TypeError, AttributeError, WorklogError):
        return {"backend": backend, "available": False, "reason": "无法读取所选后台的本机配置。",
                "backend_config": str(adapter.config_path),
                "models": [], "default_model": None, "default_reasoning": None}


def read_memory_backend_options(backend, *, home=None):
    return _options(backend, memory_adapter(backend, home))


def _configure_selection(values, previous):
    selected = _selection(previous)
    if values.get("backend", selected["backend"]) != selected["backend"]:
        selected.update(model=None, reasoning=None)
    selected.update({key: values[key] for key in SELECTION if key in values})
    if selected["backend"] not in BACKENDS or any(
            selected[key] is not None and (not isinstance(selected[key], str) or not selected[key].strip())
            for key in ("model", "reasoning")):
        raise WorklogError("invalid_input", "请提供支持的后台、模型和推理强度，默认值使用 null。")
    return selected


def _validate_selection(selected, adapter):
    if selected["model"] is None and selected["reasoning"] is None:
        return
    options = _options(selected["backend"], adapter)
    model = selected["model"] or options["default_model"]
    entry = next((row for row in options["models"] if row["id"] == model), None)
    if not entry or selected["reasoning"] is not None and selected["reasoning"] not in entry["reasoning"]:
        raise WorklogError("invalid_input", "所选模型或推理强度不在这个后台的本机配置中。")


def read_memory_settings(*, home=None):
    state = _state(_state_path(home))
    adapters = {backend: memory_adapter(backend, home) for backend in BACKENDS}
    adapter = adapters[state["backend"]]
    backends = []
    for backend, instance in adapters.items():
        problem = instance.problem()
        backends.append({"backend": backend, "available": problem is None, "reason": problem})
    gate = _disabled(state) or _gate(state, adapter)
    if gate:
        status, reason = gate
    elif _active(state):
        status, reason = "running", None
    else:
        status, reason = "ready", None
    from worklog_schedule import memory_schedule_registered

    try:
        scheduled = memory_schedule_registered(Path.home() if home is None else Path(home))
    except RUN_ERRORS:
        scheduled = False
    return {
        **{key: state[key] for key in DEFAULTS}, **_selection(state),
        "status": status, "reason": reason,
        "backend_config": str(adapter.config_path),
        "backend_available": adapter.problem() is None,
        "backends": backends,
        "automatic_schedule": scheduled,
        "last_run": state.get("last_run"),
        "global_retry": state.get("global_retry") is True,
    }


def save_memory_settings(values, *, home=None, now=None):
    if not isinstance(values, dict) or not values or values.keys() - SETTINGS:
        raise WorklogError("invalid_input", "请提供要保存的记忆设置。")
    if "enabled" in values and type(values["enabled"]) is not bool:
        raise WorklogError("invalid_input", "记忆开关必须为布尔值。")
    if "confirm_backend" in values and values["confirm_backend"] is not True:
        raise WorklogError("invalid_input", "请明确确认启用所选记忆后台。")
    if "interval_hours" in values:
        interval = values["interval_hours"]
        if type(interval) is not int or not 1 <= interval <= 24:
            raise WorklogError("invalid_input", "维护间隔须为 1 至 24 的整数小时。")
    path = _state_path(home)
    now = _now(now)
    with business_write(home), config_lock(path):
        state = _state(path)
        if values.keys() & SELECTION.keys():
            selected = _configure_selection(values, state)
            adapter = memory_adapter(selected["backend"], home)
            _validate_selection(selected, adapter)
            if selected != _selection(state):
                state.update(selected, selection_id=uuid4().hex)
                state.pop("auth_failed", None)
        if values.get("enabled", state["enabled"]) != state["enabled"]:
            state["enabled"] = values["enabled"]
            state.pop("lease", None)
        first_confirmation = not state["confirmed"] and values.get("confirm_backend")
        if first_confirmation:
            state["confirmed"] = True
            state["next_check_at"] = timestamp(now)
        if values.get("interval_hours", state["interval_hours"]) != state["interval_hours"]:
            state["interval_hours"] = values["interval_hours"]
            if state["confirmed"] and not first_confirmation:
                state["next_check_at"] = timestamp(now + timedelta(hours=state["interval_hours"]))
        save_json(path, state)
    if first_confirmation and state["enabled"]:
        selected_home = Path.home() if home is None else Path(home)
        _dispatch_first_memory_check(selected_home, now)
    return read_memory_settings(home=home)


def _dispatch_first_memory_check(home, now):
    from worklog_schedule import job_label, launchctl, memory_schedule_registered, target

    try:
        if (memory_schedule_registered(home, require_host=True)
                and launchctl("print", f"{target()}/{job_label(home)}").returncode == 0):
            dispatch_scheduled_memory(home=home, now=now)
    except (*RUN_ERRORS, subprocess.SubprocessError):
        # The persisted first due time also lets the next normal wake retry dispatch.
        return


def _start_run(adapter, *, home, now, scheduled):
    path = _state_path(home)
    with business_write(home), config_lock(path):
        state = _state(path)
        disabled = _disabled(state)
        if disabled:
            return None, {"status": disabled[0], "reason": disabled[1], "launches": 0}
        if _active(state):
            return None, {"status": "running", "launches": 0}
        if scheduled and not _due(state, now):
            return None, {"status": "waiting", "launches": 0}
        selected = _selection(state)
        instance = adapter if adapter is not None else memory_adapter(selected["backend"], home)
        if gate := _gate(state, instance, manual_retry=not scheduled):
            return None, {"status": gate[0], "reason": gate[1], "launches": 0}
        if adapter is None:
            try:
                _validate_selection(selected, instance)
                instance.select(selected["model"], selected["reasoning"])
            except RUN_ERRORS as error:
                return None, {"status": "unavailable", "reason": _reason(error)["message"], "launches": 0}
        run = uuid4().hex
        state["lease"] = {"id": run, "pid": os.getpid(), "expires_at": time.time() + LEASE_SECONDS}
        if scheduled:
            state["next_check_at"] = timestamp(now + timedelta(hours=state["interval_hours"]))
        save_json(path, state)
        return (run, selected, state.get("selection_id"), instance), None


@contextmanager
def publication_guard(run, *, home=None):
    path = _state_path(home)
    with config_lock(path):
        state = _state(path)
        lease = _active(state)
        if not state["enabled"] or not state["confirmed"] or lease is None or lease["id"] != run:
            raise WorklogError(STALE_CODE, "记忆已关闭或本轮运行已失效。")
        yield state


def _renew_run(run, *, home):
    with publication_guard(run, home=home) as state:
        state["lease"]["expires_at"] = time.time() + LEASE_SECONDS
        save_json(_state_path(home), state)


def _process_plan(plan, adapter, run, result, *, home):
    from worklog_memory import publish_memory

    if plan.get("mode") == "restore":
        publish_memory(plan, None, run=run, home=home)
        return "restored"
    credential_revision = adapter.credential_revision()

    def submit(start):
        with publication_guard(run, home=home):
            child = start()
            result["launches"] += 1
            return child

    try:
        with adapter.prepare(plan, run=run) as execution:
            draft = execution.finish(submit(execution.start), submit=submit)
        evidence = getattr(execution, "evidence", None)
        if evidence:
            result.setdefault("backend_evidence", []).append({"scope": plan["scope"], **evidence})
    except WorklogError as error:
        if error.code == "memory_auth_failed":
            error.details["credential_revision"] = credential_revision
        raise
    publish_memory(plan, draft, run=run, home=home)
    return "published"


def _reason(error):
    if isinstance(error, WorklogError):
        return {"code": error.code, "message": str(error)}
    return {"code": "memory_failed", "message": "读取或保存记忆失败，请核对项目状态后重试。"}


def _finish_run(run, result, *, home, selection_id, auth_revision):
    try:
        with publication_guard(run, home=home) as state:
            state.pop("lease", None)
            state["last_run"] = result
            global_outcome = result.get("global")
            if global_outcome and global_outcome["status"] == "failed":
                state["global_retry"] = True
            elif global_outcome and global_outcome["status"] == "published":
                state.pop("global_retry", None)
            if state.get("selection_id") == selection_id:
                if auth_revision is not None:
                    state["auth_failed"] = {"selection_id": selection_id, "backend": state["backend"],
                                            "revision": auth_revision}
                elif ((global_outcome and global_outcome["status"] == "published")
                      or any(row["status"] == "published" for row in result["projects"])):
                    state.pop("auth_failed", None)
            save_json(_state_path(home), state)
    except WorklogError as error:
        if error.code != STALE_CODE:
            raise


def run_memory_check(*, home=None, now=None, adapter=None, scheduled=False):
    now = _now(now)
    claim, skipped = _start_run(adapter, home=home, now=now, scheduled=scheduled)
    if skipped is not None:
        return skipped
    run, selected, selection_id, adapter = claim
    result = {"status": "completed", "started_at": timestamp(now), "launches": 0, "projects": [], "global": None,
              **selected}
    auth_revision = None
    try:
        from worklog_memory import memory_projects, prepare_project
        from worklog_memory_global import prepare_global

        for project in memory_projects(home=home):
            _renew_run(run, home=home)
            outcome = {"project_id": project["project_id"], "status": project["status"]}
            result["projects"].append(outcome)
            if project["status"] != "ready":
                outcome["reason"] = project.get("reason")
                continue
            try:
                plan = prepare_project(project, home=home)
                outcome["status"] = _process_plan(plan, adapter, run, result, home=home) if plan else "no_changes"
            except RUN_ERRORS as error:
                outcome.update(status="failed", reason=_reason(error))
                if isinstance(error, WorklogError) and error.code in {STALE_CODE, "memory_auth_failed"}:
                    raise
        _renew_run(run, home=home)
        try:
            plan = prepare_global(home=home)
            result["global"] = {"status": _process_plan(plan, adapter, run, result, home=home) if plan else "no_changes"}
        except RUN_ERRORS as error:
            result["global"] = {"status": "failed", "reason": _reason(error)}
            if isinstance(error, WorklogError) and error.code in {STALE_CODE, "memory_auth_failed"}:
                raise
        if any(project["status"] == "failed" for project in result["projects"]) or result["global"]["status"] == "failed":
            result["status"] = "partial"
    except RUN_ERRORS as error:
        code = error.code if isinstance(error, WorklogError) else None
        result.update(status="superseded" if code == STALE_CODE else "failed", reason=_reason(error))
        if code == "memory_auth_failed":
            result["auth_failed"] = True
            auth_revision = error.details.get("credential_revision")
    finally:
        result["finished_at"] = timestamp(_now(None))
        result["effective_model"] = getattr(adapter, "model", None)
        result["effective_reasoning"] = getattr(adapter, "reasoning", None)
        _finish_run(run, result, home=home, selection_id=selection_id, auth_revision=auth_revision)
    return result


def dispatch_scheduled_memory(*, home, now=None):
    now = _now(now)
    state = _state(_state_path(home))
    if gate := _disabled(state) or _gate(state, memory_adapter(state["backend"], home)):
        return {"status": gate[0], "reason": gate[1], "launches": 0}
    if _active(state) or not _due(state, now):
        return {"status": "waiting", "launches": 0}
    command = [sys.executable, "-B", str(Path(__file__).with_name("worklog_schedule.py")), "memory-run", "--home", str(home)]
    process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, start_new_session=True)
    return {"status": "dispatched", "pid": process.pid}


def test_memory_backend(values, *, submission_guard=nullcontext, home=None):
    """Exercise the real adapter and draft parser with a fixed, project-free sample."""
    from worklog_memory import validated_draft

    if not isinstance(values, dict) or "backend" not in values or values.keys() - SELECTION.keys():
        raise WorklogError("invalid_input", "测试只接受后台、模型和推理强度。")
    selected = _configure_selection(values, SELECTION)
    adapter = memory_adapter(selected["backend"], home)
    if problem := adapter.problem():
        raise WorklogError("memory_backend_unavailable", problem)
    _validate_selection(selected, adapter)
    adapter.select(selected["model"], selected["reasoning"])

    def submit(start):
        with submission_guard():
            return start()

    with adapter.prepare(SYNTHETIC_PLAN, run="synthetic") as execution:
        draft = execution.finish(submit(execution.start), submit=submit)
    validated_draft("project", draft)
    return {"status": "passed", **selected, "effective_model": adapter.model,
            "effective_reasoning": adapter.reasoning, "evidence": getattr(execution, "evidence", {})}
