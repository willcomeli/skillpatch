"""Only oversized Docker CPU requests change; original task configs stay intact."""
import copy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from scripts.skilllearnbench.resources import install_docker_cpu_cap


class Config(SimpleNamespace):
    def model_copy(self,deep=False):
        return copy.deepcopy(self) if deep else copy.copy(self)


class ResourceTests(unittest.TestCase):
    def test_one_two_four_and_eight_cpu_tasks_preserve_other_resources(self):
        class Sandbox:
            def __init__(self,environment_dir,environment_name,session_id,rollout_paths,task_env_config,**kwargs):
                self.config=task_env_config
        docker=SimpleNamespace(DockerSandbox=Sandbox)
        install_docker_cpu_cap(docker,2)
        with tempfile.TemporaryDirectory() as tmp:
            for requested in [1,2,4,8]:
                config=Config(cpus=requested,memory_mb=24576,storage_mb=20480,env={'fixture':'same'})
                folder=Path(tmp)/str(requested)
                instance=Sandbox(Path(tmp),'fixture','fixture',SimpleNamespace(agent_dir=folder/'agent'),config)
                self.assertEqual(instance.config.cpus,min(requested,2))
                self.assertEqual(config.cpus,requested)
                self.assertEqual(instance.config.memory_mb,24576)
                self.assertEqual(instance.config.storage_mb,20480)
                self.assertEqual(instance.config.env,config.env)
                receipt=json.loads((folder/'cpu-adaptation.json').read_text())
                self.assertEqual(receipt['effective_cpus'],min(requested,2))
                self.assertEqual(receipt['requested_cpus'],requested)

    def test_invalid_cpu_cap_is_rejected(self):
        for value in [0,-1,True,'2']:
            with self.assertRaises(ValueError):
                install_docker_cpu_cap(SimpleNamespace(),value)


if __name__=='__main__':
    unittest.main()
