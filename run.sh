#!/bin/sh
set -eu

cd "$(dirname "$0")"
if [ -x .runtime/uv ]; then
    export UV_PYTHON_INSTALL_DIR="$PWD/.runtime/python"
    export UV_CACHE_DIR="$PWD/.runtime/cache"
    python=$(.runtime/uv python find --no-project 3.13)
else
    python=python3
fi

if [ -x .runtime/bin/kaggle ] && [ -z "${SANTA_KAGGLE:-}" ]; then
    export SANTA_KAGGLE="$PWD/.runtime/bin/kaggle"
fi
if [ -x .runtime/zig/ziglang/zig ] && [ -z "${CXX:-}" ]; then
    export CXX='.runtime/zig/ziglang/zig c++'
    export ZIG_GLOBAL_CACHE_DIR="$PWD/.runtime/zig-global"
    export ZIG_LOCAL_CACHE_DIR="$PWD/.runtime/zig-local"
fi
exec "$python" -B main.py "$@"
