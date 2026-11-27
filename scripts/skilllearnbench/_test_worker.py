"""Synthetic scheduler probe used only by offline engineering tests."""
from pathlib import Path
import json
def offline_handler(job,environment):
    """Synthetic process-isolation probe, never a benchmark result."""
    import os
    if job['phase'] not in {'baseline','test'} and job['baseline']['status']!='completed':
        raise ValueError('Missing collection barrier')
    folder=Path(job['output'])/'synthetic-execution';folder.mkdir()
    (folder/'fixture.json').write_text(json.dumps({'synthetic':True,'pid':os.getpid()}))
    result={'status':'completed','score':0.5,'archive':str(folder),'worker_pid':os.getpid()}
    if job['phase'] not in {'baseline','test'}:
        import shutil
        pack=folder/'final-pack'
        shutil.copytree(job['skills_dir'],pack)
        result['skill_pack']=str(pack)
    return result
