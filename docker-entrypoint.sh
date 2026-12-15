#!/bin/bash
# Docker entrypoint — starts acq service then the requested command.
set -e

# Qt platform: use xcb if DISPLAY is set, otherwise offscreen
export QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-$([ -n "$DISPLAY" ] && echo xcb || echo offscreen)}"

# Start acq in background (sim mode by default, set ACQ_SIM=0 for Arena hardware)
mkdir -p /tmp/cam
if [ "${ACQ_SIM:-1}" = "1" ]; then
    /app/acq/target/release/acq --sim --sim-cameras "${SIM_CAMERAS:-3}" --config /app/config/cameras.toml &
else
    /app/acq/run_arena.sh --config /app/config/cameras.toml &
fi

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
    ros2-logger)
        shift
        exec python3 /app/logger/ros2_logger.py "$@"
        ;;
    shell)
        exec /bin/bash
        ;;
    *)
        exec "$@"
        ;;
esac
