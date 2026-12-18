#!/bin/sh
# Drop from root to PUID:PGID (defaults 1000:1000) before starting the app.
# If the container is already started as a non-root user, just run.
set -eu

if [ "$(id -u)" = "0" ]; then
  PUID="${PUID:-1000}"
  PGID="${PGID:-1000}"
  case "$PUID$PGID" in *[!0-9]*) echo "PUID/PGID must be numeric" >&2; exit 1 ;; esac
  if [ "$PUID" = "0" ]; then
    echo "Refusing to run as root (PUID=0)" >&2; exit 1
  fi
  # Numeric IDs need no /etc/passwd entry; HOME points somewhere writable.
  export HOME=/tmp
  exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups --no-new-privs -- "$@"
fi
exec "$@"
