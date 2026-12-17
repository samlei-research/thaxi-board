#!/bin/bash
# Run the ROS2 logger on the HOST (not in container) — ROS2 DDS doesn't work reliably inside Docker.
# Publishes LiDAR/odometry to ZMQ tcp://127.0.0.1:5556/5557 which the container's dashboard subscribes to.
source /opt/ros/humble/setup.bash
export ROS_DOMAIN_ID=${ROS_DOMAIN_ID:-123}
cd "$(dirname "$0")/.."
python3 logger/ros2_logger.py --config config/ros2.toml --output logs/log_$(date -u +%Y%m%d_%H%M%S)
