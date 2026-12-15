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
Usage:
  ./setup.sh                 Create .venv, install the TruLab CLI, and print the environment report
  ./setup.sh --check         Run the environment and dependency check only; do not modify .venv
  ./setup.sh --web [port]    Check the environment, then start the TruLab Web UI (default port 8766)

Environment variables:
  PYTHON=/path/to/python3    Interpreter used to create the virtual environment (default: python3)

Examples:
  ./setup.sh
  ./setup.sh --check
  ./setup.sh --web 8766
EOF
}

die() {
    printf 'Error: %s\n' "$*" >&2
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
            [ "$#" -ge 2 ] || die "--port requires a port number"
            PORT="$2"
            shift 2
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            usage >&2
            die "Unknown argument: $1"
            ;;
    esac
done

if [ -n "$PORT" ]; then
    case "$PORT" in
        *[!0-9]*)
            die "Port must be a number: $PORT"
            ;;
    esac
fi

command -v "$PYTHON" >/dev/null 2>&1 || die "$PYTHON not found. Install Python 3.9+ or set PYTHON to its path."

if ! "$PYTHON" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then
    die "Python 3.9 or higher is required (current: $("$PYTHON" --version 2>&1))."
fi

if [ "$MODE" = "check" ]; then
    exec "$PYTHON" tools/check_env.py
fi

run_python="$PYTHON"

if [ "$MODE" = "setup" ]; then
    if [ ! -d "$VENV_DIR" ]; then
        echo "Creating virtual environment: $VENV_DIR"
        if ! "$PYTHON" -m venv "$VENV_DIR"; then
            case "$VENV_DIR" in
                "$ROOT"/.venv) rm -rf "$VENV_DIR" ;;
                *) die "Unexpected virtual environment path; stopping: $VENV_DIR" ;;
            esac
            echo "Hint: could not create .venv; running directly with $PYTHON (the core has no third-party dependencies)." >&2
        fi
    fi

    if [ -x "$VENV_DIR/bin/python" ]; then
        run_python="$VENV_DIR/bin/python"
        if "$run_python" -m pip --version >/dev/null 2>&1; then
            echo "Installing the TruLab CLI"
            pip_install=("$run_python" -m pip install --quiet --no-input --disable-pip-version-check)
            # Editable pyproject.toml installs require pip 21.3 or later.
            if "${pip_install[@]}" 'pip>=21.3' && "${pip_install[@]}" -r requirements.txt -e .; then
                echo "Run source .venv/bin/activate, then use trulab --help"
            else
                echo "Hint: installation did not finish. You can still run python3 -m trulab --help from the repository root." >&2
            fi
        else
            echo "Hint: the virtual environment has no pip; skipping dependency installation (the core has no third-party dependencies)." >&2
        fi
    else
        echo "Hint: no usable virtual environment interpreter found; using $PYTHON." >&2
    fi

    if ! "$run_python" -c 'import trulab' 2>/dev/null; then
        die "Cannot import trulab. Make sure you run this script from the repository root."
    fi
    echo "TruLab importable: $("$run_python" -c 'import trulab; print(trulab.__file__)')"
    echo ""
fi

if [ "$MODE" = "web" ]; then
    if [ -x "$VENV_DIR/bin/python" ]; then
        run_python="$VENV_DIR/bin/python"
    fi
    if ! "$run_python" tools/check_env.py; then
        die "Core prerequisites are not met; stopping the Web UI."
    fi
    echo ""
    echo "Starting TruLab Web UI: http://localhost:${PORT:-8766}/"
    exec "$run_python" -m trulab.web --port "${PORT:-8766}"
fi

exec "$run_python" tools/check_env.py
