"""Compatibility import for maslab.platform.core.events_engine."""
import sys

from maslab.platform.core import events_engine as _module

sys.modules[__name__] = _module
