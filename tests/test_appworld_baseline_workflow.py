"""Exercise baseline pipeline overlap without model or environment calls."""

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest

from excutor.executor_adapter.storage import write_json


class BaselineWorkflowTests(unittest.TestCase):
    def test_selected_method_testing_starts_before_the_other_optimization_finishes(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "run"
            write_json(root / "optimization/result.json", {
                "status": "running", "phase": "trace2skill",
                "methods": {"skillopt": {"status": "completed"}, "trace2skill": {"status": "running"}},
            })
            write_json(root / "optimization/skillopt/result.json", {"status": "completed"})
            events = Path(temp) / "events.jsonl"
            fake = Path(temp) / "fake-python"
            delegate = repr(sys.executable)
            fake.write_text("#!" + sys.executable + "\n" + """
import json,os,sys
from pathlib import Path
if sys.argv[1] == "-":
    os.execv(DELEGATE, [DELEGATE, *sys.argv[1:]])
args=sys.argv[1:]
output=Path(args[args.index("--output")+1])
method="skillopt" if "skillopt" in output.parts else "trace2skill"
kind="evaluate" if "evaluate" in args else "compare" if "compare" in args else "export"
state=json.loads((Path(os.environ["MOCK_RUN_ROOT"])/"optimization/result.json").read_text())
row={"kind":kind,"method":method,"optimization_status":state["status"]}
fd=os.open(os.environ["MOCK_EVENTS"],os.O_WRONLY|os.O_CREAT|os.O_APPEND,0o600)
os.write(fd,(json.dumps(row)+"\\n").encode())
os.close(fd)
""".replace("DELEGATE", delegate))
            fake.chmod(0o755)
            bin_dir = Path(temp) / "bin"
            bin_dir.mkdir()
            sleep = bin_dir / "sleep"
            sleep.write_text("#!/bin/sh\nexec /bin/sleep 0.05\n")
            sleep.chmod(0o755)
            env = {**os.environ, "SKILLPATCH_PYTHON": str(fake), "MOCK_RUN_ROOT": str(root),
                   "MOCK_EVENTS": str(events), "PATH": str(bin_dir) + os.pathsep + os.environ.get("PATH", "")}
            command = ["bash", str(Path(__file__).resolve().parents[1] / "scripts/appworld/run_baselines.sh"),
                       str(root), str(Path(temp) / "manifest.json"), str(Path(temp) / "models.env")]
            process = subprocess.Popen(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       text=True, start_new_session=True)
            try:
                deadline = time.monotonic() + 10
                found = None
                while time.monotonic() < deadline:
                    rows = [json.loads(line) for line in events.read_text().splitlines()] if events.exists() else []
                    found = next((row for row in rows if row["kind"] == "evaluate" and row["method"] == "skillopt"), None)
                    if found or process.poll() is not None:
                        break
                    time.sleep(0.05)
                self.assertIsNotNone(found, "SkillOpt test waited for the whole optimization batch")
                self.assertEqual(found["optimization_status"], "running")
                write_json(root / "optimization/trace2skill/result.json", {"status": "completed"})
                write_json(root / "optimization/result.json", {
                    "status": "completed", "phase": "finished",
                    "methods": {"skillopt": {"status": "completed"}, "trace2skill": {"status": "completed"}},
                })
                (root / "optimization.exit_code").write_text("0\n")
                stdout, stderr = process.communicate(timeout=10)
                self.assertEqual(process.returncode, 0, stdout + stderr)
                rows = [json.loads(line) for line in events.read_text().splitlines()]
                self.assertEqual(sum(row["kind"] == "evaluate" for row in rows), 2)
                self.assertEqual(sum(row["kind"] == "compare" for row in rows), 1)
                self.assertEqual((root / "evaluation.exit_code").read_text().strip(), "0")
            finally:
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGTERM)
                    process.communicate(timeout=5)


if __name__ == "__main__":
    unittest.main()
