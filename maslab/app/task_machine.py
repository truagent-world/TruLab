"""Compatibility import for maslab.protocol.task_machine."""
import sys

from maslab.protocol import task_machine as _module

sys.modules[__name__] = _module
