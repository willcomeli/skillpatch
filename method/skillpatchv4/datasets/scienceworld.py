"""Use the production ScienceWorld action prompt and parser for a synthetic prefix."""
from excutor.scienceworld_runners.agent import ScienceWorldActionAgent


def probe(client, data, rendered_skill, config):
    options = config.runner_options
    limit = int(options.get('action_history_length', 8))
    history = [dict(s.model_dump(), step=i) for i, s in enumerate(data.history)]
    history = history[-limit:] if limit else []
    context = {'observation': data.observation, 'task_family': data.task_family,
               'max_steps': int(options.get('max_steps', 100)), 'current_score': None}
    return ScienceWorldActionAgent(client).act(data.task, context,
        retrieved_memory_text=rendered_skill, recent_history=history, step_id=len(data.history))
