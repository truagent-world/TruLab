"""Compatibility import for maslab.platform.runtime.secrets."""
import sys

from maslab.platform.runtime import secrets as _implementation

sys.modules[__name__] = _implementation
