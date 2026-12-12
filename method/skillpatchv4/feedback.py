"""Bind training verifier descriptions to their actual execution archive."""
from pathlib import Path
import hashlib
import re

from .schemas import FeedbackCheck, TraceFeedback


def file_digest(path):
    return 'sha256:' + hashlib.sha256(Path(path).read_bytes()).hexdigest()


def trace_feedback(raw, path, split):
    # This function is also used by test evaluation. Never load test reports.
    if split != 'train':
        return TraceFeedback()
    summary = raw.get('evaluation_summary') or {}
    if raw.get('dataset') != 'appworld':
        return TraceFeedback()
    if not isinstance(summary, dict) or any(type(v) is not int or v < 0 for v in summary.values()):
        raise ValueError('Invalid official feedback summary')
    checks = raw.get('train_evaluation_feedback')
    source, kind = Path(path).resolve(), 'native_training_checks'
    if checks is None:
        task = raw['task_id']
        if not re.fullmatch(r'[A-Za-z0-9_-]+', task):
            raise ValueError('Invalid task identity for feedback import')
        execution = source.parent.parent
        reports = list((execution / 'appworld_runtime/experiments/outputs').glob(
            f'*/tasks/{task}/evaluation/report.md'))
        if len(reports) > 1:
            raise ValueError('Ambiguous training report: multiple executions for this task')
        if reports:
            from excutor.appworld_runners.feedback import check_record
            source = reports[0].resolve(strict=True)
            if not source.is_relative_to(execution.resolve()):
                raise ValueError('Training report outside its execution archive')
            text = source.read_text()
            matches = re.findall(
                r'>> (Passed|Failed) Requirement\s*\n(.*?)(?=\n>> |\n```|\n─{3,}|\Z)',
                text, flags=re.S)
            checks = [check_record(description, status == 'Passed') for status, description in matches]
            kind = 'archived_training_report'
    parsed = tuple(sorted((FeedbackCheck.model_validate(c) for c in checks or []), key=lambda c: c.check_id))
    if parsed:
        counts = {'num_tests': len(parsed), 'passed_tests': sum(c.passed for c in parsed),
                  'failed_tests': sum(not c.passed for c in parsed)}
        if any(summary.get(k) != v for k, v in counts.items()):
            raise ValueError('Training report disagrees with the archived official score')
        if raw['success'] != (counts['failed_tests'] == 0):
            raise ValueError('Training report disagrees with official success')
    elif checks is not None and kind == 'archived_training_report':
        raise ValueError('Training report could not be parsed; refusing invented feedback')
    return TraceFeedback(availability='checks' if parsed else 'summary_only', summary=summary,
        checks=parsed, source_path=str(source), source_sha256=file_digest(source),
        source_kind=kind if parsed else 'native_summary')
