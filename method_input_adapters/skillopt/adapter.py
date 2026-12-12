"""Compatibility alias; new code imports method.skillopt.adapter."""

import sys
from method.skillopt import adapter as _implementation

sys.modules[__name__] = _implementation
