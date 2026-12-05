"""Verify the three released GUI packages against old and new Skill archives in isolated homes."""

import argparse
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "gui/codex"))
from build_local import build_full_package, build_marketplace
from plugins.dsh.build import build_bundle
from scripts.package_skill import build_package

# SHA-256 recorded in the verified public Release receipts.
RELEASES = {
    "skill": ("worklog-skill-v0.9.0.zip", "17b619e6c3d9faf5e1776ce4f25d5af65f21a0f548bda13a72f447292d121a1e"),
    "codex": ("worklog-codex-gui-v0.6.0-full.zip", "4f18980e75607ae9d3f461debe7ba50a7494c8c8f06b41861afa55bf5dbba536"),
    "dsh": ("worklog-dsh-0.4.0.tgz", "c1c308e3a161c9d510c2b7dc58742728bc5841e77afda1a99b9bb8e08ed1975f"),
    "opencode": ("worklog-opencode-gui-0.4.0.tgz", "e8a9f52573426b9f10a4a6b3dc9bf57d759c98523325bd23d6db59b269617940"),
}


def manifests(archives):
    return {kind: sha256(path.read_bytes()).hexdigest() for kind, path in archives.items()}


def unpack(archives, dest):
    paths = {}
    for kind, path in archives.items():
        folder = dest / kind
        folder.mkdir(parents=True)
        if path.suffix == ".zip":
            with ZipFile(path) as z:
                z.extractall(folder)
            paths[kind] = next(folder.iterdir())
            if kind == "codex":
                paths[kind] /= "worklog-panel"
        else:
            subprocess.run(["tar", "-xzf", path, "-C", folder], check=True)
            paths[kind] = folder / "package"
    return paths


def run(argv, env, *, cwd, data=None):
    result = subprocess.run(argv, cwd=cwd, env=env, input=data, capture_output=True, text=True, timeout=45)
    if not result.stdout:
        raise AssertionError((argv, result.returncode, result.stderr))
    return result.stdout


def build_candidates(candidates, staging, env):
    candidates.mkdir(parents=True, exist_ok=True)
    new = {
        "skill": build_package(candidates, candidate_version="v0.90.0"),
        "codex": build_full_package(candidates, candidate_version="0.90.0", candidate_cli_version="v0.90.0"),
        "dsh": build_bundle(candidates, candidate_plugin_version="0.90.0", candidate_cli_version="v0.90.0"),
    }
    source = ROOT / "gui/opencode"
    manifest = json.loads((source / "package.json").read_text())
    manifest["version"] = "0.90.0"
    staging.mkdir()
    (staging / "package.json").write_text(json.dumps(manifest, indent=2) + "\n")
    for filename in manifest["files"]:
        shutil.copyfile(source / filename, staging / filename)
    npm = ["npm", "pack", "--offline", "--ignore-scripts", "--pack-destination", candidates, "--json"]
    packed = json.loads(run(npm, env, cwd=staging))
    new["opencode"] = candidates / packed[0]["filename"]
    return new


def verify(root, release_folder, save_candidates=None, use_candidates=None):
    old = {key: release_folder / value[0] for key, value in RELEASES.items()}
    assert manifests(old) == {key: value[1] for key, value in RELEASES.items()}
    home = root / "home"
    project = root / "Alpha"
    home.mkdir()
    project.mkdir()
    env = {**os.environ, "HOME": str(home), "USERPROFILE": str(home), "CODEX_HOME": str(home / ".codex"),
           "XDG_CONFIG_HOME": str(home / ".config"), "XDG_DATA_HOME": str(home / ".local/share"),
           "PYTHONDONTWRITEBYTECODE": "1", "npm_config_cache": str(home / ".npm")}
    if use_candidates:
        new = {key: use_candidates / name for key, name in {
            "skill": "worklog-skill-v0.90.0.zip", "codex": "worklog-codex-gui-v0.90.0-full.zip",
            "dsh": "worklog-dsh-0.90.0.tgz", "opencode": "worklog-opencode-gui-0.90.0.tgz",
        }.items()}
    else:
        if save_candidates:
            save_candidates.mkdir(parents=True, exist_ok=False)
        new = build_candidates(save_candidates or root / "candidates", root / "opencode-source", env)
        if save_candidates:
            market = build_marketplace(save_candidates, candidate_version="0.90.0", candidate_cli_version="v0.90.0")
            assert (market / "worklog-panel/worklog-skill.zip").read_bytes() == new["skill"].read_bytes()
    packages = {"old": unpack(old, root / "old"), "new": unpack(new, root / "new")}
    scripts = {key: paths["skill"] / "scripts" for key, paths in packages.items()}

    def cli(version, command, *args, data=None, error=None):
        out = json.loads(run([sys.executable, "-B", scripts[version] / "worklog.py", "--project", project, command, *args],
                             env, cwd=project, data=json.dumps(data)))
        if error:
            assert not out["ok"] and out["error"]["code"] == error, out
            return out["error"]
        assert out["ok"], out
        return out

    identity = cli("old", "init", data={"name": "合成项目 Alpha"})
    guards = {k: identity[k] for k in ("project_id", "data_generation")}
    def act(version, command, op, **data):
        return cli(version, command, data={**guards, "operation_id": op, **data})["result"]

    task = act("old", "task-create", "create", title="等待确认", priority="p1")["task"]
    task_id = task["task_id"]
    active = act("old", "claim", "claim", task_id=task_id, expected_revision=1, client="fixture", session_id="a")["task"]
    run_id = active["active_run"]["run_id"]
    log = act("old", "checkpoint", "progress", task_id=task_id, expected_revision=active["revision"], run_id=run_id,
              summary="旧进展", body_md="这条原文必须保留。", next_step="复核")
    record = act("old", "record", "block", scope="TASK", task_id=task_id, run_id=run_id,
                 expected_revision=log["task"]["revision"], expected_context_position=0,
                 records=[{"kind":"BLOCKER","summary":"缺材料","body_md":"等待原件","details":{
                     "status":"OPEN","blocked_work":"核验","unblock_condition":"拿到原件"}}])["records"][0]
    snap = cli("old", "snapshot")["result"]
    backup = root / "stale.sqlite3"
    cli("new", "backup", "--output", str(backup))
    paused = act("old", "task-pause", "pause", task_id=task_id, expected_revision=log["task"]["revision"])["task"]
    def changes(version, after):
        return cli(version, "changes", "--project-id", guards["project_id"], "--data-generation",
                   guards["data_generation"], "--after", str(after))["result"]
    previous_changes = changes("old", snap["watermark"])
    before = cli("old", "snapshot")["result"]
    dbpath = project / ".worklog/worklog.sqlite3"
    previous_bytes = dbpath.read_bytes()
    cli("new", "upgrade", "--backup", str(backup), error="invalid_backup")
    assert dbpath.read_bytes() == previous_bytes
    good = root / "verified.sqlite3"
    assert cli("new", "backup", "--output", str(good))["result"]["schema_version"] == 4
    good_hash = sha256(good.read_bytes()).hexdigest()
    assert cli("new", "upgrade", "--backup", str(good))["result"] == {"previous_schema_version": 4,"schema_version": 5}
    assert sha256(good.read_bytes()).hexdigest() == good_hash
    with closing(sqlite3.connect(dbpath)) as db, closing(sqlite3.connect(good)) as backup_db:
        for (table,) in backup_db.execute("SELECT name FROM sqlite_master WHERE type='table'"):
            columns = ", ".join(row[1] for row in backup_db.execute(f"PRAGMA table_info({table})"))
            query = f"SELECT {columns} FROM {table} ORDER BY rowid"
            assert db.execute(query).fetchall() == backup_db.execute(query).fetchall(), table
        assert db.execute("SELECT status, paused_from_status FROM tasks").fetchone() == ("PAUSED","IN_PROGRESS")
        assert db.execute("SELECT COUNT(*) FROM task_tags").fetchone() == (0,)
    cli("old", "snapshot", error="unsupported_schema")
    def with_tags(task):
        return {**task, "tags": []}
    migrated = cli("new", "snapshot")["result"]
    assert migrated == {**before, "tasks": [with_tags(t) for t in before["tasks"]]}
    assert cli("new", "task-get", task_id)["result"] == migrated["tasks"][0]
    assert cli("new", "record-get", record["record_id"])["result"]["body_md"] == "等待原件"
    assert cli("new", "entry-get", log["entry"]["entry_id"])["result"]["body_md"] == "这条原文必须保留。"
    historical = changes("new", snap["watermark"])
    assert historical == {**previous_changes, "changes": [
        {**event, "task": with_tags(event["task"])} for event in previous_changes["changes"]]}
    resumed = act("new", "task-resume", "resume", task_id=task_id, expected_revision=paused["revision"])
    after = changes("new", before["watermark"])
    assert len(after["changes"]) == 1
    event = after["changes"][0]
    assert (event["seq"], event["change_id"]) == (resumed["seq"], resumed["change_id"])
    assert event["task"]["status"] == "IN_PROGRESS" and event["task"]["active_run"]["run_id"] == run_id
    assert event["task"]["display_status"] == "BLOCKED" and event["task"]["tags"] == []

    public = home / ".agents/skills/worklog"
    public.parent.mkdir(parents=True)
    results = []
    for name in ("codex","dsh","opencode"):
        for plugin, skill in (("old","old"),("new","old"),("old","new"),("new","new")):
            if public.exists():
                shutil.rmtree(public)
            shutil.copytree(packages[skill]["skill"], public)
            current = cli("new", "task-get", task_id)["result"]
            op = f"{name}-{plugin}-{skill}"
            mutation = {"command": "task-set-priority","request": {
                **guards, "task_id": task_id, "expected_revision": current["revision"], "operation_id": op, "priority":"p2"}}
            handle = packages[plugin][name]
            if name == "codex":
                requests = [{"jsonrpc":"2.0","id":i,"method":"tools/call","params":{
                    "name":tool,"arguments":args,"_meta":{"threadId":"s4"}}}
                    for i,(tool,args) in enumerate((("open_worklog_codex_panel",{}),("mutate_worklog_task",mutation)),1)]
                lines = run([sys.executable,"-B",handle / "server.py"],env,cwd=project,
                            data="".join(json.dumps(req)+"\n" for req in requests)).splitlines()
                replies = [json.loads(s)["result"]["structuredContent"] for s in lines]
            else:
                replies = json.loads(run(["node",ROOT / "tests/schema5_host_probe.mjs",name,handle,project,
                                          json.dumps(mutation)],env,cwd=project))
            snapshot = cli("new","task-get",task_id)["result"]
            if plugin == "new" and skill == "new":
                assert all(row["state"] == "ready" for row in replies), (op,replies)
                assert replies[0]["tasks"][0]["id"] == task_id
                assert snapshot["revision"] == current["revision"] + 1 and snapshot["priority"] == "p2"
            else:
                assert all(row["state"] == "unavailable" for row in replies), (op,replies)
                assert snapshot == current
                expected = "runtime_batch_mismatch" if (plugin == "new" or (skill == "new" and name != "codex")) else "unsupported_schema"
                assert replies[0]["code"] == expected, (op, replies[0])
                assert replies[1]["code"] in {expected, "project_mismatch"}, (op, replies[1])
            results.append({"plugin":name,"pluginPackage":plugin,"skillPackage":skill,
                            "read":replies[0].get("code",replies[0]["state"]),"write":replies[1].get("code",replies[1]["state"])})
    print(json.dumps({"oldSha256":manifests(old),"candidateSha256":manifests(new),
                      "migration":{"schema":[4,5],"before":before["watermark"],"oldCursor":snap["watermark"],
                                   "resumedAt":resumed["seq"],"recordAndRunPreserved":True},
                      "combinations":results},ensure_ascii=False,indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("released_packages", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--save-candidates", type=Path, help="Build the desktop candidates once in a new directory.")
    mode.add_argument("--use-candidates", type=Path, help="Read the previously built desktop packages from this directory.")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="worklog-schema5-") as folder:
        verify(Path(folder).resolve(), args.released_packages.resolve(),
               args.save_candidates.resolve() if args.save_candidates else None,
               args.use_candidates.resolve() if args.use_candidates else None)
