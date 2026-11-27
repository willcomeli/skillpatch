import unittest
from scripts.skilllearnbench_skillopt_last import next_method


class QueueTests(unittest.TestCase):
    def state(self):
        return {name: {'status': status} for name, status in [
            ('skillpatch', 'running'), ('skillopt', 'deferred'),
            ('trace2skill', 'pending'), ('evoskill', 'pending'),
            ('no-skill', 'pending'), ('skillaligner', 'pending')]}

    def test_fill_free_slot_with_other_method(self):
        self.assertEqual(next_method(self.state(), {'status': 'waiting_for_slot'}), 'trace2skill')

    def test_two_baseline_limit(self):
        state = self.state()
        state['trace2skill']['status'] = 'running'
        self.assertIsNone(next_method(state, {'status': 'waiting_for_slot'}))

    def test_skillopt_waits_for_all_other_methods(self):
        state = {name: {'status': 'completed'} for name in self.state()}
        state['skillopt']['status'] = 'deferred'
        for status in ['waiting_for_slot', 'running', 'prepared']:
            self.assertIsNone(next_method(state, {'status': status}))
        self.assertEqual(next_method(state, {'status': 'completed'}), 'skillopt')

    def test_finished_errors_do_not_skip_skillopt(self):
        state = {name: {'status': 'failed'} for name in self.state()}
        state['skillopt']['status'] = 'deferred'
        self.assertEqual(next_method(state, {'status': 'completed_with_errors'}), 'skillopt')

    def test_running_skillopt_is_never_started_twice(self):
        state = {name: {'status': 'completed'} for name in self.state()}
        state['skillopt']['status'] = 'running'
        self.assertIsNone(next_method(state, {'status': 'completed'}))


if __name__ == '__main__':
    unittest.main()
