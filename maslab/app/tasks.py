"""Compatibility import for maslab.platform.core.tasks."""
import sys

from maslab.platform.core import tasks as _module

sys.modules[__name__] = _module
