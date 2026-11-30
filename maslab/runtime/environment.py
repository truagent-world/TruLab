"""Compatibility import for maslab.platform.runtime.environment."""
import sys

from maslab.platform.runtime import environment as _implementation

sys.modules[__name__] = _implementation
