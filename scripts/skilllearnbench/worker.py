"""One baseline worker, detached from the SSH client through the tmux scheduler."""
import argparse
from pathlib import Path

from set_up.environment import load_environment
from .experiment import TRAINING_METHODS, read, run, verify_inputs


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan',type=Path,required=True)
    parser.add_argument('--method',required=True)
    parser.add_argument('--env-file',type=Path,required=True)
    parser.add_argument('--resume',action='store_true')
    args=parser.parse_args(argv)
    plan=read(args.plan)
    if args.method not in plan['methods']:
        raise ValueError('Method is absent from the frozen scheduler plan')
    # Live safety latch: an existing collector may still be running older code.
    # No model or method code is entered while the reference barrier is held.
    import time
    from excutor.executor_adapter.storage import write_json
    while True:
        records=read(args.plan.parent/'shared/references.json') if (args.plan.parent/'shared/references.json').exists() else {}
        required=set(plan['splits']['train'])
        valid={key for key,value in records.items() if value.get('status')=='completed'}
        needs_gate=any(method in TRAINING_METHODS for method in plan['methods'])
        held=(args.plan.parent/'optimization.hold.json').exists()
        if not held and (not needs_gate or required<=valid):
            break
        gate=args.plan.parent/'gates'/(args.method+'.json')
        gate.parent.mkdir(parents=True,exist_ok=True)
        write_json(gate,{'status':'waiting_references','required':len(required),'valid':len(required&valid),'optimization_started':False,'manual_hold':held})
        print(f'Reference barrier: {len(required&valid)}/{len(required)} valid; optimization held',flush=True)
        time.sleep(5)
    from .parallel import require_complete_references
    if needs_gate:
        require_complete_references(plan,records)
    verify_inputs(plan)
    shared=read(args.plan.parent/'shared'/'references.json') if args.method in TRAINING_METHODS else None
    state=run({**plan,'methods':[args.method]},args.plan.parent/'methods'/args.method,
              load_environment(args.env_file),resume=args.resume,shared_baselines=shared,
              test_gate=args.plan.parent/'testing.hold.json')
    return 0 if state['status']=='completed' else 2


if __name__=='__main__':
    raise SystemExit(main())
