"""BenchFlow CLI with explicit OpenHands execution-role gateway settings.

BenchFlow intentionally discards inherited endpoint overrides for registered
providers. Bridge the execution role at its resolver boundary, without putting
credentials into generated job configuration or changing the bundled source.
"""

import os
import sys
from collections.abc import Mapping
from pathlib import Path


def execution_overrides(agent, model, agent_env, environment: Mapping[str, str]):
    explicit = dict(agent_env or {})
    if agent == "openhands" and model and model.startswith("openai/"):
        for target, role in (
            ("BENCHFLOW_PROVIDER_BASE_URL", "EXECUTION_BASE_URL"),
            ("BENCHFLOW_PROVIDER_API_KEY", "EXECUTION_API_KEY"),
        ):
            if environment.get(role):
                explicit.setdefault(target, environment[role])
    return explicit


def main():
    # Direct file execution otherwise imports sibling benchflow.py instead of
    # the installed benchflow package.
    script_dir = Path(__file__).resolve().parent
    sys.path[:] = [str(script_dir.parents[1]),
                   *(entry for entry in sys.path if Path(entry or ".").resolve() != script_dir)]
    from benchflow.agents import env
    from benchflow import rollout_planes
    from benchflow.cli.main import app

    original = env.resolve_agent_env

    def resolve(agent, model, agent_env):
        return original(agent, model, execution_overrides(agent, model, agent_env, os.environ))

    env.resolve_agent_env = resolve
    rollout_planes.resolve_agent_env = resolve
    return app()


if __name__ == "__main__":
    main()
