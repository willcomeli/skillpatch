"""Compatibility alias; new code imports method.trace2skill.results."""

import sys
from method.trace2skill import results as _implementation

sys.modules[__name__] = _implementation
