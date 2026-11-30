"""Compatibility alias for maslab.platform.tools.generic_db."""
import sys

from maslab.platform.tools import generic_db as _implementation

sys.modules[__name__] = _implementation
