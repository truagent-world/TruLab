"""Compatibility import for maslab.protocol.policy."""
import sys

from maslab.protocol import policy as _module

sys.modules[__name__] = _module
