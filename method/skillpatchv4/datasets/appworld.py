"""Produce one native Python action; never execute synthetic case code."""
from excutor.appworld_runners.agent import AppWorldActionAgent


def probe(client, data, rendered_skill, config):
    options = config.runner_options
    limit = int(options.get('action_history_length', 8))
    history = [dict(s.model_dump(), step=i) for i, s in enumerate(data.history)]
    # The production Agent reads tool outputs from history, not observation.
    if not history:
        raise ValueError('An AppWorld probe needs an explicit interaction/output prefix')
    last_output = history[-1]['next_observation']
    history = history[-limit:] if limit else []
    # AppWorld's Agent reads tool history, not the optional proposer observation
    # summary. Use that history as the sole current-output source, preserving bytes.
    context = {'observation': last_output, 'task_family': data.task_family,
               'supervisor': data.supervisor, 'datetime': data.datetime,
               'app_descriptions': list(data.app_descriptions),
               'max_steps': int(options.get('max_steps', 100))}
    return AppWorldActionAgent(client).act(data.task, context,
        retrieved_memory_text=rendered_skill, recent_history=history, step_id=len(data.history))
