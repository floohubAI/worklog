"""Issue 6: optional native Windows recovery, then a new project from the packaged Skill."""
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

ROOT = Path.cwd().resolve()
KEYS = ("project_id", "data_generation")
NAME = "验收 #6"


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def identity(reply):
    return {k: reply[k] for k in KEYS}


def report(phase, **data):
    print(json.dumps(dict(phase=phase, **data), sort_keys=True), flush=True)


def run(root, baseline=None):
    home, project, tmp = root / "home", root / NAME, root / "tmp"
    for folder in (home, project, tmp):
        folder.mkdir()
    env = {k: v for k, v in os.environ.items()
           if k.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "LANG"}}
    env.update(HOME=str(home), USERPROFILE=str(home), TEMP=str(tmp), TMP=str(tmp), TMPDIR=str(tmp))
    state = home / ".local/share/worklog"
    db = project / ".worklog/worklog.sqlite3"
    agents = project / "AGENTS.md"
    registry = state / "projects.json"
    config = state / "followup.sqlite3"
    script = ROOT / "worklog.py"

    def invoke(path, args, data=None):
        child = env.copy()
        if "--chat" in args:
            child["CODEX_THREAD_ID"] = "synthetic-issue-6"
        return subprocess.run([sys.executable, "-B", "-X", "utf8", path, *args], cwd=project,
                              env=child, input=json.dumps(data or {}).encode(), capture_output=True, timeout=60)

    def cli(*args, data=None, path=None, pending=False):
        result = invoke(path or script, args, data)
        if result.stderr or not result.stdout:
            raise RuntimeError(f"{args[0]}: exit {result.returncode}, stderr bytes {len(result.stderr)}")
        obj = json.loads(result.stdout)
        code = obj.get("error", {}).get("code")
        if pending:
            assert result.returncode and obj["ok"] is False and code == "update_verification_pending", code
        elif result.returncode or obj["ok"] is not True:
            raise RuntimeError(f"{args[0]}: exit {result.returncode}, error {code}")
        return obj

    def registration(ids):
        result = cli("projects", "list")["result"]
        assert Path(result["registry_path"]) == registry
        entry, = result["projects"]
        assert entry["status"] == "available" and entry["project_id"] == ids["project_id"]
        assert entry["name"] == NAME and Path(entry["path"]) == project

    def disabled(reply, ids):
        status = reply["result"]
        assert identity(reply) == identity(status["project"]) == ids
        assert Path(status["project"]["path"]) == project
        assert not status["enabled"] and not status["can_write"]
        with closing(sqlite3.connect(config.as_uri() + "?mode=ro", uri=True)) as conn:
            assert conn.execute("SELECT project_id,data_generation FROM directory_bindings").fetchall() == [tuple(ids.values())]
            assert not conn.execute("SELECT * FROM authorizations").fetchall()
        content = agents.read_bytes()
        for tag in (b"<!-- workLog:followup:start -->", b"<!-- workLog:followup:end -->"):
            assert content.count(tag) == 1
        report("binding_readback", identity_unchanged=True, projects=1, bindings=1,
               grants=0, enabled=False, can_write=False, blocks=1, reason=status["reason"],
               instructions_ready=status["instructions_ready"])
        assert status["reason"] == "disabled" and status["instructions_ready"]

    if baseline:
        cli("init", data={"name": NAME}, path=baseline / "worklog.py", pending=True)
        initial = db.stat()
        before = digest(db), digest(registry)
        ids = identity(cli("identity"))
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
            assert conn.execute("SELECT project_id,data_generation FROM project").fetchall() == [tuple(ids.values())]
        registration(ids)
        status = cli("followup", "status", "--work-dir", project)["result"]
        assert status["reason"] == "binding_missing" and status["project"] is None
        assert not status["enabled"] and not status["can_write"]
        preview = cli("--project", project, "followup", "preview", "--work-dir", project)
        assert identity(preview) == identity(preview["result"]["project"]) == ids
        assert preview["result"]["instructions_template"] == "missing"
        assert not agents.exists() and not list(state.glob("followup*"))
        report("update_verification_pending", source="identity checked against SQLite and preview",
               projects=1, binding=status["reason"], config=False, agents=False, enabled=False,
               db_sha256=before[0], registry_sha256=before[1],
               **{k + "_sha256": sha256(v.encode()).hexdigest() for k, v in ids.items()})
        for attempt in range(2):
            result = cli("--project", project, "followup", "apply", "--work-dir", project,
                         "--project-id", ids["project_id"], "--data-generation", ids["data_generation"],
                         "--write-instructions")
            steps = result["result"]["steps"]
            assert steps == dict(instructions="already_present" if attempt else "written",
                                 binding="already_present" if attempt else "saved", authorization="not_requested")
            assert identity(result) == identity(cli("identity")) == ids
            registration(ids)
            status = cli("followup", "status", "--work-dir", project)
            assert os.path.samestat(initial, db.stat()) and (digest(db), digest(registry)) == before
            report("recovery_receipt", **steps, db_sha256=digest(db), registry_sha256=digest(registry),
                   identity_unchanged=True, same_file=True, projects=1)
            disabled(status, ids)
            if attempt:
                assert prior == (status, digest(agents))
            prior = status, digest(agents)
            report("reapply" if attempt else "apply", **steps, projects=1, enabled=False,
                   db_sha256=digest(db), agents_sha256=digest(agents), identity_unchanged=True)
        return

    package = invoke(ROOT / "scripts/package_skill.py", ["--output-dir", root])
    assert package.returncode == 0, "Skill packaging failed"
    archive, = root.glob("worklog-skill-*.zip")
    with ZipFile(archive) as bundle:
        bundle.extractall(root)
    script = root / "worklog/scripts/worklog.py"
    ids = identity(cli("init", data={"name": NAME}))
    registration(ids)
    title = "核对任务"
    task = cli("task-create", data=dict(ids, operation_id="issue-6", title=title))["result"]["task"]
    snapshot = cli("snapshot")
    saved, = snapshot["result"]["tasks"]
    assert identity(snapshot) == ids and saved["task_id"] == task["task_id"] and saved["title"] == title
    report("packaged_skill_read_write", init=True, projects=1, task_create=True, snapshot_tasks=1,
           cli_sha256=digest(script), guard_sha256=digest(script.with_name("worklog_update_guard.py")),
           zip_sha256=digest(archive))
    chat = cli("--chat", "followup_get")
    disabled(chat, ids)
    prefix = ["--project", project, "followup"]
    cli(*prefix, "memory-preview", "--work-dir", project)
    saved = agents.read_bytes()
    for expected in ("written", "already_present"):
        receipt = cli(*prefix, "memory-apply", "--work-dir", project, "--project-id", ids["project_id"],
                      "--data-generation", ids["data_generation"])
        assert receipt["result"]["status"] == expected and agents.read_bytes().startswith(saved)
        saved = agents.read_bytes()
        disabled(cli("--chat", "followup_get"), ids)
        report("memory-apply", status=expected)
    assert chat["result"]["source"]["client"] == "codex"
    report("packaged_skill", zip_sha256=digest(archive), cli_sha256=digest(script), projects=1,
           init=True, task_create=True, snapshot_tasks=1, followup_get="disabled", session="synthetic")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        with TemporaryDirectory() as folder:
            run(Path(folder).resolve(), Path(sys.argv[1]).resolve())
    with TemporaryDirectory() as folder:
        run(Path(folder).resolve())
