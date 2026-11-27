"""Apply explicit experiment verifier budgets without editing dataset files."""
import functools
import math
import tomllib


def load_verifier_timeouts(path):
    with path.open('rb') as stream:
        data = tomllib.load(stream)
    if set(data) != {'tasks'} or not isinstance(data['tasks'], dict):
        raise ValueError('Verifier timeout config requires a tasks table')
    overrides = data['tasks']
    for name, seconds in overrides.items():
        if (not name or type(seconds) not in (int, float)
                or not math.isfinite(seconds) or seconds <= 0):
            raise ValueError('Verifier overrides require a task ID and positive finite seconds')
    return dict(overrides)


def install_verifier_timeouts(task_type, overrides):
    """Change only a selected Task's in-memory verifier timeout."""
    original = task_type.__init__
    if getattr(original, '_skilllearnbench_verifier_timeouts', None) is not None:
        if original._skilllearnbench_verifier_timeouts != overrides:
            raise ValueError('Conflicting verifier timeout overrides')
        return

    @functools.wraps(original)
    def initialize(self, *args, **kwargs):
        original(self, *args, **kwargs)
        if self.name not in overrides:
            return
        self.config = self.config.model_copy(deep=True)
        native = self.config.verifier.timeout_sec
        self.config.verifier.timeout_sec = overrides[self.name]
        self.skilllearnbench_verifier_budget = {
            'task': self.name, 'native_timeout_sec': native,
            'effective_timeout_sec': overrides[self.name],
            'reason': 'explicit_user_approved_experiment_override',
        }
    initialize._skilllearnbench_verifier_timeouts = dict(overrides)
    task_type.__init__ = initialize
