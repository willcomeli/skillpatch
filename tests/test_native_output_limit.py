"""ScienceWorld can delegate the output limit without changing other defaults."""
from dataclasses import replace
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from excutor.runner_common.launcher import ChatClient
from set_up.native_config import NativeRunConfig, load_native_config
from set_up.scienceworld_baselines import execution_toml


class NativeOutputLimitTests(unittest.TestCase):
    def config(self, root, limit=0):
        return NativeRunConfig("scienceworld", root / "tasks.json", root / "SKILL.md",
            "fixture", "KEY", "URL", None, 0.0, limit, 300, {"max_steps": 100}, root, 0)

    def test_zero_is_not_sent_as_an_api_token_limit(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            client = ChatClient(self.config(root), {"KEY": "fixture-key", "URL": "https://fixture.invalid/v1"})
            client.diagnostics_path = root / "responses.jsonl"
            response = {"choices": [{"message": {"content": "OK"}, "finish_reason": "stop"}],
                        "usage": {"completion_tokens": 7000}}
            with patch("excutor.runner_common.launcher.urlopen",
                       return_value=io.BytesIO(json.dumps(response).encode())) as request:
                self.assertEqual(client.chat([{"role": "user", "content": "Reply OK"}]), "OK")
            body = json.loads(request.call_args.args[0].data)
            self.assertNotIn("max_tokens", body)
            self.assertNotIn("max_completion_tokens", body)
            event = json.loads(client.diagnostics_path.read_text())
            self.assertIsNone(event["client_max_tokens"])
            self.assertEqual(event["usage"]["completion_tokens"], 7000)

    def test_explicit_legacy_limit_is_still_sent(self):
        client = ChatClient(self.config(Path("/tmp"), 4096),
                            {"KEY": "fixture-key", "URL": "https://fixture.invalid/v1"})
        response = {"choices": [{"message": {"content": "OK"}, "finish_reason": "stop"}]}
        with patch("excutor.runner_common.launcher.urlopen",
                   return_value=io.BytesIO(json.dumps(response).encode())) as request:
            client.chat([{"role": "user", "content": "Reply OK"}])
        self.assertEqual(json.loads(request.call_args.args[0].data)["max_tokens"], 4096)

    def test_scienceworld_unset_limit_survives_config_snapshot(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = self.config(root)
            path = root / "execution.toml"
            path.write_text(execution_toml(config))
            self.assertEqual(load_native_config(path), config)
            for limit in (-1,):
                path.write_text(execution_toml(replace(config, max_tokens=limit)))
                with self.assertRaises(ValueError):
                    load_native_config(path)
            path.write_text(execution_toml(replace(config, benchmark="appworld")))
            with self.assertRaises(ValueError):
                load_native_config(path)

    def test_invalid_programmatic_limits_fail_before_network(self):
        for value in (-1, None, True, "0"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    ChatClient(self.config(Path("/tmp"), value), {})
