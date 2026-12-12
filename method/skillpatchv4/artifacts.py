"""Immutable artifacts and atomic, serial publication of accepted patch versions."""
from pathlib import Path
import json
import os
import tempfile


def encode(value):
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")


def atomic_write(path, content):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".write-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def write_once(path, value):
    content = encode(value)
    path = Path(path)
    if path.exists():
        if path.read_bytes() != content:
            raise ValueError("Immutable artifact changed: " + str(path))
    else:
        atomic_write(path, content)


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def checkpoint(path, model, compute):
    """Resume a completed semantic step; never run it twice to select a better answer."""
    path = Path(path)
    if path.exists():
        return model.model_validate(read_json(path))
    value = compute()
    write_once(path, value)
    return value

