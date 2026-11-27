"""Resume the failed SkillPatch baseline with an audited script-only ID fix.

Keep the active experiment's frozen source files and plan unchanged. The supplied
methods snapshot must differ by exactly the two sidecar format fixes below.
"""
import argparse
from datetime import datetime, timezone
from pathlib import Path
import os
import sys
import time
import types

from scripts.alfworld import protocol
from scripts.alfworld.experiment import exclusive
from set_up.environment import load_environment, redact, secret_values

OLD="('merged-' + target_id) if proposal else patch.patch_id"
NEW="('merged-' + target_id.replace(':', '-')) if proposal else patch.patch_id"
OLD_VERSION="'version': sha(candidate / 'SKILL.md')"
NEW_VERSION="'version': 'sha256:' + sha(candidate / 'SKILL.md')"


def now():
    return datetime.now(timezone.utc).isoformat()


def load_fixed(path):
    original=(protocol.ROOT/'scripts/alfworld/methods.py').read_text(encoding='utf-8')
    fixed=Path(path).read_text(encoding='utf-8')
    if original.count(OLD)!=1 or original.count(OLD_VERSION)!=1 or fixed!=original.replace(OLD,NEW).replace(OLD_VERSION,NEW_VERSION):
        raise ValueError('Recovery snapshot must contain exactly the two sidecar format fixes')
    module=types.ModuleType('scripts.alfworld.recovered_methods')
    module.__package__='scripts.alfworld'
    module.__file__=str(Path(path).resolve())
    sys.modules[module.__name__]=module
    exec(compile(fixed,module.__file__,'exec'),module.__dict__)
    return module


def preflight(output,module,environment):
    """Validate actual saved patches through the unchanged executor, offline."""
    import shutil
    import tempfile
    from unittest.mock import patch
    from excutor.excutor_runners.patch_sidecars import write_sidecars,load_sidecars
    captured=[]
    with tempfile.TemporaryDirectory(prefix='skillpatch-id-check-') as tmp:
        candidate=Path(tmp)
        (candidate/'SKILL.md').write_text(module.initial_skill(output),encoding='utf-8')
        def validate(_folder,entries,**kwargs):
            result=write_sidecars(candidate,entries,**kwargs)
            captured.extend(load_sidecars(candidate)['entries'])
            return result
        forbidden=AssertionError('Recovery preflight must reuse saved method stages')
        with patch.object(module,'collect',return_value=protocol.read(output/'shared/train/summary.json')), \
             patch('method.skillpatch.patch_diagnosis.discovery.run_discovery',side_effect=forbidden), \
             patch('method.skillpatch.patch_generation.pipeline.run_stage2',side_effect=forbidden), \
             patch('method.skillpatch.patch_consolidation.pipeline.run_consolidation',side_effect=forbidden), \
             patch('excutor.excutor_runners.patch_sidecars.write_sidecars',side_effect=validate):
            module.skillpatch(output,environment)
    if not captured:
        raise ValueError('Expected saved patches from the failed SkillPatch run')
    return {'status':'passed','entry_ids':[row['entry_id'] for row in captured],
            'model_calls':0,'original_executor_validation':True}


def active_count(output):
    state=protocol.read(output/'run-status.json')
    rows=state['methods'].values()
    if any(row['status']=='pending' for row in rows):
        return None
    count=sum(row['status']=='running' for row in rows)
    path=output/'initial-skill-status.json'
    if path.exists() and protocol.read(path)['status']=='running':
        count+=1
    return count


def reuse_frozen_skill(output,module):
    """After packaging succeeds, keep the same pack when resuming test tasks."""
    receipt=output/'methods/skillpatch/recovery-frozen-skill.json'
    build=module.skillpatch
    def selected(folder,environment):
        if receipt.exists():
            saved=protocol.read(receipt)
            if any(protocol.sha(path)!=checksum for path,checksum in saved['files'].items()):
                raise ValueError('Frozen recovered Skill pack changed')
            from excutor.excutor_runners.patch_sidecars import load_sidecars
            load_sidecars(Path(saved['selected']['patch_dir']))
            return saved['selected']
        value=build(folder,environment)
        pack=Path(value['patch_dir'])
        files={str(path):protocol.sha(path) for path in pack.rglob('*') if path.is_file()}
        files[str(output/'methods/skillpatch/patches.json')]=protocol.sha(output/'methods/skillpatch/patches.json')
        protocol.save(receipt,{'selected':value,'files':files})
        return value
    module.skillpatch=selected


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan',type=Path,required=True)
    parser.add_argument('--fixed-methods',type=Path,required=True)
    parser.add_argument('--env-file',type=Path,required=True)
    parser.add_argument('--prepare-only',action='store_true')
    args=parser.parse_args(argv)
    output=args.plan.resolve(strict=True)
    environment=load_environment(args.env_file)
    state_path=output/'skillpatch-recovery-status.json'
    state=None
    try:
        with exclusive(output/'.skillpatch-recovery.lock'):
            plan=protocol.verify(output,environment)
            module=load_fixed(args.fixed_methods)
            binding={'source_plan_sha256':protocol.sha(output/'plan.json'),
                     'original_methods_sha256':protocol.sha(protocol.ROOT/'scripts/alfworld/methods.py'),
                     'fixed_methods_sha256':protocol.sha(args.fixed_methods),
                     'runner_sha256':protocol.sha(Path(__file__)),
                     'changes':[{'before':OLD,'after':NEW},{'before':OLD_VERSION,'after':NEW_VERSION}],
                     'initial_skill':plan['initial_skill'],
                     'counts':plan['counts'],'execution':module.execution_options(output)}
            binding_path=output/'methods/skillpatch/recovery-binding.json'
            if binding_path.exists() and protocol.read(binding_path)!=binding:
                raise ValueError('Recovery binding changed')
            protocol.save(binding_path,binding)
            state={'status':'preflight','pid':os.getpid(),'updated_at':now(),
                   'binding':str(binding_path),'output':str(output/'methods/skillpatch')}
            protocol.save(state_path,state)
            result_path=output/'methods/skillpatch/result.json'
            if result_path.exists() and protocol.read(result_path).get('status')=='completed':
                state.update(status='completed',finished_at=now())
                protocol.save(state_path,state)
                return 0
            preflight_path=output/'methods/skillpatch/recovery-preflight.json'
            if not preflight_path.exists():
                protocol.save(preflight_path,preflight(output,module,environment))
            print('Offline patch validation passed; saved stages reused; no model calls',flush=True)
            if args.prepare_only:
                state.update(status='prepared',updated_at=now())
                protocol.save(state_path,state)
                return 0
            state.update(status='waiting_for_slot',updated_at=now())
            protocol.save(state_path,state)
            limit=module.settings(output)['execution']['baseline_workers']
            while True:
                count=active_count(output)
                if count is not None and count<limit:
                    break
                time.sleep(5)
            protocol.verify(output,environment)
            if protocol.sha(args.fixed_methods)!=binding['fixed_methods_sha256']:
                raise ValueError('Fixed snapshot changed while waiting')
            state.update(status='running',started_at=now())
            protocol.save(state_path,state)
            print('SkillPatch recovery started; reusing saved diagnosis/generation/consolidation',flush=True)
            with exclusive(output/'.skillpatch.lock'):
                reuse_frozen_skill(output,module)
                result=module.run('skillpatch',output,environment)
                protocol.save(result_path,result)
            state.update(status='completed',finished_at=now(),count=result['count'],
                         successes=result['successes'],success_rate=result['success_rate'])
            protocol.save(state_path,state)
            from scripts.initial_skill_baseline import comparison
            comparison(output,plan)
            print('SkillPatch recovery completed',flush=True)
            return 0
    except BaseException as error:
        if state is not None:
            state.update(status='interrupted' if isinstance(error,KeyboardInterrupt) else 'failed',
                         error=redact(str(error),secret_values(environment)),finished_at=now())
            protocol.save(state_path,state)
        print(redact(str(error),secret_values(environment)),file=sys.stderr,flush=True)
        return 130 if isinstance(error,KeyboardInterrupt) else 2


if __name__=='__main__':
    raise SystemExit(main())
