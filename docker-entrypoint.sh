#!/bin/sh
set -eu

TARGET_DATA_DIR="${DATA_DIR:-/app/data}"

if [ "$(id -u)" = "0" ]; then
    if ! mkdir -p "$TARGET_DATA_DIR"; then
        echo "WARNING: docker-entrypoint.sh failed to create data directory '$TARGET_DATA_DIR'" >&2
    fi
    if [ -w "$TARGET_DATA_DIR" ]; then
        if ! chown -R appuser:appuser "$TARGET_DATA_DIR"; then
            echo "WARNING: docker-entrypoint.sh failed to chown '$TARGET_DATA_DIR' to appuser:appuser" >&2
        fi
    fi
    exec gosu appuser "$@"
fi

exec "$@"
