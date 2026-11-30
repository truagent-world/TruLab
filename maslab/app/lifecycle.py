"""Compatibility import for maslab.platform.core.lifecycle."""
import sys

from maslab.platform.core import lifecycle as _module

sys.modules[__name__] = _module
