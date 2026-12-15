#!/usr/bin/env python3
"""TruLab environment and dependency checker (standard library only).

Usage:
    python3 tools/check_env.py [--mode all|web|cli] [--json] [--strict]

Exit status:
    0  every hard core prerequisite passes: Python >= 3.9, `sqlite3`, importable `trulab`
    1  a hard core prerequisite fails, or `--strict` is set and a live-run check
       (Raft service, Agent runtime, sandbox isolation) is not ready

`--mode web` and `--mode all` probe the same set, including the optional Node
binary used by the frontend contract tests. `--mode cli` skips that probe
because the command-line workflow never needs Node.
"""

from __future__ import annotations

import argparse
import json
import shutil
import socket
import stat
import subprocess
import sys
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Sequence, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
RAFT_HOST = "127.0.0.1"
RAFT_PORT = 13051
MIN_PYTHON = (3, 9)
HELPER_PASSWORD = REPO_ROOT / "state" / "admin-password"

OK = "ok"
WARN = "warn"
INFO = "info"
FAIL = "fail"

BADGES = {OK: "[OK]", WARN: "[WARN]", INFO: "[INFO]", FAIL: "[FAIL]"}
SUMMARY_LABELS = ((OK, "passed"), (WARN, "warnings"), (INFO, "info"), (FAIL, "failed"))


@dataclass
class CheckResult:
    check_id: str
    label: str
    status: str
    detail: str = ""
    hint: str = ""
    hard: bool = False
    live: bool = False


def _ensure_root_on_path() -> None:
    root = str(REPO_ROOT)
    if root not in sys.path:
        sys.path.insert(0, root)


def _tcp_probe(host: str, port: int, timeout: float = 0.8) -> Tuple[bool, str]:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True, "reachable"
    except OSError as exc:
        reason = exc.strerror or exc.__class__.__name__
        return False, "unreachable (%s)" % reason


def _check_python() -> Tuple[str, str, str]:
    version = "%d.%d.%d" % sys.version_info[:3]
    if sys.version_info[:2] >= MIN_PYTHON:
        return OK, version, ""
    return (
        FAIL,
        version,
        "Python %d.%d or higher is required. On macOS run `brew install python@3.12`; "
        "on Debian/Ubuntu run `sudo apt install python3`, then rerun `./setup.sh` with that Python."
        % MIN_PYTHON,
    )


def _check_sqlite() -> Tuple[str, str, str]:
    try:
        import sqlite3
    except ImportError as exc:  # pragma: no cover - broken interpreter
        return (
            FAIL,
            "Cannot import sqlite3 (%s)" % exc,
            "This Python was built without or does not include sqlite3. Install your distribution's python3-sqlite3 package, "
            "or use the full Python from python.org or Homebrew.",
        )
    return OK, "SQLite %s" % sqlite3.sqlite_version, ""


def _check_trulab() -> Tuple[str, str, str]:
    try:
        import trulab  # noqa: F401
    except Exception:
        _ensure_root_on_path()
        try:
            import trulab  # noqa: F401
        except Exception as exc:
            return (
                FAIL,
                "Cannot import (%s)" % exc,
                "Run `./setup.sh` from the repository root to create .venv, or activate an environment with trulab installed and retry.",
            )
    package = Path(trulab.__file__).resolve().parent
    version = getattr(trulab, "__version__", "unknown")
    return OK, "%s (version %s)" % (package, version), ""


def _check_git() -> Tuple[str, str, str]:
    found = shutil.which("git")
    if found:
        return OK, found, ""
    return (
        WARN,
        "git not found",
        "Install git to run `git` workspace scenarios (branches, diffs, merges). "
        "On macOS run `xcode-select --install`; on Debian/Ubuntu run `sudo apt install git`.",
    )


def _check_zstd() -> Tuple[str, str, str]:
    found = shutil.which("zstd")
    if found:
        return OK, found, ""
    return (
        WARN,
        "zstd not found",
        "The `dsh` runtime requires zstd. On macOS run `brew install zstd`; "
        "on Debian/Ubuntu run `sudo apt install zstd`. You can skip this when only using Pi or custom Agents.",
    )


def _dsh_binary() -> str:
    found = shutil.which("dsh")
    if found:
        return found
    try:
        from trulab.runtime.harness import DSH_BIN
    except Exception:
        return ""
    candidate = Path(DSH_BIN)
    return str(candidate) if candidate.is_file() else ""


def _check_runtime() -> Tuple[str, str, str]:
    dsh = _dsh_binary()
    pi = shutil.which("pi") or ""
    found = []
    if dsh:
        found.append("dsh: %s" % dsh)
    if pi:
        found.append("pi: %s" % pi)
    if found:
        return OK, "; ".join(found), ""
    return (
        WARN,
        "dsh or pi not found",
        "Install at least one Agent Runtime: `dsh` (DeepSeek Harness) or "
        "`npm install -g @earendil-works/pi-coding-agent` (Pi). "
        "You can also bind a custom Agent command with `--agent-runtimes`.",
    )


def _raft_env_path() -> Path:
    try:
        from trulab.engine.repl import ENV_PATH
    except Exception:
        return Path.home() / "code" / "raft-source" / ".dev-env-trulab.json"
    return Path(ENV_PATH).expanduser()


def _check_raft() -> Tuple[str, str, str]:
    env_path = _raft_env_path()
    config_ok = env_path.is_file()
    config_note = "present" if config_ok else "missing"
    if config_ok:
        try:
            json.loads(env_path.read_text(encoding="utf-8"))
        except Exception:
            config_ok = False
            config_note = "unreadable"
    reachable, reach_note = _tcp_probe(RAFT_HOST, RAFT_PORT)
    detail = "Config %s (%s); service %s:%d %s" % (
        env_path,
        config_note,
        RAFT_HOST,
        RAFT_PORT,
        reach_note,
    )
    if config_ok and reachable:
        return OK, detail, ""
    hints = []
    if not config_ok:
        hints.append(
            "Local Raft credentials are not ready: run `./raftdev start trulab` in the raft-source root; "
            "it generates %s by default." % env_path
        )
    if not reachable:
        hints.append(
            "Start the local Raft collaboration service: `./raftdev start trulab`, then confirm with "
            "`./raftdev ports trulab` that %s:%d is listening." % (RAFT_HOST, RAFT_PORT)
        )
    if reachable and not config_ok:
        hints.append("The service is reachable but the credentials file is missing; confirm the path above comes from the same Raft development environment.")
    hints.append("Web preview, Scenario validation, and `scenario` management do not depend on Raft; it must be ready before starting live Agent experiments.")
    return WARN, detail, "\n".join(hints)


def _check_sandbox() -> Tuple[str, str, str]:
    helper_ready = False
    helper_error = ""
    try:
        _ensure_root_on_path()
        from trulab.runtime.environment import _helper_current

        helper_ready = bool(_helper_current())
    except Exception as exc:
        helper_error = str(exc)
    password_ready = HELPER_PASSWORD.is_file()
    password_mode = None
    if password_ready:
        try:
            password_mode = stat.S_IMODE(HELPER_PASSWORD.stat().st_mode)
        except OSError:
            password_mode = None
    if helper_ready and password_ready:
        detail = "Isolation helper is installed and matches the repository; %s is saved (mode %04o)" % (
            HELPER_PASSWORD,
            password_mode if password_mode is not None else 0,
        )
        if password_mode is not None and password_mode != 0o600:
            return INFO, detail, "Consider tightening permissions: `chmod 600 state/admin-password`."
        return OK, detail, ""
    parts = [
        "Isolation helper: %s" % ("ready" if helper_ready else "not installed"),
        "No local admin password saved" if not password_ready else "Local admin password saved",
    ]
    if helper_error:
        parts.append("Check error: %s" % helper_error)
    return (
        INFO,
        "; ".join(parts),
        "Web temporary authorization is valid only in the terminal that started the service; check Environment on the Run page. "
        "To start the service, run `python3 -m trulab.web --session-admin --port 8766` with Python 3.11+. "
        "You can skip this for preview, validation, and static management only.",
    )


def _check_node() -> Tuple[str, str, str]:
    found = shutil.which("node")
    if not found:
        return (
            INFO,
            "Not installed",
            "Node.js is needed only for frontend contract tests; the Web UI and CLI runtime do not depend on it.",
        )
    version = ""
    try:
        completed = subprocess.run(
            [found, "--version"], capture_output=True, text=True, timeout=5
        )
        version = (completed.stdout or "").strip()
    except Exception:
        version = ""
    return OK, "%s%s" % (found, " (%s)" % version if version else ""), ""


CHECKS: Sequence[Tuple[str, str, Callable[[], Tuple[str, str, str]], bool, bool]] = (
    ("python", "Python version", _check_python, True, False),
    ("sqlite", "sqlite3 standard library", _check_sqlite, True, False),
    ("trulab", "TruLab importable", _check_trulab, True, False),
    ("git", "git executable", _check_git, False, False),
    ("zstd", "zstd executable", _check_zstd, False, False),
    ("runtime", "Agent Runtime (dsh / pi)", _check_runtime, False, True),
    ("raft", "Local Raft service", _check_raft, False, True),
    ("sandbox", "Isolated sandbox authorization", _check_sandbox, False, True),
    ("node", "Node.js (optional)", _check_node, False, False),
)

MODE_CHECKS = {
    "all": tuple(check[0] for check in CHECKS),
    "web": tuple(check[0] for check in CHECKS),
    "cli": tuple(check[0] for check in CHECKS if check[0] != "node"),
}


def run_checks(mode: str) -> List[CheckResult]:
    selected = set(MODE_CHECKS[mode])
    results: List[CheckResult] = []
    for check_id, label, probe, hard, live in CHECKS:
        if check_id not in selected:
            continue
        try:
            status, detail, hint = probe()
        except Exception as exc:  # a probe must never abort the report
            status = FAIL if hard else WARN
            detail = "Check error: %s" % exc
            hint = "Please file an issue or verify this dependency manually."
        results.append(
            CheckResult(
                check_id=check_id,
                label=label,
                status=status,
                detail=detail,
                hint=hint,
                hard=hard,
                live=live,
            )
        )
    return results


def _display_width(text: str) -> int:
    width = 0
    for char in text:
        width += 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1
    return width


def _pad(text: str, width: int) -> str:
    return text + " " * max(0, width - _display_width(text))


def _counts(results: Sequence[CheckResult]) -> dict:
    counts = {OK: 0, WARN: 0, INFO: 0, FAIL: 0}
    for result in results:
        counts[result.status] = counts.get(result.status, 0) + 1
    return counts


def _summary_line(counts: dict) -> str:
    parts = ["%d %s" % (counts.get(status, 0), label) for status, label in SUMMARY_LABELS]
    return "Summary: " + " · ".join(parts)


def _next_steps(mode: str) -> List[str]:
    steps = [
        "Start the Web UI: ./setup.sh --web            # default http://localhost:8766",
        "Start Raft before live experiments: ./raftdev start trulab",
        "Validate a Scenario: trulab validate scenarios/scenario_template --resolved",
        "Browse all commands: trulab --help",
    ]
    if mode == "cli":
        steps = [step for step in steps if not step.startswith("Start the Web")]
    return steps


def print_report(results: Sequence[CheckResult], mode: str, strict: bool) -> None:
    counts = _counts(results)
    title = "TruLab Environment and Dependency Check"
    meta = "mode=%s · Python %d.%d.%d" % (
        mode,
        sys.version_info[0],
        sys.version_info[1],
        sys.version_info[2],
    )
    if strict:
        meta += " · strict"
    print("%s (%s)" % (title, meta))
    line = "─" * 72
    print(line)
    labels = [result.label for result in results]
    label_width = max([_display_width(label) for label in labels] + [8])
    for result in results:
        print(
            "  %s  %s  %s"
            % (
                _pad(BADGES[result.status], 6),
                _pad(result.label, label_width),
                result.detail,
            )
        )
    print(line)
    print(_summary_line(counts))

    flagged = [result for result in results if result.status != OK and result.hint]
    if flagged:
        print("")
        print("Suggested next steps:")
        for result in flagged:
            print("  %s %s" % (BADGES[result.status], result.label))
            for hint_line in result.hint.splitlines():
                print("       %s" % hint_line)

    print("")
    print("Common commands:")
    for step in _next_steps(mode):
        print("  - %s" % step)


def payload(results: Sequence[CheckResult], mode: str, strict: bool, exit_code: int) -> dict:
    counts = _counts(results)
    return {
        "tool": "trulab-check-env",
        "version": 1,
        "mode": mode,
        "strict": bool(strict),
        "platform": sys.platform,
        "python": "%d.%d.%d" % sys.version_info[:3],
        "ok": exit_code == 0,
        "exit_code": exit_code,
        "summary": counts,
        "checks": [
            {
                "id": result.check_id,
                "label": result.label,
                "status": result.status,
                "badge": BADGES[result.status],
                "detail": result.detail,
                "hint": result.hint,
                "hard": result.hard,
                "live": result.live,
            }
            for result in results
        ],
    }


def resolve_exit_code(results: Sequence[CheckResult], strict: bool) -> int:
    if any(result.hard and result.status == FAIL for result in results):
        return 1
    if strict and any(result.live and result.status != OK for result in results):
        return 1
    return 0


def _parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Check TruLab Python core prerequisites, external tools, and live-run conditions.",
        epilog="--strict treats an unready Raft service, Agent Runtime, or sandbox authorization as a failure (exit code 1).",
    )
    parser.add_argument(
        "--mode",
        choices=("all", "web", "cli"),
        default="all",
        help="Check scope: web/all include the node probe for frontend tests; cli skips it (default all)",
    )
    parser.add_argument("--json", action="store_true", help="Output machine-readable JSON")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Exit with code 1 when live-run conditions (Raft / Agent Runtime / sandbox authorization) are not ready",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    results = run_checks(args.mode)
    exit_code = resolve_exit_code(results, args.strict)
    if args.json:
        print(json.dumps(payload(results, args.mode, args.strict, exit_code), ensure_ascii=False, indent=2))
    else:
        print_report(results, args.mode, args.strict)
        if exit_code != 0:
            print("")
            if args.strict:
                print("Result: live-run conditions are still not ready in strict mode (see [WARN] / [INFO] above).")
            else:
                print("Result: core prerequisites are not met; resolve the [FAIL] items above first.")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
