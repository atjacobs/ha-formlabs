#!/bin/bash
# Start PreFormServer for the Formlabs (Local) integration.
set -euo pipefail

export DISPLAY="${DISPLAY:-:99}"
export HOME="${HOME:-/data}"
mkdir -p "$HOME" /share/formlabs/queue /share/formlabs/archive

# PreFormServer draws with OpenGL, so it needs a (virtual) X display.
/opt/setup-virtual-xorg-display.sh >/dev/null

if [ -z "${PREFORM_LAUNCHER:-}" ]; then
  exec /opt/PreFormServer/PreFormServer --port 44388
fi

# aarch64 (experimental): run the x86-64 program through Box64. It sometimes crashes
# while starting up, so start it again when it stops.
while true; do
  set +e
  ${PREFORM_LAUNCHER} /opt/PreFormServer/PreFormServer --port 44388
  code=$?
  set -e
  echo "PreFormServer stopped (exit ${code}); starting it again in 3 s" >&2
  sleep 3
done
