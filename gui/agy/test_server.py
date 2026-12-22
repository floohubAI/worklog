"""Check a running packaged Agy server while its public Skill or selected project changes."""
import json
import os
from pathlib import Path
import shutil
import select
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4
from zipfile import ZipFile

import build_local

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from package_skill import build_package


class AgyServerTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix="worklog-agy-server-")
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        host_markers = {"CODEX_THREAD_ID", "CODEX_SESSION_ID", "CODEX_SHELL", "WORKLOG_CHAT_HOST",
                        "OPENCODE_SESSION_ID", "DSH_SESSION_ID", "ANTIGRAVITY_CONVERSATION_ID"}
        self.env = {key: value for key, value in os.environ.items() if key not in host_markers}
        self.env.update(HOME=str(self.home), PLUGIN_DATA=str(self.home / "plugin-data"), PYTHONDONTWRITEBYTECODE="1")
        archive = build_package(self.home, candidate_version="v0.90.0")
        packed = build_local.build(self.home, archive, "0.90.0")
        with ZipFile(packed) as z:
            z.extractall(self.home / "bundle")
        self.skill = self.home / ".agents/skills/worklog"
        with ZipFile(archive) as z:
            z.extractall(self.skill.parent)
        self.project = self.home / "Alpha"
        self.project.mkdir()
        project = self.cli("init", data={"name": "Alpha"})
        self.keys = {k:project[k] for k in ("project_id", "data_generation")}
        self.task = self.cli("task-create", data={**self.keys,"operation_id":str(uuid4()),"title":"Alpha T001"})["result"]["task"]
        self.process = subprocess.Popen([sys.executable,"-B",self.home/"bundle/plugin/server.py"],
                                        env=self.env,cwd=self.home,stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True)
        self.addCleanup(self.stop)
        self.seq = 0
        self.rpc("initialize", {"protocolVersion":"2025-06-18"})

    def stop(self):
        self.process.stdin.close()
        self.process.wait(timeout=10)
        self.process.stdout.close()

    def cli(self, command, *args, data=None, project=None):
        raw = subprocess.check_output([sys.executable,"-B",self.skill/"scripts/worklog.py","--project",
                                      project or self.project,command,*args],
                                      input=json.dumps(data),text=True,env=self.env,cwd=self.home)
        return json.loads(raw)

    def send(self, method, params):
        self.seq += 1
        self.process.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self.seq, "method": method, "params": params})+"\n")
        self.process.stdin.flush()
        return self.seq

    def receive(self, expected):
        self.assertTrue(select.select([self.process.stdout], [], [], 5)[0], "Agy server returned no reply")
        reply = json.loads(self.process.stdout.readline())
        self.assertEqual(reply["id"], expected, reply)
        return reply["result"]

    def rpc(self, method, params):
        return self.receive(self.send(method, params))

    def tool(self, helper, *, session=None, **args):
        params = {"name": helper, "arguments": args}
        if session is not None:
            params["_meta"] = {"antigravity.google/conversation_id": session}
        return self.rpc("tools/call", params)["structuredContent"]

    def select(self, view, project=None, epoch=1, session=None):
        return self.tool("worklog_agy_select", viewId=view, projectId=project or self.keys["project_id"],
                         epoch=epoch, session=session)

    def priority(self, view, data):
        return {"viewId": view, "epoch": 1, "name": "mutate_worklog_task", "arguments": {
            "taskViewId": data["taskViewId"], "command": "task-set-priority",
            "request": {"task_id": self.task["task_id"], "expected_revision": self.task["revision"],
                        "operation_id": str(uuid4()), "priority": "p1"},
        }}

    def test_manual_selection_has_its_own_panel_id_and_no_native_chat_tools(self):
        tools = self.rpc("tools/list", {})["tools"]
        self.assertTrue(all(not item["name"].startswith("agy_followup_") for item in tools))
        self.assertFalse((self.home / "bundle/plugin/hooks.json").exists())
        self.assertFalse((self.home / "bundle/plugin/skills/worklog/SKILL.md").exists())
        session, other = str(uuid4()), str(uuid4())
        view = self.tool("worklog_agy_view", surface="project", session=session)
        self.assertEqual([(p["name"], Path(p["path"])) for p in view["projects"]], [("Alpha", self.project)])
        self.assertEqual(self.tool("worklog_agy_call", session=session, viewId=view["viewId"], epoch=0,
                                   name="open_worklog_codex_panel", arguments={})["state"], "project_required")
        selected = self.select(view["viewId"], session=session)
        self.assertEqual([task["id"] for task in selected["tasks"]], [self.task["task_id"]])
        read = self.priority(view["viewId"], selected)
        self.assertEqual(self.tool("worklog_agy_call", session=other, **read)["code"], "stale_view")
        self.assertEqual(self.tool("worklog_agy_call", session=session, **read)["state"], "ready")
        self.assertEqual(self.cli("task-get", "T001")["result"]["priority"], "p1")

    def test_sidebar_suggests_the_unique_project_from_the_latest_agy_workspace(self):
        beta = self.home / "乙 项目"
        beta.mkdir()
        beta_id = self.cli("init", data={"name": "Beta"}, project=beta)["project_id"]
        alpha_subdir = self.project / "subdirectory"
        alpha_subdir.mkdir()
        native = self.home / ".gemini/antigravity/conversation_summaries.db"
        native.parent.mkdir(parents=True)
        db = sqlite3.connect(native)
        self.addCleanup(db.close)
        db.execute("PRAGMA journal_mode = WAL")
        db.execute("CREATE TABLE conversation_summaries (conversation_id TEXT PRIMARY KEY, "
                   "project_id TEXT, workspace_uris TEXT)")
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        alpha_session, beta_session, ambiguous, missing, remote, malformed = [str(uuid4()) for _ in range(6)]
        for session, uris in (
            (alpha_session, [self.project.as_uri(), alpha_subdir.as_uri()]),
            (beta_session, [beta.as_uri()]),
            (ambiguous, [self.project.as_uri(), beta.as_uri()]),
            (missing, [(self.project / "removed").as_uri()]),
            (remote, [beta.as_uri().replace("file://", "file://other-host"),
                      beta.as_uri().replace("file://", "file:///")]),
            (malformed, {"path": beta.as_uri()}),
        ):
            db.execute("INSERT INTO conversation_summaries VALUES (?, ?, ?)",
                       (session, str(uuid4()), json.dumps(uris)))
        db.commit()

        for session, project_id in ((alpha_session, self.keys["project_id"]), (beta_session, beta_id),
                                    (alpha_session, self.keys["project_id"])):
            opened = self.tool("worklog_agy_view", surface="project", session=session)
            self.assertEqual(opened.get("suggestedProjectId"), project_id)
            loaded = self.select(opened["viewId"], project=project_id, session=session)
            self.assertEqual(loaded["id"], project_id)
            self.tool("worklog_agy_close", viewId=opened["viewId"], session=session)

        for session in (None, ambiguous, missing, remote, malformed, str(uuid4())):
            with self.subTest(session=session):
                opened = self.tool("worklog_agy_view", surface="project", session=session)
                self.assertNotIn("suggestedProjectId", opened)
                self.assertEqual({p["id"] for p in opened["projects"]}, {self.keys["project_id"], beta_id})
        self.assertNotIn("suggestedProjectId", self.tool("worklog_agy_view", surface="dashboard",
                                                        session=alpha_session))

    def test_close_revokes_panel_while_save_waits_for_database_lock(self):
        view = self.tool("worklog_agy_view", surface="project")["viewId"]
        selected = self.select(view)
        db = sqlite3.connect(self.project / ".worklog/worklog.sqlite3")
        try:
            db.execute("BEGIN IMMEDIATE")
            pending = self.send("tools/call", {"name": "worklog_agy_call", "arguments": self.priority(view, selected)})
            self.assertFalse(select.select([self.process.stdout], [], [], 0.25)[0],
                             "The write replied while the database lock was held")
            self.assertEqual(self.tool("worklog_agy_close", viewId=view)["state"], "ready")
        finally:
            db.rollback()
            db.close()
        result = self.receive(pending)["structuredContent"]
        self.assertEqual(result["code"], "stale_view")
        self.assertIsNone(self.cli("task-get", "T001")["result"]["priority"])

    def test_running_plugin_rejects_new_writes_if_public_skill_batch_or_files_change(self):
        view = self.tool("worklog_agy_view", surface="project")["viewId"]
        data = self.select(view)
        self.assertEqual(data["state"], "ready")
        write = self.priority(view, data)
        for path in (self.skill/"scripts/release-version.json", self.skill/"scripts/panel_bridge.py"):
            before = path.read_bytes()
            path.write_bytes(b"{}" if path.suffix==".json" else before+b"\n")
            self.assertEqual(self.tool("worklog_agy_call",**write)["code"],"runtime_batch_mismatch")
            self.assertEqual(self.cli("task-get","T001")["result"]["revision"],self.task["revision"])
            path.write_bytes(before)
        self.assertEqual(self.tool("worklog_agy_call",**write)["state"],"ready")
        self.assertEqual(self.cli("task-get","T001")["result"]["priority"],"p1")

    def test_replaced_project_requires_a_fresh_selection(self):
        view = self.tool("worklog_agy_view",surface="project")["viewId"]
        self.tool("worklog_agy_select",viewId=view,projectId=self.keys["project_id"],epoch=1)
        original = self.home / "original-project"
        self.project.rename(original)
        self.project.mkdir()
        # Replace only this fixture database, keeping the original registry and path.
        new_home = self.home/"other-home"
        new_home.mkdir()
        replacement = new_home/"replacement"
        replacement.mkdir()
        subprocess.run([sys.executable,"-B",self.skill/"scripts/worklog.py","--project",replacement,"init"],
                       input=json.dumps({"name":"Replacement"}),text=True,check=True,capture_output=True,env={**self.env,"HOME":str(new_home)})
        shutil.copytree(replacement/".worklog",self.project/".worklog")
        self.assertEqual(self.tool("worklog_agy_call",viewId=view,epoch=1,name="open_worklog_codex_panel",arguments={})["code"],
                         "project_mismatch")

    def test_old_process_keeps_its_version_and_rejects_writes_after_both_packages_upgrade(self):
        view = self.tool("worklog_agy_view",surface="project")["viewId"]
        selected = self.select(view)
        archive = build_package(self.home, candidate_version="v0.90.1")
        bundle = build_local.build(self.home, archive, "0.90.1")
        with ZipFile(archive) as zipped:
            zipped.extractall(self.skill.parent)
        with ZipFile(bundle) as zipped:
            zipped.extractall(self.home / "bundle")
        self.assertEqual(self.rpc("initialize", {})["serverInfo"]["version"], "0.90.0")
        result = self.tool("worklog_agy_call", **self.priority(view, selected))
        self.assertEqual(result["code"], "runtime_batch_mismatch")
        self.assertEqual(self.cli("task-get","T001")["result"]["revision"],self.task["revision"])


if __name__ == "__main__":
    unittest.main()
