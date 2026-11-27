"""Verify the approved scoring deadline without model or container execution."""
import copy
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from scripts.skilllearnbench.verifier_limits import install_verifier_timeouts, load_verifier_timeouts


class Config(SimpleNamespace):
    def model_copy(self, deep=False):
        return copy.deepcopy(self) if deep else copy.copy(self)


class VerifierBudgetTests(unittest.TestCase):
    def test_only_selected_verifier_changes_and_original_is_preserved(self):
        original = Config(verifier=Config(timeout_sec=900, env={'same': 'value'}),
                          agent=Config(timeout_sec=900), sandbox=Config(cpus=1, memory_mb=2048))
        class Task:
            def __init__(self, name):
                self.name, self.config = name, original
        install_verifier_timeouts(Task, {'nlp-paper-reproduction-1': 1800})
        selected = Task('nlp-paper-reproduction-1')
        other = Task('nlp-paper-reproduction-2')
        self.assertEqual(selected.config.verifier.timeout_sec, 1800)
        self.assertEqual(selected.config.agent.timeout_sec, 900)
        self.assertEqual(selected.config.sandbox, original.sandbox)
        self.assertEqual(selected.config.verifier.env, original.verifier.env)
        self.assertEqual(original.verifier.timeout_sec, 900)
        self.assertIs(other.config, original)
        self.assertEqual(other.config.verifier.timeout_sec, 900)
        self.assertEqual(selected.skilllearnbench_verifier_budget['native_timeout_sec'], 900)
        install_verifier_timeouts(Task, {'nlp-paper-reproduction-1': 1800})
        with self.assertRaises(ValueError):
            install_verifier_timeouts(Task, {'nlp-paper-reproduction-1': 3600})

    def test_config_is_explicit_and_rejects_invalid_budgets(self):
        path = Path(__file__).resolve().parents[1]/'configs/skilllearnbench/verifier-timeouts.toml'
        self.assertEqual(load_verifier_timeouts(path), {'nlp-paper-reproduction-1': 1800})
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'limits.toml'
            for value in ['0', '-1', 'nan', 'inf', 'true', '"1800"']:
                path.write_text('[tasks]\nexample = '+value)
                with self.subTest(value=value), self.assertRaises(ValueError):
                    load_verifier_timeouts(path)


if __name__ == '__main__':
    unittest.main()
