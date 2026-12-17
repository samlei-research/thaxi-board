#!/bin/bash
# Docker entrypoint — starts acq service then the requested command.
set -e

mkdir -p /tmp/cam
if [ "${ACQ_SIM:-1}" = "1" ]; then
    /app/acq/target/release/acq --sim --sim-cameras "${SIM_CAMERAS:-3}" --config /app/config/cameras.toml &
else
    /app/acq/run_arena.sh --config /app/config/cameras.toml &
fi

ACQ_PID=$!
echo "acq started (pid $ACQ_PID, platform=$QT_QPA_PLATFORM)"
trap "kill $ACQ_PID 2>/dev/null" EXIT

# Qt platform: use xcb if DISPLAY is set, otherwise offscreen
export QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-$([ -n "$DISPLAY" ] && echo xcb || echo offscreen)}"

sleep 2

# Start ROS2 sensor logger in background if enabled (shares /tmp ZMQ sockets with dashboard)
if [ "${ROS2_LOGGER:-0}" = "1" ]; then
    mkdir -p /app/logs
    LOG_DIR="/app/logs/log_$(date -u +%Y%m%d_%H%M%S)"
    mkdir -p "$LOG_DIR"
    echo "Starting ROS2 logger → $LOG_DIR"
    source /opt/ros/humble/setup.bash 2>/dev/null && FASTRTPS_DEFAULT_PROFILES_FILE=/app/config/fastdds_udp_only.xml python3 /app/logger/ros2_logger.py --config /app/config/ros2.toml --output "$LOG_DIR" &
    ROS2_PID=$!
    trap "kill $ACQ_PID $ROS2_PID 2>/dev/null" EXIT
fi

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
