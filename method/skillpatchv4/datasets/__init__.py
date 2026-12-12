"""Dataset-specific pure Agent input adapters. Importing them starts no environment."""
from importlib import import_module


def adapter(benchmark):
    if benchmark not in {'scienceworld', 'appworld'}:
        raise ValueError('Unsupported v4 dataset')
    return import_module('.' + benchmark, __name__)
