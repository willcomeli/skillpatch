"""Public import compatibility and lazy optional baseline dependencies."""

import importlib
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch


class BaselineLayoutTests(unittest.TestCase):
    def test_legacy_trace2skill_imports_share_the_canonical_modules(self):
        for name in ("results", "upstream", "pipeline"):
            legacy_name = "evolution" if name == "pipeline" else name
            with self.subTest(name=name):
                current = importlib.import_module("method.trace2skill." + name)
                legacy = importlib.import_module("method_input_adapters.trace2skill." + legacy_name)
                self.assertIs(legacy, current)

    def test_legacy_skillopt_training_keeps_runtime_patching_compatible(self):
        current = importlib.import_module("method.skillopt.pipeline")
        legacy = importlib.import_module("method_input_adapters.skillopt.training")
        self.assertIs(current, legacy)
        marker = object()
        with patch.object(legacy, "SharedExecutorBridge", marker):
            self.assertIs(current.SharedExecutorBridge, marker)

    def test_cli_help_does_not_require_optional_model_packages(self):
        code = """
import builtins
original_import = builtins.__import__
def checked_import(name, *args, **kwargs):
    if name == "openai" or name.startswith("openai.") or name == "skillopt" or name.startswith("skillopt."):
        raise ModuleNotFoundError("Optional package must remain lazy: " + name, name=name)
    return original_import(name, *args, **kwargs)
builtins.__import__ = checked_import
from set_up.cli import main
main(["baselines", "--help"])
"""
        result = subprocess.run(
            [sys.executable, "-c", code],
            cwd=Path(__file__).resolve().parents[1],
            text=True, capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("skillopt-train", result.stdout)
        self.assertIn("trace2skill-evolve", result.stdout)


if __name__ == "__main__":
    unittest.main()
