"""SkillLearnBench CLI with native budgets and explicit experiment overrides."""
import os
from pathlib import Path
import sys


def main():
    # Support the shared executor's direct-file command without changing it.
    sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
    import benchflow.acp.runtime as runtime
    from scripts.skilllearnbench.budgets import install_native_task_budgets
    install_native_task_budgets(runtime)
    from benchflow.task import Task
    from scripts.skilllearnbench.verifier_limits import install_verifier_timeouts, load_verifier_timeouts
    limits = Path(__file__).resolve().parents[2]/'configs/skilllearnbench/verifier-timeouts.toml'
    install_verifier_timeouts(Task, load_verifier_timeouts(limits))
    if value:=os.environ.get('SKILLLEARNBENCH_CPU_CAP'):
        from benchflow.sandbox import docker
        from scripts.skilllearnbench.resources import install_docker_cpu_cap
        install_docker_cpu_cap(docker,int(value))
    # This host deadline is not in task.toml. Native agent/build/verifier
    # deadlines remain enforced by the backend, with the explicit verifier
    # exceptions above; agent and build budgets remain unchanged.
    os.environ['BENCHFLOW_ROLLOUT_HARD_DEADLINE']='off'
    from excutor.excutor_runners.benchflow_cli import main as original
    return original()


if __name__=='__main__':
    main()
