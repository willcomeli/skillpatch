"""Task adaptation and shared execution contracts; no Docker or model calls."""

from dataclasses import replace
import json
from pathlib import Path
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from excutor.executor_adapter.models import BackendRun, RunRequest
from excutor.executor_adapter.registry import get_execution_adapter, register_execution_adapter
from excutor.executor_adapter.skilllearnbench import SkillLearnBenchExecutionAdapter
from excutor.executor_adapter.storage import hash_manifest, sha256_file
from excutor.excutor_runners.benchflow import BenchFlowBackend, build_config
from excutor.excutors import Executor
from set_up.config import load_config


CONFIG = '''version = "1.0"
[metadata]
category = "document-processing"
tags = ["pdf", "forms"]
[verifier]
timeout_sec = 600.0
[agent]
timeout_sec = 900.0
[environment]
build_timeout_sec = 600.0
cpus = 1
memory_mb = 4096
storage_mb = 10240
gpus = 0
allow_internet = true
'''


class SkillLearnBenchAdapterTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "tasks" / "court-form-filling" / "court-form-filling-1"
        self.adapter = SkillLearnBenchExecutionAdapter()
        self.destination = self.root / "snapshot"
        for name, content in {
            "instruction.md": "Fill in the supplied PDF.\nKeep the original wording.\n",
            "task.toml": CONFIG,
            "environment/Dockerfile": "FROM fixture\nWORKDIR /root\nCOPY skills /root/.agents/skills\n",
            "tests/test.sh": "#!/bin/bash\npython /tests/check.py\n",
            "tests/check.py": "# official verifier fixture\n",
            "solution/solve.sh": "# reference solution, not agent input\n",
        }.items():
            self.write(self.source / name, content)
        (self.source / "environment/input.pdf").write_bytes(b"%PDF-1.4\n\x00\xff")
        (self.source / "environment/empty").mkdir()
        self.skills = self.root / "skills" / "human_authored" / "court-form-filling"
        self.write(self.skills / "pdf-forms/SKILL.md", "---\nname: pdf-forms\n---\nFill PDF forms.\n")
        self.write(self.skills / "pdf-forms/scripts/fill.py", "# skill resource\n")

    @staticmethod
    def write(path, content):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def request(self, **changes):
        request = RunRequest("skilllearnbench", self.source, "openhands", "fixture-model",
                             ("fixture-bench",), skill_mode="no-skill", sandbox_user="root")
        return replace(request, **changes)

    def test_registry_selects_builtin_and_reserves_its_name(self):
        self.assertIsInstance(get_execution_adapter("skilllearnbench"), SkillLearnBenchExecutionAdapter)
        with self.assertRaisesRegex(ValueError, "already registered"):
            register_execution_adapter("skilllearnbench", lambda: self.adapter)

    def test_native_layout_resources_provenance_and_prompt_are_preserved(self):
        source_hashes = {p.relative_to(self.source).as_posix(): sha256_file(p)
                         for p in self.source.rglob("*") if p.is_file()}
        task = self.adapter.prepare(self.request(), self.destination)
        self.assertEqual(task.benchmark, "skilllearnbench")
        self.assertEqual(task.task_id, "court-form-filling-1")
        self.assertEqual(task.task_document.name, "instruction.md")
        for name in ("instruction.md", "environment/input.pdf", "tests/test.sh", "tests/check.py", "solution/solve.sh"):
            self.assertEqual((task.task_dir / name).read_bytes(), (self.source / name).read_bytes())
        self.assertTrue((task.task_dir / "environment/empty").is_dir())
        self.assertEqual((task.task_dir / ".skilllearnbench/task.toml").read_text(), CONFIG)
        self.assertEqual(tomllib.loads((task.task_dir / "task.toml").read_text()), tomllib.loads(CONFIG))
        self.assertFalse((task.task_dir / "task.md").exists())
        self.assertEqual(task.task_digest, hash_manifest(task.file_hashes))
        self.assertTrue(all(sha256_file(task.task_dir / name) == digest for name, digest in task.file_hashes.items()))
        manifest = json.loads(task.manifest_path.read_text())
        self.assertEqual(manifest["benchmark"], "skilllearnbench")
        self.assertEqual(manifest["source"]["file_hashes"], source_hashes)
        task.task_document.write_text("Edited snapshot")
        self.assertEqual(sha256_file(self.source / "instruction.md"), source_hashes["instruction.md"])

    def test_external_family_skillpack_uses_shared_deployment_and_prompt(self):
        self.write(self.source / "environment/skills/oracle/SKILL.md", "Do not use the oracle")
        request = self.request(skill_mode="with-skill", skills_dir=self.skills)
        result = Executor(self.adapter, BenchFlowBackend()).run(request, self.root / "run", {}, prepare_only=True)
        self.assertEqual(result.status, "prepared", result.errors)
        task = result.prepared
        self.assertFalse((task.skills_dir / "oracle").exists())
        self.assertTrue((task.skills_dir / "pdf-forms/scripts/fill.py").is_file())
        self.assertEqual(task.skill_digest, hash_manifest({
            p.relative_to(self.skills).as_posix(): sha256_file(p) for p in self.skills.rglob("*") if p.is_file()
        }))
        config = build_config(request, task, self.root / "run")
        self.assertEqual(config["include"], [self.source.name])
        self.assertEqual(config["tasks_dir"], str(task.task_dir.resolve()))
        self.assertEqual(config["sandbox_user"], "root")
        self.assertIn("Fill in the supplied PDF.", config["prompts"][0])
        self.assertIn("pdf-forms", config["prompts"][0])
        self.assertIsNone(result.execution)
        self.assertTrue((self.source / "environment/skills/oracle/SKILL.md").is_file())

    def test_no_skill_provides_empty_docker_copy_directory(self):
        for bundled in (False, True):
            with self.subTest(bundled=bundled):
                if bundled:
                    self.write(self.source / "environment/skills/oracle/SKILL.md", "Oracle")
                task = self.adapter.prepare(self.request(), self.root / str(bundled))
                skills = task.task_dir / "environment/skills"
                self.assertTrue(skills.is_dir())
                self.assertEqual(list(skills.iterdir()), [])
                self.assertIsNone(task.skills_dir)
                self.assertIsNone(task.skill_digest)
                if bundled:
                    self.assertTrue((self.source / "environment/skills/oracle/SKILL.md").exists())

    def test_task_labels_and_evaluation_extensions_do_not_become_backend_identity(self):
        extended = CONFIG + '''
[task]
name = "A human task title"
id = "family-1"
category = "forms"
difficulty = "easy"
[evaluation]
required_files = ["/root/output.pdf"]
'''
        self.write(self.source / "task.toml", extended)
        task = self.adapter.prepare(self.request(), self.destination)
        config = tomllib.loads((task.task_dir / "task.toml").read_text())
        self.assertNotIn("task", config)
        self.assertNotIn("evaluation", config)
        self.assertEqual(config["metadata"]["skilllearnbench"]["task"]["name"], "A human task title")
        self.assertEqual(config["metadata"]["skilllearnbench"]["evaluation"]["required_files"], ["/root/output.pdf"])
        self.assertEqual(task.task_id, self.source.name)
        self.assertEqual((task.task_dir / ".skilllearnbench/task.toml").read_text(), extended)

    def test_required_environment_is_forwarded_by_name_without_reading_credentials(self):
        self.write(self.source / "task.toml", CONFIG + 'required_env = ["GH_TOKEN"]\n')
        with patch.dict("os.environ", {"GH_TOKEN": "private-fixture-token"}):
            task = self.adapter.prepare(self.request(), self.destination)
        config = tomllib.loads((task.task_dir / "task.toml").read_text())
        self.assertNotIn("required_env", config["environment"])
        self.assertEqual(config["environment"]["env"]["GH_TOKEN"], "${GH_TOKEN}")
        manifest = task.manifest_path.read_text()
        self.assertIn('"required_environment": [', manifest)
        self.assertNotIn("private-fixture-token", manifest + (task.task_dir / "task.toml").read_text())

    def test_invalid_or_conflicting_required_environment_fails_before_copy(self):
        for extra in ('required_env = "GH_TOKEN"', 'required_env = ["GH-TOKEN"]',
                      'required_env = ["GH_TOKEN"]\n[environment.env]\nGH_TOKEN = "hardcoded"'):
            with self.subTest(extra=extra):
                self.write(self.source / "task.toml", CONFIG + extra + "\n")
                with self.assertRaisesRegex(ValueError, "required_env"):
                    self.adapter.prepare(self.request(), self.destination)
                self.assertFalse(self.destination.exists())

    def test_required_files_and_malformed_toml_fail_before_copy(self):
        for name in self.adapter.required_files:
            with self.subTest(name=name):
                path = self.source / name
                content = path.read_bytes()
                path.unlink()
                with self.assertRaisesRegex(ValueError, "required file"):
                    self.adapter.prepare(self.request(), self.destination)
                path.write_bytes(content)
                self.assertFalse(self.destination.exists())
        self.write(self.source / "task.toml", "[broken")
        with self.assertRaises(ValueError):
            self.adapter.prepare(self.request(), self.destination)
        self.assertFalse(self.destination.exists())

    def test_mixed_layout_and_implicit_oracle_skills_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "explicit external skills_dir"):
            self.adapter.prepare(self.request(skill_mode="with-skill"), self.destination)
        with self.assertRaisesRegex(ValueError, "no-skill"):
            self.adapter.prepare(self.request(skills_dir=self.skills), self.destination)
        self.write(self.source / "task.md", "Conflicting task")
        with self.assertRaisesRegex(ValueError, "Ambiguous"):
            self.adapter.prepare(self.request(), self.destination)
        self.assertFalse(self.destination.exists())

    def test_official_reward_and_ctrf_flow_through_shared_executor(self):
        class Backend:
            def run(backend, request, task, run_dir, environment):
                verifier = run_dir / "verifier"
                verifier.mkdir()
                (verifier / "reward.txt").write_text("0\n")
                (verifier / "ctrf.json").write_text(json.dumps({"results": {
                    "tests": [{"name": "required-field", "status": "failed"}]
                }}))
                return BackendRun("completed", verifier_dir=verifier)

        result = Executor(self.adapter, Backend()).run(self.request(), self.root / "run", {})
        self.assertEqual(result.status, "completed", result.errors)
        self.assertEqual(result.feedback.status, "scored")
        self.assertIs(result.feedback.passed, False)
        self.assertEqual(result.feedback.metrics["reward"], 0)
        self.assertEqual(result.feedback.tests[0]["status"], "failed")

    def test_standard_config_loader_routes_to_existing_backend(self):
        config_path = self.root / "run.toml"
        self.write(config_path, f'''[task]
benchmark = "skilllearnbench"
path = {json.dumps(str(self.source))}
skill_mode = "no-skill"
[agent]
name = "openhands"
model = "fixture-model"
[runtime]
backend = "benchflow"
sandbox_user = "root"
''')
        request, _ = load_config(config_path)
        result = Executor(get_execution_adapter(request.benchmark), BenchFlowBackend()).run(
            request, self.root / "prepared", {}, prepare_only=True)
        self.assertEqual(result.status, "prepared", result.errors)
        self.assertEqual(result.prepared.task_document.name, "instruction.md")


if __name__ == "__main__":
    unittest.main()
