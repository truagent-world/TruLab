"""Compatibility import for maslab.platform.core.event_trace."""
import sys

from maslab.platform.core import event_trace as _module

sys.modules[__name__] = _module
