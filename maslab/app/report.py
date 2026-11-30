"""Compatibility import for maslab.platform.core.report."""
import sys

from maslab.platform.core import report as _module

sys.modules[__name__] = _module
