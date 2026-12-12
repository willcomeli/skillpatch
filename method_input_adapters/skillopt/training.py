"""Compatibility alias; new code imports method.skillopt.pipeline."""

import sys
from method.skillopt import pipeline as _implementation

sys.modules[__name__] = _implementation
