#!/usr/bin/env python3
"""Tru Agent environment and dependency checker (standard library only).

Usage:
    python3 tools/check_env.py [--mode all|web|cli] [--json] [--strict]

Exit status:
    0  every hard core prerequisite passes: Python >= 3.9, `sqlite3`, importable `maslab`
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
RAFT_PORT = 13055
MIN_PYTHON = (3, 9)
HELPER_PASSWORD = REPO_ROOT / "state" / "admin-password"

OK = "ok"
WARN = "warn"
INFO = "info"
FAIL = "fail"

BADGES = {OK: "[OK]", WARN: "[WARN]", INFO: "[INFO]", FAIL: "[FAIL]"}
SUMMARY_LABELS = ((OK, "通过"), (WARN, "提醒"), (INFO, "提示"), (FAIL, "失败"))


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
            return True, "可达"
    except OSError as exc:
        reason = exc.strerror or exc.__class__.__name__
        return False, "不可达（%s）" % reason


def _check_python() -> Tuple[str, str, str]:
    version = "%d.%d.%d" % sys.version_info[:3]
    if sys.version_info[:2] >= MIN_PYTHON:
        return OK, version, ""
    return (
        FAIL,
        version,
        "需要 Python %d.%d 或更高版本。macOS 可执行 `brew install python@3.12`，"
        "Debian/Ubuntu 可执行 `sudo apt install python3`，然后用该 Python 重新运行 `./setup.sh`。"
        % MIN_PYTHON,
    )


def _check_sqlite() -> Tuple[str, str, str]:
    try:
        import sqlite3
    except ImportError as exc:  # pragma: no cover - broken interpreter
        return (
            FAIL,
            "无法导入 sqlite3（%s）" % exc,
            "当前 Python 未编译或未安装 sqlite3。安装发行版提供的 python3-sqlite3，"
            "或改用官方 python.org / Homebrew 的完整 Python。",
        )
    return OK, "SQLite %s" % sqlite3.sqlite_version, ""


def _check_maslab() -> Tuple[str, str, str]:
    try:
        import maslab  # noqa: F401
    except Exception:
        _ensure_root_on_path()
        try:
            import maslab  # noqa: F401
        except Exception as exc:
            return (
                FAIL,
                "无法导入（%s）" % exc,
                "在仓库根目录执行 `./setup.sh` 创建 .venv，或激活已安装 maslab 的环境后重试。",
            )
    package = Path(maslab.__file__).resolve().parent
    version = getattr(maslab, "__version__", "unknown")
    return OK, "%s（版本 %s）" % (package, version), ""


def _check_git() -> Tuple[str, str, str]:
    found = shutil.which("git")
    if found:
        return OK, found, ""
    return (
        WARN,
        "未找到 git",
        "安装 git 后可运行 `git` 工作区场景（分支、差异、合并）。"
        "macOS 执行 `xcode-select --install`；Debian/Ubuntu 执行 `sudo apt install git`。",
    )


def _check_zstd() -> Tuple[str, str, str]:
    found = shutil.which("zstd")
    if found:
        return OK, found, ""
    return (
        WARN,
        "未找到 zstd",
        "`dsh` 运行时需要 zstd。macOS 执行 `brew install zstd`；"
        "Debian/Ubuntu 执行 `sudo apt install zstd`。仅使用 Pi 或自定义 Agent 时可跳过。",
    )


def _dsh_binary() -> str:
    found = shutil.which("dsh")
    if found:
        return found
    try:
        from maslab.runtime.harness import DSH_BIN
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
        return OK, "；".join(found), ""
    return (
        WARN,
        "未找到 dsh 或 pi",
        "至少安装一个 Agent 运行时：`dsh`（DeepSeek Harness）或 "
        "`npm install -g @earendil-works/pi-coding-agent`（Pi），"
        "也可用 `--agent-runtimes` 绑定自有 Agent 命令。",
    )


def _raft_env_path() -> Path:
    try:
        from maslab.engine.repl import ENV_PATH
    except Exception:
        return Path.home() / "code" / "raft-source" / ".dev-env-maslab.json"
    return Path(ENV_PATH).expanduser()


def _check_raft() -> Tuple[str, str, str]:
    env_path = _raft_env_path()
    config_ok = env_path.is_file()
    config_note = "存在" if config_ok else "缺失"
    if config_ok:
        try:
            json.loads(env_path.read_text(encoding="utf-8"))
        except Exception:
            config_ok = False
            config_note = "无法解析"
    reachable, reach_note = _tcp_probe(RAFT_HOST, RAFT_PORT)
    detail = "配置 %s（%s）；服务 %s:%d %s" % (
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
            "本机 Raft 凭据尚未就绪：在 raft-source 根目录执行 `./raftdev start maslab`，"
            "默认生成 %s。" % env_path
        )
    if not reachable:
        hints.append(
            "启动本地 Raft 协作服务：`./raftdev start maslab`，用 `./raftdev ports maslab` 确认 "
            "%s:%d 正在监听。" % (RAFT_HOST, RAFT_PORT)
        )
    if reachable and not config_ok:
        hints.append("服务已可达但凭据文件缺失，请确认上述路径由同一份 Raft 开发环境生成。")
    hints.append("Web 预览、场景校验与 `scenario` 管理不依赖 Raft；启动实时 Agent 实验前必须就绪。")
    return WARN, detail, "\n".join(hints)


def _check_sandbox() -> Tuple[str, str, str]:
    helper_ready = False
    helper_error = ""
    try:
        _ensure_root_on_path()
        from maslab.runtime.environment import _helper_current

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
        detail = "隔离 helper 已安装且与仓库一致；%s 已保存（mode %04o）" % (
            HELPER_PASSWORD,
            password_mode if password_mode is not None else 0,
        )
        if password_mode is not None and password_mode != 0o600:
            return INFO, detail, "建议收紧权限：`chmod 600 state/admin-password`。"
        return OK, detail, ""
    parts = [
        "隔离 helper %s" % ("就绪" if helper_ready else "未安装"),
        "本机未保存管理员密码" if not password_ready else "已保存管理员密码",
    ]
    if helper_error:
        parts.append("检测异常：%s" % helper_error)
    return (
        INFO,
        "；".join(parts),
        "Web 临时授权只在启动服务的终端有效，请在 Run 页面查看 Environment。"
        "如需启动服务，请用 Python 3.11+ 执行 `python3 -m maslab.web --session-admin --port 8766`。"
        "仅做预览、校验与静态管理时可跳过。",
    )


def _check_node() -> Tuple[str, str, str]:
    found = shutil.which("node")
    if not found:
        return (
            INFO,
            "未安装",
            "仅前端契约测试需要 Node.js；Web UI 与 CLI 运行时不依赖它。",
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
    ("python", "Python 版本", _check_python, True, False),
    ("sqlite", "sqlite3 标准库", _check_sqlite, True, False),
    ("maslab", "maslab 可导入", _check_maslab, True, False),
    ("git", "git 可执行文件", _check_git, False, False),
    ("zstd", "zstd 可执行文件", _check_zstd, False, False),
    ("runtime", "Agent 运行时（dsh / pi）", _check_runtime, False, True),
    ("raft", "本地 Raft 服务", _check_raft, False, True),
    ("sandbox", "隔离沙盒授权", _check_sandbox, False, True),
    ("node", "Node.js（可选）", _check_node, False, False),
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
            detail = "检查异常：%s" % exc
            hint = "请提交 issue 或手动确认该项依赖。"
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
    parts = ["%d 项%s" % (counts.get(status, 0), label) for status, label in SUMMARY_LABELS]
    return "汇总：" + " · ".join(parts)


def _next_steps(mode: str) -> List[str]:
    steps = [
        "启动 Web 前端：./setup.sh --web            # 默认 http://localhost:8766",
        "启动实时实验前先开 Raft：./raftdev start maslab",
        "校验场景：python3 -m maslab validate scenarios/scenario_template --resolved",
        "浏览全部命令：python3 -m maslab --help",
    ]
    if mode == "cli":
        steps = [step for step in steps if not step.startswith("启动 Web")]
    return steps


def print_report(results: Sequence[CheckResult], mode: str, strict: bool) -> None:
    counts = _counts(results)
    title = "Tru Agent 环境与依赖检查"
    meta = "mode=%s · Python %d.%d.%d" % (
        mode,
        sys.version_info[0],
        sys.version_info[1],
        sys.version_info[2],
    )
    if strict:
        meta += " · strict"
    print("%s（%s）" % (title, meta))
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
        print("建议的下一步：")
        for result in flagged:
            print("  %s %s" % (BADGES[result.status], result.label))
            for hint_line in result.hint.splitlines():
                print("       %s" % hint_line)

    print("")
    print("常用命令：")
    for step in _next_steps(mode):
        print("  - %s" % step)


def payload(results: Sequence[CheckResult], mode: str, strict: bool, exit_code: int) -> dict:
    counts = _counts(results)
    return {
        "tool": "maslab-check-env",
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
        description="检查 Tru Agent 的 Python 内核前置条件、外部工具与实时运行条件。",
        epilog="--strict 会把 Raft、Agent 运行时与沙盒授权未就绪视为失败（退出码 1）。",
    )
    parser.add_argument(
        "--mode",
        choices=("all", "web", "cli"),
        default="all",
        help="检查范围：web/all 含前端测试用的 node 探测，cli 跳过（默认 all）",
    )
    parser.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="实时运行条件（Raft / Agent 运行时 / 沙盒授权）未就绪时以退出码 1 结束",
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
                print("结果：严格模式下仍有实时运行条件未就绪（见上方 [WARN] / [INFO]）。")
            else:
                print("结果：核心前置条件未满足，请先完成上方 [FAIL] 项。")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
