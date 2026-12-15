#!/bin/bash
# Docker entrypoint — starts acq service then the requested command.
set -e

# Qt platform: use xcb if DISPLAY is set, otherwise offscreen
export QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-$([ -n "$DISPLAY" ] && echo xcb || echo offscreen)}"

# Start acq in background (sim mode by default, set ACQ_SIM=0 for Arena hardware)
mkdir -p /tmp/cam

/app/acq/run_arena.sh --config /app/config/cameras.toml &

ACQ_PID=$!
echo "acq started (pid $ACQ_PID, platform=$QT_QPA_PLATFORM)"
trap "kill $ACQ_PID 2>/dev/null" EXIT

sleep 2

case "${1:-dashboard}" in
    dashboard)
        exec python3 /app/dashboard/dashboard.py
        ;;
    logger)
        shift
        exec python3 /app/logger/logger.py "$@"
        ;;
    shell)
        exec /bin/bash
        ;;
    *)
        exec "$@"
        ;;
esac
