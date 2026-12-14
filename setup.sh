#!/usr/bin/env bash
# TruLab one-click setup, environment check, and Web launch.
#
#   ./setup.sh                 create .venv, install TruLab, verify trulab, run the check
#   ./setup.sh --check         run the environment check only (no venv mutation)
#   ./setup.sh --web [port]    run the environment check, then start the Web UI
#
# The Python core has no third-party dependencies; `requirements.txt` is a
# commented manifest and installs nothing.
set -euo pipefail

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$ROOT"

PYTHON=${PYTHON:-python3}
VENV_DIR="$ROOT/.venv"
MODE="setup"
PORT=""

usage() {
    cat <<'EOF'
用法:
  ./setup.sh                 创建 .venv、安装 TruLab 命令行工具并输出环境报告
  ./setup.sh --check         仅运行环境与依赖检查，不修改 .venv
  ./setup.sh --web [port]    先检查环境，再启动 TruLab Web 前端（默认端口 8766）

环境变量:
  PYTHON=/path/to/python3    指定用于创建虚拟环境的解释器（默认 python3）

示例:
  ./setup.sh
  ./setup.sh --check
  ./setup.sh --web 8766
EOF
}

die() {
    printf '错误：%s\n' "$*" >&2
    exit 1
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --check)
            MODE="check"
            shift
            ;;
        --web)
            MODE="web"
            shift
            if [ "$#" -gt 0 ] && [ -n "$1" ] && [ "${1#-}" = "$1" ]; then
                PORT="$1"
                shift
            fi
            ;;
        --web=*)
            MODE="web"
            PORT="${1#--web=}"
            shift
            ;;
        --port)
            [ "$#" -ge 2 ] || die "--port 需要一个端口号"
            PORT="$2"
            shift 2
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            usage >&2
            die "未知参数：$1"
            ;;
    esac
done

if [ -n "$PORT" ]; then
    case "$PORT" in
        *[!0-9]*)
            die "端口必须是数字：$PORT"
            ;;
    esac
fi

command -v "$PYTHON" >/dev/null 2>&1 || die "找不到 $PYTHON。请安装 Python 3.9+，或设置 PYTHON 指向它。"

if ! "$PYTHON" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then
    die "需要 Python 3.9 或更高版本（当前：$("$PYTHON" --version 2>&1)）。"
fi

if [ "$MODE" = "check" ]; then
    exec "$PYTHON" tools/check_env.py
fi

run_python="$PYTHON"

if [ "$MODE" = "setup" ]; then
    if [ ! -d "$VENV_DIR" ]; then
        echo "创建虚拟环境：$VENV_DIR"
        if ! "$PYTHON" -m venv "$VENV_DIR"; then
            case "$VENV_DIR" in
                "$ROOT"/.venv) rm -rf "$VENV_DIR" ;;
                *) die "虚拟环境路径异常，已停止：$VENV_DIR" ;;
            esac
            echo "提示：无法创建 .venv，改用 $PYTHON 直接运行（内核零第三方依赖）。" >&2
        fi
    fi

    if [ -x "$VENV_DIR/bin/python" ]; then
        run_python="$VENV_DIR/bin/python"
        if "$run_python" -m pip --version >/dev/null 2>&1; then
            echo "安装 TruLab 命令行工具"
            pip_install=("$run_python" -m pip install --quiet --no-input --disable-pip-version-check)
            # Editable pyproject.toml installs require pip 21.3 or later.
            if "${pip_install[@]}" 'pip>=21.3' && "${pip_install[@]}" -r requirements.txt -e .; then
                echo "执行 source .venv/bin/activate 后可使用 trulab --help"
            else
                echo "提示：安装未完成。仍可在仓库根目录运行 python3 -m trulab --help。" >&2
            fi
        else
            echo "提示：虚拟环境缺少 pip，跳过依赖安装（内核零第三方依赖）。" >&2
        fi
    else
        echo "提示：未找到可用的虚拟环境解释器，使用 $PYTHON。" >&2
    fi

    if ! "$run_python" -c 'import trulab' 2>/dev/null; then
        die "无法导入 trulab。请确认在仓库根目录运行本脚本。"
    fi
    echo "TruLab 可导入：$("$run_python" -c 'import trulab; print(trulab.__file__)')"
    echo ""
fi

if [ "$MODE" = "web" ]; then
    if [ -x "$VENV_DIR/bin/python" ]; then
        run_python="$VENV_DIR/bin/python"
    fi
    if ! "$run_python" tools/check_env.py; then
        die "核心前置条件未满足，已停止启动 Web 前端。"
    fi
    echo ""
    echo "启动 TruLab Web 前端：http://localhost:${PORT:-8766}/"
    exec "$run_python" -m trulab.web --port "${PORT:-8766}"
fi

exec "$run_python" tools/check_env.py
