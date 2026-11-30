"""Compatibility import for maslab.platform.core.runtime_config."""
import sys

from maslab.platform.core import runtime_config as _module

sys.modules[__name__] = _module
