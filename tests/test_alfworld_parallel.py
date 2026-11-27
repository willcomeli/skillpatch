"""Real subprocess scheduling and task-order tests; no environment/model calls."""
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from scripts.alfworld.parallel import ordered_map, run_baselines


class ParallelExperimentTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def test_task_limit_is_ten_and_results_keep_manifest_order(self):
        lock = threading.Lock()
        active, maximum = 0, 0
        def task(value):
            nonlocal active, maximum
            with lock:
                active += 1
                maximum = max(maximum, active)
            time.sleep(0.03)
            with lock:
                active -= 1
            return value * 2
        self.assertEqual(ordered_map(task, range(25), 10), [i * 2 for i in range(25)])
        self.assertEqual(maximum, 10)

    def run_scheduler(self, failure=False):
        script = self.root / 'worker.py'
        events = self.root / 'events.jsonl'
        script.write_text('''import json,sys,time
from pathlib import Path
path,name,fail=sys.argv[1:]
def emit(event):
 with Path(path).open('a') as f:
  f.write(json.dumps({'name':name,'event':event,'time':time.time()})+'\\n')
emit('start')
time.sleep(0.15 if name=='a' else 0.35)
emit('end')
sys.exit(7 if fail=='yes' and name=='a' else 0)
''')
        def command(name):
            return [sys.executable, str(script), str(events), name, 'yes' if failure else 'no']
        code = run_baselines(self.root, ('a', 'b', 'c', 'd'), dict(os.environ), command, workers=2)
        rows = sorted([json.loads(line) for line in events.read_text().splitlines()], key=lambda r:r['time'])
        active, maximum = 0, 0
        for row in rows:
            active += 1 if row['event'] == 'start' else -1
            maximum = max(maximum, active)
        self.assertEqual(active, 0)
        self.assertEqual(maximum, 2)
        return code, json.loads((self.root / 'run-status.json').read_text()), rows

    def test_two_baselines_run_together_and_pending_methods_fill_slots(self):
        code, state, rows = self.run_scheduler()
        self.assertEqual(code, 0)
        self.assertEqual(state['status'], 'completed')
        self.assertEqual({r['name'] for r in rows}, {'a', 'b', 'c', 'd'})
        self.assertTrue(all(r['status'] == 'completed' for r in state['methods'].values()))

    def test_failed_method_finishes_other_active_method_without_starting_more(self):
        code, state, rows = self.run_scheduler(failure=True)
        self.assertEqual(code, 7)
        self.assertEqual(state['methods']['a']['status'], 'failed')
        self.assertEqual(state['methods']['b']['status'], 'completed')
        self.assertEqual({r['name'] for r in rows}, {'a', 'b'})
        self.assertEqual(state['methods']['c']['status'], 'not_started_after_failure')

    def test_skillopt_parallel_rollout_preserves_export_order(self):
        from scripts.alfworld.task_execution import skillopt_adapter
        with patch('method_input_adapters.skillopt.results.export_results',
                   side_effect=lambda sources, output, ids: (sources, ids)):
            cls = skillopt_adapter(10)
        adapter = cls.__new__(cls)
        adapter._frozen_manifest_path = None
        adapter.check_output = Mock()
        adapter.bridge = Mock()
        def run(entry, skill, output):
            time.sleep(0.01)
            return entry['id'] + '-result'
        adapter.bridge.run.side_effect = run
        entries = [{'id': str(i)} for i in range(25)]
        sources, ids = adapter.rollout(entries, 'same skill', self.root / 'rollout')
        self.assertEqual(ids, [str(i) for i in range(25)])
        self.assertEqual(sources, [str(i) + '-result' for i in range(25)])
        self.assertEqual(adapter.bridge.run.call_count, 25)


if __name__ == '__main__':
    unittest.main()
