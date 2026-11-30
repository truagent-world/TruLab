"""Compatibility alias for maslab.platform.tools.world_gateway."""
import sys

from maslab.platform.tools import world_gateway as _implementation

sys.modules[__name__] = _implementation
