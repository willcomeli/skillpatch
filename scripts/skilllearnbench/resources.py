"""Explicit host CPU adaptation for SkillLearnBench Docker runs only."""
from functools import wraps
from inspect import signature
import json
from pathlib import Path


def install_docker_cpu_cap(docker,limit):
    """Cap oversized requests without changing task files or memory budgets."""
    if type(limit) is not int or limit<1:
        raise ValueError('SkillLearnBench CPU cap must be a positive integer')
    original=docker.DockerSandbox.__init__
    parameters=signature(original)

    @wraps(original)
    def initialize(self,*args,**kwargs):
        bound=parameters.bind(self,*args,**kwargs)
        config=bound.arguments['task_env_config']
        requested=config.cpus
        effective=min(requested,limit)
        if effective!=requested:
            config=config.model_copy(deep=True)
            config.cpus=effective
            bound.arguments['task_env_config']=config
        original(*bound.args,**bound.kwargs)
        paths=bound.arguments.get('rollout_paths')
        if paths is not None:
            path=Path(paths.agent_dir).parent/'cpu-adaptation.json'
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_text(json.dumps({'requested_cpus':requested,'effective_cpus':effective,
                'host_cpu_cap':limit,'memory_mb':config.memory_mb,
                'policy':'user-approved host CPU adaptation; task files and other resources unchanged'},indent=2)+'\n')
    docker.DockerSandbox.__init__=initialize
