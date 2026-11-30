"""Compatibility import for maslab.protocol.models."""
import sys

from maslab.protocol import models as _module

sys.modules[__name__] = _module
