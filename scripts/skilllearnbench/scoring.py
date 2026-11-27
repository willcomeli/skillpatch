"""Experiment-level acceptance of official scores, preserving raw run statuses."""
import math
import re

from excutor.executor_adapter.storage import jsonable


def usable_scored_execution(result):
    """A native agent deadline is a task outcome if its verifier scored normally.

    Transport/API failures and verifier failures remain unusable. A timeout may
    interrupt a pending action; that does not discard the recorded trajectory or
    the official score. No archive status or error is rewritten.
    """
    raw = jsonable(result)
    execution = raw.get('execution') or {}
    feedback = raw.get('feedback') or {}
    if raw.get('status') not in {'completed', 'timeout'} or execution.get('status') not in {'completed', 'timeout'}:
        return False
    score = feedback.get('metrics', {}).get('reward')
    if (feedback.get('status') != 'scored' or feedback.get('issues')
            or type(score) not in (int, float) or not math.isfinite(score) or not 0 <= score <= 1):
        return False
    summary = execution.get('summary') or {}
    if any(summary.get(key) for key in ('verifier_error', 'export_error', 'idle_timeout_info',
                                        'transport_error_info', 'verifier_timeout_info',
                                        'api_error_info', 'suspected_api_error_info')):
        return False
    errors = [*raw.get('errors', []), *execution.get('errors', [])]
    timed_out = raw['status'] == 'timeout' or execution['status'] == 'timeout'
    if not timed_out:
        return not errors and not summary.get('error')
    info = summary.get('agent_timeout_info') or {}
    budget = info.get('timeout_sec')
    if (info.get('reason') != 'wall_clock_timeout' or type(budget) not in (int, float)
            or not math.isfinite(budget) or budget <= 0):
        return False
    def deadline_message(message):
        return bool(re.fullmatch(r'Agent prompt exceeded wall-clock budget [0-9.]+s', message or ''))
    if summary.get('error') and not deadline_message(summary['error']):
        return False
    return all(error.get('category') == 'agent' and (
        (error.get('code') == 'timeout' and deadline_message(error.get('message')))
        or error.get('code') == 'agent_timeout_info') for error in errors)
