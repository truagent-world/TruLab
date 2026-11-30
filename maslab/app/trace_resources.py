"""Compatibility import for maslab.platform.core.trace_resources."""
import sys

from maslab.platform.core import trace_resources as _module

sys.modules[__name__] = _module
