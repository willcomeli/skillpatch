"""Compatibility alias; new code imports method.skillopt.results."""

import sys
from method.skillopt import results as _implementation

sys.modules[__name__] = _implementation
