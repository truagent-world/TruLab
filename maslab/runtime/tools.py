"""Legacy script and import for maslab.platform.runtime.tools_socket."""
import sys

if __name__ == "__main__":
    import runpy
    from pathlib import Path

    script = Path(__file__).resolve().parents[1] / "platform/runtime/tools_socket.py"
    runpy.run_path(str(script), run_name="__main__")
else:
    from maslab.platform.runtime import tools_socket as _implementation

    sys.modules[__name__] = _implementation
