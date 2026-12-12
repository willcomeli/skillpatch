"""Immutable workflow records and resumable method attempts."""

from excutor.executor_adapter.storage import write_json
from method_input_adapters.archive import read_json


def freeze(path, value):
    """Write once, or verify that an existing record is unchanged."""
    if path.exists():
        if read_json(path) != value:
            raise ValueError(f"Frozen method input changed: {path}")
    else:
        write_json(path, value)


def next_attempt(folder, completed_statuses, *, latest_only=False):
    attempts = sorted(folder.glob("attempt-*"))
    for attempt in reversed(attempts[-1:] if latest_only else attempts):
        path = attempt / "result.json"
        if path.is_file():
            state = read_json(path)
            if state["status"] in completed_statuses:
                return attempt, state
    number = int(attempts[-1].name.split("-")[-1]) + 1 if attempts else 1
    return folder / f"attempt-{number:04d}", None

