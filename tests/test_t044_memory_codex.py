"""Exercise the Codex App Server protocol with a disposable executable and synthetic material."""

from pathlib import Path
import json
import os
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import worklog_memory_codex as codex
from worklog_memory_backend import _prompt, parse_draft
from worklog_store import WorklogError

FIXTURE = r'''
import json
import os
from pathlib import Path
import sys
import time

profile = Path(os.environ["CODEX_HOME"])
mode = (profile / "test-mode").read_text()
log = profile / "test-messages.jsonl"
assert sys.argv[1:3] == ["app-server", "--stdio"]
assert "--disable" in sys.argv and "hooks" in sys.argv
def emit(obj):
    print(json.dumps(obj), flush=True)

for line in sys.stdin:
    msg = json.loads(line)
    with log.open("a") as f:
        f.write(line)
    method = msg["method"]
    params = msg.get("params")
    if "id" not in msg:
        continue
    if method == "account/read":
        value = {"account": {"type": "chatgpt"}, "requiresOpenaiAuth": True}
    elif method == "thread/start":
        value = {"isolatedDynamicTools": mode != "missing_isolation",
                 "model": params["model"], "reasoningEffort": "high", "thread": {"id": "synthetic-thread"}}
    elif method == "turn/start":
        value = {"turn": {"id": "synthetic-turn"}}
    else:
        value = {}
    emit({"id": msg["id"], "result": value})
    if method == "turn/start":
        if mode == "timeout":
            time.sleep(10)
        elif mode == "malformed":
            print("[]", flush=True)
        else:
            scope = {"threadId": "synthetic-thread", "turnId": "synthetic-turn"}
            payload = {"memory": params["input"][0]["text"], "overview": "固定样本"}
            item = {"type": "commandExecution"} if mode == "tool" else {
                "type": "agentMessage", "phase": "final_answer", "text": json.dumps(payload)}
            emit({"method": "item/completed", "params": {**scope, "item": item}})
            emit({"method": "turn/completed",
                  "params": {**scope, "turn": {"id": "synthetic-turn", "status": "completed"}}})
'''

PLAN = {"scope": "project", "mode": "first", "material": {"titles": ["核对合成清单"]}}


class CodexAppServerTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.profile = self.home / ".codex"
        self.profile.mkdir()
        (self.profile / "config.toml").write_text('model = "fixture"\nmodel_reasoning_effort = "low"\n')
        executable = self.home / "codex-fixture"
        executable.write_text(f"#!{sys.executable}\n" + FIXTURE)
        executable.chmod(0o700)
        with patch.dict(os.environ, {"CODEX_HOME": str(self.profile)}):
            self.adapter = codex.CodexMemoryAdapter(self.home)
        self.adapter.executable = executable
        self.adapter.select(None, None)

    def generate(self, mode):
        (self.profile / "test-mode").write_text(mode)
        with self.adapter.prepare(PLAN, run="fixture") as execution:
            result = execution.finish(execution.start(), submit=lambda start: start())
        return result, execution.evidence

    def messages(self):
        return [json.loads(line) for line in (self.profile / "test-messages.jsonl").read_text().splitlines()]

    def test_handoff_uses_native_profile_and_exact_material_after_isolation(self):
        draft, evidence = self.generate("success")
        self.assertEqual(draft["memory"], _prompt(PLAN))
        self.assertEqual(evidence["native_auth"], "chatgpt")
        self.assertEqual(evidence["tool_events"], 0)
        thread = next(msg["params"] for msg in self.messages() if msg["method"] == "thread/start")
        self.assertEqual((thread["dynamicTools"], thread["environments"], thread["ephemeral"]), ([], [], True))
        turn = next(msg["params"] for msg in self.messages() if msg["method"] == "turn/start")
        self.assertEqual((turn["model"], turn["effort"]), ("fixture", "low"))

    def test_missing_isolation_rejects_before_submitting_material(self):
        with self.assertRaises(WorklogError) as error:
            self.generate("missing_isolation")
        self.assertEqual(error.exception.code, "memory_backend_tool_boundary")
        self.assertNotIn("turn/start", {msg["method"] for msg in self.messages()})

    def test_rejects_malformed_events_and_tool_activity(self):
        for mode, code in (("malformed", "invalid_memory_backend_event"), ("tool", "memory_backend_tool_boundary")):
            with self.subTest(mode=mode), self.assertRaises(WorklogError) as error:
                self.generate(mode)
            self.assertEqual(error.exception.code, code)

    def test_model_wait_has_deadline(self):
        with patch.object(codex, "MODEL_TIMEOUT_SECONDS", 1), self.assertRaises(WorklogError) as error:
            self.generate("timeout")
        self.assertEqual(error.exception.code, "memory_backend_timeout")

    def test_draft_parser_rejects_duplicate_keys_and_non_json(self):
        for text in ('{"memory":"old","memory":"new"}', '{"memory": NaN}', '[]', '{}\n{}'):
            with self.subTest(text=text), self.assertRaises(WorklogError):
                parse_draft(text)


if __name__ == "__main__":
    unittest.main()
