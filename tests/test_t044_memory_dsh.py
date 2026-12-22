"""Regression checks for DSH configuration, tool isolation, and terminal drafts."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from worklog_memory_backend import parse_draft
from worklog_memory_dsh import (
    DshMemoryAdapter,
    PROFILE,
    REQUIRED_PLUGINS,
    _check_profile,
    _final_text,
    _patch,
    _profile_settings,
)
from worklog_store import WorklogError


class DshMemoryTest(unittest.TestCase):
    def test_profile_layer_updates_selection_without_replacing_other_models(self):
        models = [{"id": "Auto", "reasoningEfforts": {"low": "low", "max": "max"}},
                  {"id": "Other", "reasoningEfforts": False}]
        rows = [
            {"id": "agent-default-model", "config": {"provider": "gateway", "model": "Auto"}},
            {"id": "llm-pi-ai", "providers": {
                "gateway": {"api": "openai-completions", "apiKeyEnv": "LOCAL_GATEWAY_KEY",
                            "baseURL": "https://example.invalid/v1", "models": models},
                "unsafe": {"api": "openai-completions", "apiKeyEnv": "OTHER_KEY",
                           "baseURL": "http://example.invalid/v1", "models": models},
            }},
            {"id": "agent-default-model", "config": {"reasoningEffort": "max"}},
            {"id": "llm-pi-ai", "providers": {"gateway": {"timeoutMs": 30000}}},
        ]
        model_options, default_model, default_reasoning = _profile_settings(rows)
        self.assertEqual((default_model, default_reasoning), ("gateway/Auto", "max"))
        self.assertEqual(list(model_options), ["gateway/Auto", "gateway/Other"])
        self.assertEqual(model_options["gateway/Auto"][3], ["low", "max"])
        self.assertEqual(model_options["gateway/Other"][3], [])
        self.assertEqual(model_options["gateway/Auto"][1]["timeoutMs"], 30000)
        with TemporaryDirectory() as home, patch.dict("os.environ", {}, clear=True):
            adapter = DshMemoryAdapter(Path(home))
            adapter._settings = (model_options, default_model, default_reasoning)
            self.assertEqual(adapter.options()["default_reasoning"], "max")
            self.assertEqual(adapter.select(None, None).reasoning, "max")
            self.assertIsNone(adapter.select("gateway/Other", None).reasoning)
            with self.assertRaisesRegex(WorklogError, "不支持"):
                adapter.select("gateway/Other", "max")

    def test_profile_disables_unknown_plugins_and_rejects_replacement(self):
        allowlist = json.loads(PROFILE.read_text(encoding="utf-8"))
        settings = {"credentials": {"path": "/synthetic/credential", "watch": False}}
        required = [{"id": key, "name": allowlist[key]} for key in REQUIRED_PLUGINS]
        credentials = {"id": "credentials", "name": allowlist["credentials"]}
        unknown = {"id": "new-execution-tool", "name": "new-execution-tool"}
        patch_rows = _patch([credentials, unknown], allowlist, settings)
        self.assertEqual(patch_rows, [{"id": "new-execution-tool", "disabled": True},
                                      {"id": "credentials", "disabled": False,
                                       "config": settings["credentials"]}])
        credentials["config"] = settings["credentials"]
        self.assertEqual(_check_profile([*required, credentials, {**unknown, "disabled": True}],
                                            allowlist, settings),
                         sorted(REQUIRED_PLUGINS | {"credentials"}))
        for rows in ([credentials, unknown], [{**credentials, "name": "unexpected-plugin"}],
                     [{**credentials, "config": {"watch": True}}], [credentials, credentials]):
            with self.subTest(rows=rows), self.assertRaises(WorklogError):
                _check_profile([*required, *rows], allowlist, settings)

    def test_accepts_only_one_completed_final_draft(self):
        def events(*items):
            return b"\n".join(json.dumps(item).encode() for item in items)

        draft = {"memory": "设备原型已完成", "overview": "设备原型"}
        streamed = {"type": "text", "text": "ignored streamed text"}
        final = {"type": "final", "text": json.dumps(draft), "reason": {"kind": "completed"}}
        self.assertEqual(parse_draft(_final_text(events(streamed, final), b"", 0)), draft)
        for stream in (events(streamed), events(final, final), events(final, {"type": "tool_call"}),
                       events(final, {"type": "tool_result"}), events(final, {"type": []}),
                       b"not a structured event"):
            with self.subTest(stream=stream), self.assertRaises(WorklogError):
                _final_text(stream, b"", 0)

    def test_failure_diagnostics_hide_credentials_and_provider_details(self):
        out = b'{"type":"final","reason":{"kind":"error","code":"MISSING_CREDENTIAL"},"text":""}'
        with self.assertRaises(WorklogError) as failed:
            _final_text(out, b"PRIVATE_TEST_DIAGNOSTIC", 1)
        self.assertEqual(failed.exception.code, "memory_auth_failed")
        self.assertNotIn("PRIVATE_TEST_DIAGNOSTIC", str(failed.exception))
        reason = {"kind": "error", "error": {"message": "redacted", "code": "AUTH", "status": 401}}
        out = json.dumps({"type": "final", "reason": reason, "text": ""}).encode()
        with self.assertRaises(WorklogError) as rejected:
            _final_text(out, b"", 1)
        self.assertEqual(rejected.exception.code, "memory_auth_failed")
        with self.assertRaises(WorklogError) as isolation:
            _final_text(b"", b"sandbox-exec: sandbox_apply: Operation not permitted", 1)
        self.assertEqual(isolation.exception.code, "memory_backend_unavailable")
