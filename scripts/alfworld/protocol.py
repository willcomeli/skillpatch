"""Freeze official game splits and the shared EviSkill initialization."""
from collections import Counter
from pathlib import Path
import importlib.util
import hashlib
import json
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[2]
METHODS = ('evoskill', 'trace2skill', 'skillopt', 'no-skill', 'skillaligner', 'skillpatch')
SPLITS = {'train': 'train', 'val': 'valid_seen', 'test': 'valid_unseen'}
INITIAL = ROOT / 'method/eviskill/skills/alfworld_initial.md'
SPECIFICATION = '''ALFWorld TextWorld household environment, text-only, one agent.
The current observation and admissible action list are provided at every step.
Select exactly one action from that current list, preserving its exact object IDs.
Return <think>...</think> followed by <action>one admissible action</action>.
Navigation, opening/closing, taking/putting, cleaning, heating, cooling and lamp use
are available only when listed as admissible.
No Python, shell, browser, filesystem tools, oracle plan, walkthrough or verifier are
available to the action agent. The episode ends on the environment's terminal signal.
The same fixed guide is supplied throughout this episode. Task/goal text is public
input; do not invent object locations or assume a previous task's environment state.
'''


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def save(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temporary.replace(path)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def implementation_hashes():
    roots = ['method/eviskill/scripts', 'scripts/alfworld', 'method_input_adapters', 'method/skillaligner',
             'method/skillpatch', 'excutor/alfworld_runners', 'excutor/runner_common',
             'excutor/patch_delivery']
    return {p.relative_to(ROOT).as_posix(): sha(p) for base in roots
            for p in sorted((ROOT / base).rglob('*.py')) if p.is_file()}


def discover_full(data_root, limits=None):
    """Use actual runnable games, never count ALFRED trajectories as games."""
    result, identities = {}, set()
    for split, official in SPLITS.items():
        base = Path(data_root) / 'json_2.1.1' / official
        if not base.is_dir():
            raise ValueError(f'Missing ALFWorld split: {base}')
        rows = []
        for game in sorted(base.rglob('game.tw-pddl')):
            relative = game.relative_to(Path(data_root)).as_posix()
            if any('movable' in part or 'Sliced' in part for part in game.parts):
                continue
            # Inspect only solvability here. Never export walkthroughs or plans.
            if json.loads(game.read_text(encoding='utf-8')).get('solvable') is not True:
                continue
            trajectory = game.with_name('traj_data.json')
            metadata = json.loads(trajectory.read_text(encoding='utf-8'))
            family = metadata['task_type']
            if family not in {'pick_and_place_simple', 'look_at_obj_in_light',
                              'pick_clean_then_place_in_recep', 'pick_heat_then_place_in_recep',
                              'pick_cool_then_place_in_recep', 'pick_two_obj_and_place'}:
                continue
            identity = str(game.resolve())
            if identity in identities:
                raise ValueError('A game appears more than once across splits')
            identities.add(identity)
            task_id = f'alfworld-{split}-{hashlib.sha256(relative.encode()).hexdigest()[:16]}'
            rows.append({'id': task_id, 'split': split, 'task_type': family,
                         'task_ref': {'task_id': task_id, 'task_family': family,
                                      'gamefile': identity},
                         'game_sha256': sha(game)})
        limit = (limits or {}).get(split, 0)
        if limit:
            rows = rows[:limit]
        if not rows:
            raise ValueError(f'No runnable games in {split}')
        result[split] = rows
    return result


def eviskill_builder():
    source = ROOT / 'method/eviskill/scripts/build_alfworld_split.py'
    spec = importlib.util.spec_from_file_location('eviskill_alfworld_split', source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def discover(data_root, limits=None):
    """Use EviSkill's exact seed-42 scenario-stratified 96/48/full split."""
    builder = eviskill_builder()
    data_root = Path(data_root).resolve()
    full = discover_full(data_root)
    selected = {
        'train': builder.sample(builder.collect(data_root, 'train'), 16, 42, 'train'),
        'val': builder.sample(builder.collect(data_root, 'valid_seen'), 8, 42, 'val'),
        'test': builder.canonical_test(builder.collect(data_root, 'valid_unseen')),
    }
    # Validate selected games, never silently replace a reference task.
    available = {split: {Path(row['task_ref']['gamefile']).relative_to(data_root).as_posix(): row
                         for row in rows}
                 for split, rows in full.items()}
    result = {}
    for split, rows in selected.items():
        missing = [row['gamefile'] for row in rows if row['gamefile'] not in available[split]]
        if missing:
            raise ValueError(f'EviSkill selected non-runnable games in {split}: {missing[:3]}')
        result[split] = [available[split][row['gamefile']] for row in rows]
        limit = (limits or {}).get(split, 0)
        if limit:
            result[split] = result[split][:limit]
    return result


def write_execution(path, tasks, skill, environment, alfworld, alfworld_config, *, no_skill=False):
    def quote(value):
        return json.dumps(str(value))
    text = ('[task]\nbenchmark = "alfworld"\npath = ' + quote(tasks) + '\n')
    text += 'skill_mode = "no-skill"\n' if no_skill else 'skill_path = ' + quote(skill) + '\n'
    text += ('\n[agent]\nname = "native"\nmodel = ' + quote(environment.get('EXECUTION_MODEL', 'deepseek-flash')) +
             '\napi_key_env = "EXECUTION_API_KEY"\nbase_url_env = "EXECUTION_BASE_URL"\n')
    if environment.get('EXECUTION_BASE_URL'):
        text += 'base_url = ' + quote(environment['EXECUTION_BASE_URL']) + '\n'
    text += ('temperature = 0.0\nmax_tokens = false\nmax_retries = 3\n'
             '\n[runtime]\nbackend = "eviskill"\n'
             '\n[runtime.runner_options]\ninitialize_full_env = false\nmax_steps = 2147483647\n'
             'alfworld_split = "eval_out_of_distribution"\nalfworld_path = ' + quote(alfworld) +
             '\nalfworld_config = ' + quote(alfworld_config) +
             '\n\n[output]\nroot = ' + quote(path.parent / 'executions') + '\n')
    path.write_text(text, encoding='utf-8')


def prepare(output, environment, *, methods=METHODS, limits=None, workers=None,
            skillpatch_induction='standard'):
    if workers is not None and (type(workers) is not int or workers < 1):
        raise ValueError('workers must be positive')
    if skillpatch_induction not in {'standard', 'boundary-aware'}:
        raise ValueError('Unknown SkillPatch induction')
    output = Path(output).expanduser().resolve()
    if output.exists():
        raise ValueError('Prepare output must be new; use run --plan for an existing plan')
    for method in methods:
        if method not in METHODS:
            raise ValueError('Unknown baseline: ' + method)
    if not methods or len(set(methods)) != len(methods):
        raise ValueError('Select distinct baselines')
    data = Path(environment.get('ALFWORLD_DATA', str(ROOT.parent / 'datasets/alfworld-data'))).resolve()
    alfworld = Path(environment.get('ALFWORLD_PATH', str(ROOT.parent / 'datasets/alfworld'))).resolve()
    config = Path(environment.get('ALFWORLD_CONFIG', str(alfworld / 'configs/base_config.yaml'))).resolve()
    config.resolve(strict=True)
    cohorts = discover(data, limits)
    output.mkdir(parents=True)
    inputs = output / 'inputs'
    (inputs / 'initial_skill').mkdir(parents=True)
    initial = inputs / 'initial_skill/SKILL.md'
    shutil.copyfile(INITIAL, initial)
    shutil.copyfile(config, inputs / 'environment.yaml')
    refs = [row['task_ref'] for rows in cohorts.values() for row in rows]
    save(inputs / 'tasks.json', refs)
    write_execution(inputs / 'execution.toml', inputs / 'tasks.json', initial,
                    environment, alfworld, inputs / 'environment.yaml')
    write_execution(inputs / 'no-skill.toml', inputs / 'tasks.json', initial,
                    environment, alfworld, inputs / 'environment.yaml', no_skill=True)
    entries = [{**row, 'config': str(inputs / 'execution.toml')}
               for rows in cohorts.values() for row in rows]
    save(inputs / 'manifest.json', entries)
    for split in SPLITS:
        save(inputs / f'{split}.json', [row for row in entries if row['split'] == split])
    for name in ('skillopt.yaml', 'experiment.toml'):
        shutil.copyfile(ROOT / 'configs/alfworld' / name, inputs / name)
    experiment = inputs / 'experiment.toml'
    text = experiment.read_text(encoding='utf-8')
    if workers is not None:
        import re
        text, count = re.subn(r'(?m)^workers = \d+$', f'workers = {workers}', text)
        if count != 1:
            raise ValueError('Expected one environment workers setting')
    text = text.replace('[skillpatch]\n', f'[skillpatch]\ninduction = "{skillpatch_induction}"\n')
    experiment.write_text(text, encoding='utf-8')
    if skillpatch_induction == 'boundary-aware':
        target = inputs / 'boundary_aware'
        target.mkdir()
        for name in ('patch_inductor.md', 'boundary_test_proposer.md', 'patch_consolidation.md'):
            shutil.copyfile(ROOT / 'prompts/skillpatch/boundary_aware_patch_induction' / name,
                            target / name)
    for stage, prompt in {'diagnosis': 'discovery.md', 'generation': 'patch_generation.md',
                          'consolidation': 'patch_consolidation.md'}.items():
        prompt_path = inputs / f'{stage}.prompt.md'
        shutil.copyfile(ROOT / 'prompts/skillpatch' / prompt, prompt_path)
        model = environment.get('METHOD_MODEL', 'gpt-6.1-sol')
        harness = environment.get('SKILLPATCH_HARNESS', 'codex')
        if harness == 'openhands' and not model.startswith('openai/'):
            model = 'openai/' + model
        settings = {'harness': harness, 'model': model,
                    'base_url': environment.get('METHOD_BASE_URL') or 'https://method-not-configured.invalid/v1',
                    'api_key_env': 'METHOD_API_KEY', 'session_timeout_sec': 1800,
                    'prompt_path': str(prompt_path)}
        if environment.get('SKILLPATCH_AGENT_COMMAND'):
            import shlex
            settings['command'] = shlex.split(environment['SKILLPATCH_AGENT_COMMAND'])
        (inputs / f'{stage}.toml').write_text('[diagnosis]\n' + ''.join(
            f'{key} = {json.dumps(value)}\n' for key, value in settings.items()), encoding='utf-8')
    (inputs / 'execution-specification.txt').write_text(SPECIFICATION + '\n', encoding='utf-8')
    plan = {'schema_version': 1, 'status': 'prepared', 'methods': list(methods),
            'profile': 'subset' if any((limits or {}).values()) else 'full',
            'counts': {key: len(rows) for key, rows in cohorts.items()},
            'families': {key: dict(Counter(row['task_type'] for row in rows)) for key, rows in cohorts.items()},
            'split_policy': SPLITS,
            'sampling_policy': {'reference': 'method/eviskill/scripts/build_alfworld_split.py',
                                'sha256': sha(ROOT / 'method/eviskill/scripts/build_alfworld_split.py'),
                                'seed': 42, 'train_per_task_type': 16, 'val_per_task_type': 8,
                                'scenario_unique_per_type': True, 'test': 'full valid_unseen'}, 'data_root': str(data), 'alfworld_path': str(alfworld),
            'initial_skill': {'source': str(INITIAL), 'sha256': sha(initial)},
            'models': {key: environment.get(key, default) for key, default in
                       [('EXECUTION_MODEL', 'deepseek-flash'), ('METHOD_MODEL', 'gpt-6.1-sol')]},
            'endpoints': {key: environment.get(key, '') for key in ('EXECUTION_BASE_URL', 'METHOD_BASE_URL')},
            'skillaligner': 'independent paper reimplementation; adaptation uses execution backbone; no training',
            'evoskill': 'upstream loop and sampling over the shared EviSkill train96 pool; not a full-epoch coverage claim',
            'no_skill': 'evaluation only; no initial Skill is delivered',
            'test_policy': 'held out until a method has frozen its final skill; never used for selection',
            'implementation_hashes': implementation_hashes(),
            'submodule_commits': {name: subprocess.check_output(
                ['git', '-C', str(ROOT / 'method' / name), 'rev-parse', 'HEAD'], text=True).strip()
                for name in ('evoskill', 'skillopt')},
            'input_hashes': {p.relative_to(inputs).as_posix(): sha(p) for p in sorted(inputs.rglob('*')) if p.is_file()}}
    save(output / 'plan.json', plan)
    return plan


def verify(output, environment):
    output = Path(output).resolve()
    plan = read(output / 'plan.json')
    for name, checksum in plan['input_hashes'].items():
        if sha(output / 'inputs' / name) != checksum:
            raise ValueError('Frozen input changed: ' + name)
    if implementation_hashes() != plan['implementation_hashes']:
        raise ValueError('Baseline implementation changed; prepare a new plan')
    for name, expected in plan['submodule_commits'].items():
        actual = subprocess.check_output(['git', '-C', str(ROOT / 'method' / name),
                                          'rev-parse', 'HEAD'], text=True).strip()
        if actual != expected:
            raise ValueError('Baseline source revision changed: ' + name)
    for key, value in plan['models'].items():
        if environment.get(key, value) != value:
            raise ValueError('Model changed since preparation: ' + key)
    for key, value in plan['endpoints'].items():
        if environment.get(key, '') != value:
            raise ValueError('Model endpoint changed since preparation: ' + key)
    return plan
