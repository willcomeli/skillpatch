"""Compatibility alias; new code imports method.trace2skill.pipeline."""

import sys
from method.trace2skill import pipeline as _implementation

sys.modules[__name__] = _implementation
