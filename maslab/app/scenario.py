"""Compatibility import for maslab.platform.core.scenario_init."""
import sys

from maslab.platform.core import scenario_init as _module

sys.modules[__name__] = _module
