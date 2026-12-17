#!/bin/sh
set -eu

TARGET_DATA_DIR="${DATA_DIR:-/app/data}"

if [ "$(id -u)" = "0" ]; then
    mkdir -p "$TARGET_DATA_DIR" 2>/dev/null || true
    if [ -w "$TARGET_DATA_DIR" ]; then
        chown -R appuser:appuser "$TARGET_DATA_DIR" 2>/dev/null || true
    fi
    exec gosu appuser "$@"
fi

exec "$@"
