"""Compatibility alias for maslab.platform.tools.world_mounts."""
import sys

from maslab.platform.tools import world_mounts as _implementation

sys.modules[__name__] = _implementation
