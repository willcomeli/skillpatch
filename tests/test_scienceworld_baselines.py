import argparse
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from method_input_adapters.execution import SharedExecutorBridge
from set_up.native_config import NativeRunConfig, load_native_config
from set_up.scienceworld_baselines import (ScienceWorldBridge, add_command, execution_toml, freeze_final)
from excutor.executor_adapter.storage import write_json


class ScienceWorldBaselineTests(unittest.TestCase):
    def test_cli_passes_resume_and_imported_scores_into_trainer(self):
        from set_up.scienceworld_baselines import run
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "skillopt/optimization").mkdir(parents=True)
            write_json(root / "inputs/optimizer.json", {"model": "fixture", "base_url": "https://fixture.invalid"})
            reused = {"validation": {"archive": "/fixture/score.json", "sha256": "fixture"}}
            write_json(root / "inputs/validation_reuse.json", {"results": reused})
            parser = argparse.ArgumentParser()
            add_command(parser.add_subparsers())
            args = parser.parse_args(["baselines", "--method", "skillopt", "--output", str(root),
                                     "--resume-optimization"])
            environment = {"METHOD_MODEL": "fixture", "METHOD_API_KEY": "fixture-key",
                           "METHOD_BASE_URL": "https://fixture.invalid",
                           "EXECUTION_BASE_URL": "https://fixture.invalid"}
            with patch("set_up.scienceworld_baselines.load_environment", return_value=environment), \
                    patch("set_up.scienceworld_baselines.prepare", return_value={"method_model": "fixture"}), \
                    patch("set_up.scienceworld_baselines.load_manifest",
                          return_value={"execution_endpoint": "https://fixture.invalid"}), \
                    patch("method.skillopt.pipeline.train", side_effect=ValueError("Stop before paid work")) as train, \
                    patch("builtins.print"):
                self.assertEqual(run(args), 2)
            self.assertTrue(train.call_args.kwargs["resume"])
            bridge = train.call_args.kwargs["execution_bridge"]
            self.assertTrue(bridge.resume)
            self.assertEqual(bridge.initial_validation, reused)

    def test_epoch_override_and_explicit_resume_are_exposed(self):
        parser = argparse.ArgumentParser()
        add_command(parser.add_subparsers())
        for epochs in (3, 5):
            args = parser.parse_args(["baselines", "--method", "skillopt", "--output", "/tmp/new",
                                     "--skillopt-epochs", str(epochs), "--execution-max-tokens", "0", "--resume-optimization"])
            self.assertEqual(args.skillopt_epochs, epochs)
            self.assertEqual(args.execution_max_tokens, 0)
            self.assertTrue(args.resume_optimization)

    def test_rejected_restart_does_not_overwrite_completed_method_result(self):
        from set_up.scienceworld_baselines import run
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            previous = root / "skillopt/result.json"
            write_json(previous, {"status": "completed", "preserve": True})
            before = previous.read_bytes()
            parser = argparse.ArgumentParser()
            add_command(parser.add_subparsers())
            args = parser.parse_args(["baselines", "--method", "skillopt", "--output", str(root)])
            with patch("set_up.scienceworld_baselines.load_environment", return_value={"METHOD_MODEL": "fixture",
                        "METHOD_API_KEY": "fixture-key", "METHOD_BASE_URL": "https://fixture.invalid"}), \
                    patch("set_up.scienceworld_baselines.prepare", side_effect=ValueError("Frozen inputs changed")), \
                    patch("builtins.print"):
                self.assertEqual(run(args), 2)
            self.assertEqual(previous.read_bytes(), before)

    def test_cli_exposes_both_methods(self):
        parser = argparse.ArgumentParser()
        add_command(parser.add_subparsers())
        for method in ("skillopt", "trace2skill"):
            args = parser.parse_args(["baselines", "--method", method, "--output", "/tmp/new"])
            self.assertEqual(args.method, method)
            self.assertTrue(callable(args.handler))

    def test_frozen_native_config_keeps_model_budget_and_options(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            original = NativeRunConfig("scienceworld", root / "tasks.json", root / "SKILL.md", "frozen-model",
                "EXECUTION_API_KEY", "EXECUTION_BASE_URL", None, 0.0, 4096, 300,
                {"auto_server": True, "max_steps": 100, "use_admissible_actions": False, "server_port_start": 33000}, root, 0)
            config = root / "config.toml"
            config.write_text(execution_toml(original))
            self.assertEqual(load_native_config(config), original)

    def test_valid_failed_task_is_not_retried(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "candidate"
            archive = Path(temporary) / "official-failure.json"
            with patch.object(SharedExecutorBridge, "run", return_value=archive) as execute:
                self.assertEqual(ScienceWorldBridge({}).run({}, "unchanged", output), archive)
            self.assertEqual(execute.call_count, 1)

    def test_only_unscored_transient_failure_is_retried(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "candidate"
            archive = Path(temporary) / "valid.json"
            calls = []
            def execute(entry, text, attempt, *, skill_dir=None):
                calls.append(attempt)
                if len(calls) == 1:
                    (attempt / "execution").mkdir(parents=True)
                    write_json(attempt / "execution/result.json", {"status": "backend_error", "errors": ["Connection timed out"]})
                    raise ValueError("Unscored shared execution")
                return archive
            with patch.object(SharedExecutorBridge, "run", side_effect=execute), patch("set_up.scienceworld_baselines.time.sleep"):
                self.assertEqual(ScienceWorldBridge({}).run({}, "unchanged", output), archive)
            self.assertEqual(len(calls), 2)
            self.assertTrue((calls[0] / "unscored.json").exists())

    def test_authentication_error_is_not_retried(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "candidate"
            def execute(entry, text, attempt, *, skill_dir=None):
                (attempt / "execution").mkdir(parents=True)
                write_json(attempt / "execution/result.json", {"status": "backend_error", "errors": ["HTTP 401"]})
                raise ValueError("Authentication failed")
            with patch.object(SharedExecutorBridge, "run", side_effect=execute) as run:
                with self.assertRaises(ValueError):
                    ScienceWorldBridge({}).run({}, "unchanged", output)
            self.assertEqual(run.call_count, 1)

    def test_delivered_skill_cannot_diverge_from_selected_skill(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            optimization = output / "skillopt/optimization"
            optimization.mkdir(parents=True)
            write_json(output / "plan.json", {"frozen": True})
            write_json(optimization / "history.json", [])
            (optimization / "best_skill.md").write_text("# Selected Skill\nKeep this exact version.\n")
            final = freeze_final(output, "skillopt")
            (final / "delivered_skill.md").write_text("Tampered text")
            with self.assertRaisesRegex(ValueError, "Delivered baseline"):
                freeze_final(output, "skillopt")
