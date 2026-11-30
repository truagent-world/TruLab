"""Compatibility import for maslab.platform.core.observability."""
import sys

from maslab.platform.core import observability as _module

sys.modules[__name__] = _module
