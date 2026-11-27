"""Parallelize environment tasks without changing method learning steps."""
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context

from .parallel import ordered_map
from .runtime import ExperimentBridge


def _bridge_task(arguments):
    environment, entry, skill_content, output, options = arguments
    return ExperimentBridge(environment).run(entry, skill_content, output, **options)


class TaskProcessBridge(ExperimentBridge):
    """Each environment runs in its own process; model-learning code stays serial."""
    def __init__(self, environment, workers):
        super().__init__(environment)
        self.pool = ProcessPoolExecutor(max_workers=workers, mp_context=get_context('spawn'))

    def run(self, entry, skill_content, output, **options):
        return self.pool.submit(_bridge_task,
            (self.environment, entry, skill_content, output, options)).result()

    def close(self):
        self.pool.shutdown(wait=True)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def skillopt_adapter(workers):
    from method_input_adapters.skillopt.adapter import SharedExecutionAdapter
    from method_input_adapters.skillopt.results import export_results

    class TaskParallelAdapter(SharedExecutionAdapter):
        def rollout(self, env_manager, skill_content, out_dir, **kwargs):
            if self._frozen_manifest_path is not None:
                return super().rollout(env_manager, skill_content, out_dir, **kwargs)
            output = Path(out_dir)
            if output.exists():
                raise ValueError('Rollout output already exists; candidate runs must be fresh')
            self.check_output(output)
            entries = list(env_manager)
            def task(entry):
                return self.bridge.run(entry, skill_content,
                    output.with_name(output.name + '-executions') / entry['id'])
            sources = ordered_map(task, entries, workers)
            return export_results(sources, output, ids=[entry['id'] for entry in entries])

    return TaskParallelAdapter
