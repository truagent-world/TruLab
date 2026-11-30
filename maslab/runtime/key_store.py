"""Compatibility import for maslab.platform.runtime.key_store."""
import sys

from maslab.platform.runtime import key_store as _implementation

sys.modules[__name__] = _implementation
