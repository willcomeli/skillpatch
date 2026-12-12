"""Compatibility alias; new code imports method.trace2skill.upstream."""

import sys
from method.trace2skill import upstream as _implementation

sys.modules[__name__] = _implementation
