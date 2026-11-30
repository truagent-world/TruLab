"""Compatibility import for maslab.platform.core.trace."""
import sys

from maslab.platform.core import trace as _module

sys.modules[__name__] = _module
