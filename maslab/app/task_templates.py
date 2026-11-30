"""Compatibility import for maslab.protocol.task_templates."""
import sys

from maslab.protocol import task_templates as _module

sys.modules[__name__] = _module
