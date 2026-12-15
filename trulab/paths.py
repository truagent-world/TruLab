"""Path resolution for companion TruAgent repositories (Scenarios, Frontend, Documentation)."""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path

from trulab.protocol.errors import RegistryError

REPO_ROOT = Path(__file__).resolve().parents[1]


def _env_path(name: str) -> Path | None:
    value = os.environ.get(name, "").strip()
    return Path(value).expanduser() if value else None


def _is_patched_base(base: Path | None) -> bool:
    return base is not None and Path(base).resolve() != REPO_ROOT.resolve()


def validate_external_scenarios_dir(path: Path) -> Path:
    """Reject any Scenarios directory located inside the TruLab repository itself."""
    expanded = Path(path).expanduser()
    resolved = expanded.resolve()
    repo_resolved = REPO_ROOT.resolve()
    if resolved == repo_resolved or resolved.is_relative_to(repo_resolved):
        raise RegistryError(
            f"Invalid Scenarios directory '{path}': scenarios must live outside the TruLab repository "
            f"({repo_resolved}). Use the default sibling '../Scenarios' directory or set "
            "TRULAB_SCENARIOS_DIR to a directory outside TruLab."
        )
    return expanded


def frontend_root(base: Path | None = None) -> Path:
    """Resolve the Frontend root: patched base/frontend -> TRULAB_FRONTEND_DIR -> sibling Frontend/."""
    if _is_patched_base(base):
        local = Path(base) / "frontend"
        if local.is_dir():
            return local
    env = _env_path("TRULAB_FRONTEND_DIR")
    if env is not None:
        return env
    anchor = Path(base) if base is not None else REPO_ROOT
    for candidate in (anchor.parent / "Frontend", REPO_ROOT.parent / "Frontend"):
        if candidate.is_dir():
            return candidate
    return REPO_ROOT.parent / "Frontend"


def assets_root(base: Path | None = None) -> Path:
    """Resolve shared SVG assets: patched base -> TRULAB_ASSETS_DIR -> Frontend/assets -> sibling Documentation/assets."""
    if _is_patched_base(base):
        for local in (Path(base) / "frontend" / "assets", Path(base) / "docs" / "assets"):
            if local.is_dir():
                return local
    env = _env_path("TRULAB_ASSETS_DIR")
    if env is not None:
        return env
    anchor = Path(base) if base is not None else REPO_ROOT
    for candidate in (
        frontend_root(anchor) / "assets",
        anchor.parent / "Documentation" / "assets",
        REPO_ROOT.parent / "Documentation" / "assets",
    ):
        if candidate.is_dir():
            return candidate
    return frontend_root(anchor) / "assets"


def scenarios_root(base: Path | None = None) -> Path:
    """Resolve the Scenarios catalog root: patched test base -> TRULAB_SCENARIOS_DIR -> sibling ../Scenarios.

    TruLab never reads or creates scenarios inside the TruLab repository directory itself.
    """
    if _is_patched_base(base):
        return validate_external_scenarios_dir(Path(base) / "scenarios")
    env = _env_path("TRULAB_SCENARIOS_DIR")
    if env is not None:
        return validate_external_scenarios_dir(env)
    return validate_external_scenarios_dir(REPO_ROOT.parent / "Scenarios")


def has_valid_scenarios(root: Path | None = None) -> bool:
    """Return True when the resolved external scenarios directory contains at least one scenario.json."""
    try:
        target = validate_external_scenarios_dir(root) if root is not None else scenarios_root()
    except RegistryError:
        return False
    if target.is_symlink() or not target.is_dir():
        return False
    for child in target.iterdir():
        if child.name.startswith(".") or child.is_symlink() or not child.is_dir():
            continue
        if (child / "scenario.json").is_file():
            return True
    return False


def missing_scenarios_guidance(root: Path | None = None, *, ref: str | None = None) -> str:
    """Actionable onboarding message when required scenarios are missing."""
    target = Path(root) if root is not None else scenarios_root()
    header = (
        f"v3 Scenario not found: {ref} (searched in {target})."
        if ref
        else f"Scenario directory does not exist or has no scenarios: {target}."
    )
    return (
        f"{header}\n"
        "TruLab requires at least one Scenario in an external Scenarios directory "
        "(default: sibling ../Scenarios, or set TRULAB_SCENARIOS_DIR outside TruLab). Get started:\n"
        "  1. Clone the official Scenarios pack beside TruLab:\n"
        "       git clone https://github.com/truagent-world/Scenarios ../Scenarios\n"
        "  2. Create a minimal Scenario in the sibling Scenarios directory:\n"
        "       trulab scenario init my_scenario --with-agent Editor --with-task \"Complete the task\"\n"
        "  3. Import an existing Scenario directory or ZIP package:\n"
        "       trulab scenario import /path/to/scenario.zip\n"
        "  Tip: run 'trulab guide scenario' for a quick walkthrough."
    )


def missing_frontend_guidance(root: Path | None = None) -> str:
    """Actionable onboarding message when the companion Frontend repository is missing."""
    target = Path(root) if root is not None else frontend_root()
    return (
        f"Frontend UI directory not found at: {target}\n"
        "TruLab's Web UI mode requires the companion Frontend repository. Choose one option:\n"
        "  1. Clone the Frontend repository beside TruLab:\n"
        "       git clone https://github.com/truagent-world/Frontend ../Frontend\n"
        "     (or set TRULAB_FRONTEND_DIR=/path/to/Frontend)\n"
        "  2. Or run experiments directly in pure CLI mode (no Frontend required):\n"
        "       trulab guide                  # built-in CLI help\n"
        "       trulab scenario list          # browse Scenarios\n"
        "       trulab run DemoRun --scenario <name> --non-interactive --idle-timeout 30 --duration 600\n"
        "       trulab runs show DemoRun      # inspect results in terminal"
    )


def viewer_dir(base: Path | None = None) -> Path:
    """Resolve the Trace Viewer directory inside the Frontend repository."""
    return frontend_root(base) / "viewer"


def load_viewer_module(base: Path | None = None):
    """Dynamically load viewer.py from the external Frontend repository."""
    module_path = viewer_dir(base) / "viewer.py"
    if not module_path.is_file():
        raise FileNotFoundError(missing_frontend_guidance(frontend_root(base)))
    spec = importlib.util.spec_from_file_location("trulab_external_viewer", module_path)
    if spec is None or spec.loader is None:
        raise FileNotFoundError(f"Unable to load Trace viewer module from {module_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
