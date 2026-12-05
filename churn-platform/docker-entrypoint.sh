#!/bin/sh
# A mounted disk (Render, Docker volume) is usually owned by root. Make it writable for the app user, then drop privileges.
set -e
mkdir -p "${DATA_DIR:-/data}"
if [ "$(id -u)" = "0" ]; then
  chown -R app "${DATA_DIR:-/data}" 2>/dev/null || true
  exec runuser -u app -- "$@"
fi
exec "$@"
