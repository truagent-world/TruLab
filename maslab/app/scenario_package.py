"""Compatibility import for maslab.platform.core.package_io."""
import sys

from maslab.platform.core import package_io as _module

sys.modules[__name__] = _module
