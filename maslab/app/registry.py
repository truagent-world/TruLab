"""Compatibility import for maslab.platform.core.registry."""
import sys

from maslab.platform.core import registry as _module

sys.modules[__name__] = _module
