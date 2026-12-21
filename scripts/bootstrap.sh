#!/usr/bin/env bash
# Setup only. Never start a controller, send a command or change existing refs.
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ ${1:-} == --help || ${1:-} == -h ]]; then
    echo 'Usage: bash scripts/bootstrap.sh [--clone] [--no-viz] [--npm-ci] [--jobs N]'
    exit 0
fi
if [[ $(uname -s) != Linux || $(uname -m) != x86_64 || ! -r /proc/self/status || ! -w /dev/shm ]]; then
    echo 'Requires Linux x86_64, /proc and writable /dev/shm' >&2
    exit 1
fi
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3,10) else "Python >= 3.10 required")'
if [[ ! -x .venv/bin/python ]]; then
    if python3 -c 'import ensurepip' 2>/dev/null; then
        python3 -m venv .venv
    else
        python3 -m venv --without-pip .venv
    fi
fi
.venv/bin/python -c 'import sys; assert sys.prefix != sys.base_prefix, "Expected a virtual environment"'
if ! .venv/bin/python -m pip --version >/dev/null 2>&1; then
    host_pip=$(python3 -c 'import pip, pathlib; print(pathlib.Path(pip.__file__).parent.parent)')
    PYTHONPATH="$host_pip" .venv/bin/python -m pip install --ignore-installed --no-deps pip
fi
export PATH="$PWD/.venv/bin:$PATH"
python3 -m pip install -e .
exec python3 -m rocos_test.setup "$@"
