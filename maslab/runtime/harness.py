"""Compatibility import for maslab.platform.runtime.harness."""
import sys

from maslab.platform.runtime import harness as _implementation

sys.modules[__name__] = _implementation
