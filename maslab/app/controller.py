"""Compatibility import for maslab.platform.core.controller."""
import sys

from maslab.platform.core import controller as _module

sys.modules[__name__] = _module
