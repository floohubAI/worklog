"""Check a running packaged Agy server while its public Skill or selected project changes."""
import json
import os
from pathlib import Path
import shutil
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
        self.env = {**os.environ, "HOME": str(self.home), "PYTHONDONTWRITEBYTECODE": "1"}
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

    def cli(self, command, *args, data=None):
        raw = subprocess.check_output([sys.executable,"-B",self.skill/"scripts/worklog.py","--project",self.project,command,*args],
                                      input=json.dumps(data),text=True,env=self.env,cwd=self.home)
        return json.loads(raw)

    def rpc(self, method, params):
        self.seq += 1
        self.process.stdin.write(json.dumps({"jsonrpc":"2.0","id":self.seq,"method":method,"params":params})+"\n")
        self.process.stdin.flush()
        reply = json.loads(self.process.stdout.readline())
        self.assertEqual(reply["id"], self.seq)
        return reply["result"]

    def tool(self, helper, **args):
        return self.rpc("tools/call", {"name":helper,"arguments":args})["structuredContent"]

    def test_running_plugin_rejects_new_writes_if_public_skill_batch_or_files_change(self):
        view = self.tool("worklog_agy_view", surface="project")["viewId"]
        self.assertEqual(self.tool("worklog_agy_select",viewId=view,projectId=self.keys["project_id"],epoch=1)["state"],"ready")
        write = dict(viewId=view,epoch=1,name="mutate_worklog_task",arguments={"command":"task-set-priority","request":{
            **self.keys,"task_id":self.task["task_id"],"expected_revision":self.task["revision"],
            "operation_id":str(uuid4()),"priority":"p1"}})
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
        self.tool("worklog_agy_select",viewId=view,projectId=self.keys["project_id"],epoch=1)
        archive = build_package(self.home, candidate_version="v0.90.1")
        bundle = build_local.build(self.home, archive, "0.90.1")
        with ZipFile(archive) as zipped:
            zipped.extractall(self.skill.parent)
        with ZipFile(bundle) as zipped:
            zipped.extractall(self.home / "bundle")
        self.assertEqual(self.rpc("initialize", {})["serverInfo"]["version"], "0.90.0")
        result = self.tool("worklog_agy_call",viewId=view,epoch=1,name="mutate_worklog_task",arguments={
            "command":"task-set-priority","request":{**self.keys, "task_id":self.task["task_id"],
            "expected_revision":self.task["revision"],"operation_id":str(uuid4()),"priority":"p1"}})
        self.assertEqual(result["code"], "runtime_batch_mismatch")
        self.assertEqual(self.cli("task-get","T001")["result"]["revision"],self.task["revision"])


if __name__ == "__main__":
    unittest.main()
