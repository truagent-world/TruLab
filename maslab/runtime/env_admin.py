#!/usr/bin/python3
"""Legacy script and import for maslab.platform.runtime.env_admin."""
import sys

if __name__ == "__main__":
    import runpy
    from pathlib import Path

    script = Path(__file__).resolve().parents[1] / "platform/runtime/env_admin.py"
    runpy.run_path(str(script), run_name="__main__")
else:
    from maslab.platform.runtime import env_admin as _implementation

    sys.modules[__name__] = _implementation
