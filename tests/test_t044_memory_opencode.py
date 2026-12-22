import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from worklog_memory_opencode import GENERATE_TEXT, OpenCodeExecution, OpenCodeMemoryAdapter
from worklog_store import WorklogError


class OpenCodeOptionsTests(unittest.TestCase):
    def test_native_model_and_variants_without_returning_provider_settings(self):
        with TemporaryDirectory() as directory, patch.dict("os.environ", {}, clear=True):
            home = Path(directory).resolve()
            config = home / ".config/opencode/opencode.jsonc"
            config.parent.mkdir(parents=True)
            config.write_text('''{
                // OpenCode 2 uses this native provider and variant shape.
                "model": "example/team/draft",
                "providers": {"example": {
                    "settings": {"apiKey": "{file:synthetic.key}"},
                    "models": {
                        "team/draft": {"variants": [{"id": "low", "settings": {}}, {"id": "high"}]},
                        "video": {"type": "video"},
                        "disabled": {"disabled": true},
                    },
                }},
            }''', encoding="utf-8")
            credential = config.with_name("synthetic.key")
            credential.write_text("fake provider credential", encoding="utf-8")
            adapter = OpenCodeMemoryAdapter(home)
            self.assertEqual(adapter.config_path, config)
            self.assertEqual(adapter.options(), {
                "models": [{"id": "example/team/draft", "reasoning": ["high", "low"]}],
                "default_model": "example/team/draft",
                "default_reasoning": None,
            })
            before = adapter.credential_revision()
            credential.write_text("changed fake credential", encoding="utf-8")
            self.assertNotEqual(before, adapter.credential_revision())
            adapter.select(None, "low")
            self.assertEqual((adapter.model, adapter.reasoning), ("example/team/draft", "low"))


class OpenCodeExecutionTests(unittest.TestCase):
    def setUp(self):
        self.service = Mock()
        self.execution = OpenCodeExecution(self.service, "synthetic input", "example/team/draft", "low", 123)
        self.missing = (404, {"_tag": "ModelNotFoundError", "providerID": "example", "modelID": "team/draft"})
        self.valid = (200, {"data": {"text": '{"memory":"合成记忆","overview":"合成概览"}'}})

    def test_same_service_cold_start_resubmits_through_guard(self):
        self.service.receive.side_effect = [self.missing, self.valid]
        submit = Mock(side_effect=lambda start: start())
        with patch("worklog_memory_opencode.time.sleep"):
            draft = self.execution.finish(submit(self.execution.start), submit=submit)
        self.assertEqual(draft, {"memory": "合成记忆", "overview": "合成概览"})
        self.assertEqual(submit.call_count, 2)
        self.assertEqual(self.execution.evidence["cold_start_retries"], 1)
        self.assertEqual(self.service.send.call_args_list[0], self.service.send.call_args_list[1])
        method, route, payload = self.service.send.call_args.args
        self.assertEqual((method, route), ("POST", GENERATE_TEXT))
        self.assertEqual(json.loads(payload), {
            "prompt": "synthetic input", "model": {"providerID": "example", "id": "team/draft", "variant": "low"},
        })

    def test_stale_lease_stops_cold_start_retry(self):
        self.service.receive.return_value = self.missing
        submit = Mock(side_effect=WorklogError("stale_memory_run", "run was closed"))
        with patch("worklog_memory_opencode.time.sleep"), self.assertRaises(WorklogError) as raised:
            self.execution.finish(self.execution.start(), submit=submit)
        self.assertEqual(raised.exception.code, "stale_memory_run")
        self.service.send.assert_called_once()

    def test_provider_failures_do_not_resubmit_or_leak_diagnostics(self):
        for response, expected in (
            ((404, {"_tag": "ModelNotFoundError", "providerID": "other", "modelID": "team/draft"}),
             "memory_backend_failed"),
            ((502, {"_tag": "ProviderRequestError", "reason": "authentication", "message": "provider secret"}),
             "memory_auth_failed"),
            ((200, {"data": {"text": '{"memory":"a","memory":"b"}'}}), "invalid_memory_draft"),
        ):
            with self.subTest(expected=expected):
                self.service.receive.return_value = response
                submit = Mock()
                with self.assertRaises(WorklogError) as raised:
                    self.execution.finish(self.execution.start(), submit=submit)
                self.assertEqual(raised.exception.code, expected)
                self.assertNotIn("provider secret", str(raised.exception))
                submit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
