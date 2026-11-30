"""Compatibility import for maslab.platform.runtime.raft_client."""
import sys

from maslab.platform.runtime import raft_client as _implementation

sys.modules[__name__] = _implementation
