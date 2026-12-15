"""ROS2 sensor logger — subscribes to PointCloud2 and Odometry topics and logs
to the same 123D Arrow IPC session directory as the camera logger.

Requires rclpy (ROS2). If ROS2 is not available, the logger skips gracefully.

Usage:
    python ros2_logger.py --config config/ros2.toml --output logs/log_<UTC>/
"""

import argparse
import json
import struct
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import numpy as np
import pyarrow as pa
import pyarrow.ipc as ipc

# ── Optional ROS2 import ──
try:
    import rclpy
    from rclpy.node import Node
    from sensor_msgs.msg import PointCloud2, PointField
    from nav_msgs.msg import Odometry
    from std_msgs.msg import Header
    ROS2_AVAILABLE = True
except ImportError:
    ROS2_AVAILABLE = False
    rclpy = None
    Node = object


def parse_ros2_config(path: str) -> dict:
    import tomllib
    with open(path, "rb") as f:
        return tomllib.load(f)


# ── PointCloud2 parsing ──

_DATATYPE_SIZES = {
    PointField.INT8: 1, PointField.UINT8: 1, PointField.INT16: 2,
    PointField.UINT16: 2, PointField.INT32: 4, PointField.UINT32: 4,
    PointField.FLOAT32: 4, PointField.FLOAT64: 8,
} if ROS2_AVAILABLE else {}


def pointcloud2_to_numpy(msg) -> tuple[np.ndarray, list[str]]:
    """Convert sensor_msgs/PointCloud2 to (N, D) float32 array + field names."""
    fields = [f.name for f in msg.fields]
    dtype_list = []
    for f in msg.fields:
        dt = np.dtype({
            1: np.int8, 2: np.uint8, 3: np.int16, 4: np.uint16,
            5: np.int32, 6: np.uint32, 7: np.float32, 8: np.float64,
        }[f.datatype])
        dtype_list.append((f.name, dt, f.count))
    dt = np.dtype(dtype_list)
    arr = np.frombuffer(msg.data, dtype=dt)
    # Extract xyz as float32
    points = np.zeros((arr.shape[0], len(fields)), dtype=np.float32)
    for i, name in enumerate(fields):
        points[:, i] = arr[name].astype(np.float32)
    return points, fields


# ── Arrow schemas ──

POINTCLOUD_SCHEMA = pa.schema([
    pa.field("timestamp_ns", pa.uint64()),
    pa.field("sensor_id", pa.string()),
    pa.field("frame_id", pa.string()),
    pa.field("seq", pa.uint32()),
    pa.field("width", pa.uint32()),
    pa.field("height", pa.uint32()),
    pa.field("num_points", pa.uint32()),
    pa.field("fields", pa.list_(pa.string())),
    pa.field("pointcloud_path", pa.string()),
])

ODOMETRY_SCHEMA = pa.schema([
    pa.field("timestamp_ns", pa.uint64()),
    pa.field("sensor_id", pa.string()),
    pa.field("frame_id", pa.string()),
    pa.field("child_frame_id", pa.string()),
    pa.field("seq", pa.uint32()),
    pa.field("pos_x", pa.float64()),
    pa.field("pos_y", pa.float64()),
    pa.field("pos_z", pa.float64()),
    pa.field("quat_x", pa.float64()),
    pa.field("quat_y", pa.float64()),
    pa.field("quat_z", pa.float64()),
    pa.field("quat_w", pa.float64()),
    pa.field("lin_vel_x", pa.float64()),
    pa.field("lin_vel_y", pa.float64()),
    pa.field("lin_vel_z", pa.float64()),
    pa.field("ang_vel_x", pa.float64()),
    pa.field("ang_vel_y", pa.float64()),
    pa.field("ang_vel_z", pa.float64()),
])


class Ros2Logger(Node if ROS2_AVAILABLE else object):
    """ROS2 node that logs PointCloud2 and Odometry to Arrow IPC + binary files."""

    def __init__(self, config: dict, log_dir: Path, batch_size: int = 50):
        if not ROS2_AVAILABLE:
            raise RuntimeError("rclpy not available — ROS2 not installed")
        super().__init__("thaxi_ros2_logger")

        self.log_dir = log_dir
        self.batch_size = batch_size
        self.config = config

        # ── PointCloud ──
        self._pc_buffer: list[dict] = []
        self._pc_seq = 0
        self._pc_writer: Optional[ipc.RecordBatchStreamWriter] = None
        self._pc_file = log_dir / "pointcloud.arrow"
        self._pc_data_dir = log_dir / "sensors" / "pointcloud"
        self._pc_data_dir.mkdir(parents=True, exist_ok=True)
        self._pc_schema = POINTCLOUD_SCHEMA

        pc_cfg = config.get("topics", {}).get("pointcloud", {})
        self._pc_enabled = pc_cfg.get("enabled", False)
        self._pc_topic = pc_cfg.get("topic", "/lidar/points")
        self._pc_max_points = pc_cfg.get("max_points_per_msg", 500000)

        if self._pc_enabled:
            self.create_subscription(
                PointCloud2, self._pc_topic, self._on_pointcloud, 10)
            self.get_logger().info(f"Subscribed PointCloud2: {self._pc_topic}")

        # ── Odometry ──
        self._odom_buffer: list[dict] = []
        self._odom_seq = 0
        self._odom_writer: Optional[ipc.RecordBatchStreamWriter] = None
        self._odom_file = log_dir / "odometry.arrow"
        self._odom_schema = ODOMETRY_SCHEMA

        odom_cfg = config.get("topics", {}).get("odometry", {})
        self._odom_enabled = odom_cfg.get("enabled", False)
        self._odom_topic = odom_cfg.get("topic", "/odom")

        if self._odom_enabled:
            self.create_subscription(
                Odometry, self._odom_topic, self._on_odometry, 10)
            self.get_logger().info(f"Subscribed Odometry: {self._odom_topic}")

    # ── PointCloud callback ──
    def _on_pointcloud(self, msg: "PointCloud2"):
        try:
            ts_ns = msg.header.stamp.sec * 1_000_000_000 + msg.header.stamp.nanosec
            points, fields = pointcloud2_to_numpy(msg)
            if len(points) > self._pc_max_points:
                points = points[: self._pc_max_points]

            # Save raw binary
            fname = f"{ts_ns}_{self._pc_seq}.bin"
            fpath = self._pc_data_dir / fname
            points.tofile(str(fpath))

            self._pc_buffer.append({
                "timestamp_ns": ts_ns,
                "sensor_id": "lidar",
                "frame_id": msg.header.frame_id,
                "seq": self._pc_seq,
                "width": msg.width,
                "height": msg.height,
                "num_points": len(points),
                "fields": fields,
                "pointcloud_path": f"sensors/pointcloud/{fname}",
            })
            self._pc_seq += 1

            if len(self._pc_buffer) >= self.batch_size:
                self._flush_pc()
        except Exception as e:
            self.get_logger().error(f"PointCloud error: {e}")

    def _flush_pc(self):
        if not self._pc_buffer:
            return
        if self._pc_writer is None:
            f = open(self._pc_file, "wb")
            self._pc_writer = ipc.new_stream(f, self._pc_schema)
            self._pc_file_handle = f
        batch = pa.RecordBatch.from_pylist(self._pc_buffer, schema=self._pc_schema)
        self._pc_writer.write_batch(batch)
        self._pc_buffer.clear()

    # ── Odometry callback ──
    def _on_odometry(self, msg: "Odometry"):
        try:
            ts_ns = msg.header.stamp.sec * 1_000_000_000 + msg.header.stamp.nanosec
            self._odom_buffer.append({
                "timestamp_ns": ts_ns,
                "sensor_id": "odom",
                "frame_id": msg.header.frame_id,
                "child_frame_id": msg.child_frame_id,
                "seq": self._odom_seq,
                "pos_x": msg.pose.pose.position.x,
                "pos_y": msg.pose.pose.position.y,
                "pos_z": msg.pose.pose.position.z,
                "quat_x": msg.pose.pose.orientation.x,
                "quat_y": msg.pose.pose.orientation.y,
                "quat_z": msg.pose.pose.orientation.z,
                "quat_w": msg.pose.pose.orientation.w,
                "lin_vel_x": msg.twist.twist.linear.x,
                "lin_vel_y": msg.twist.twist.linear.y,
                "lin_vel_z": msg.twist.twist.linear.z,
                "ang_vel_x": msg.twist.twist.angular.x,
                "ang_vel_y": msg.twist.twist.angular.y,
                "ang_vel_z": msg.twist.twist.angular.z,
            })
            self._odom_seq += 1

            if len(self._odom_buffer) >= self.batch_size:
                self._flush_odom()
        except Exception as e:
            self.get_logger().error(f"Odometry error: {e}")

    def _flush_odom(self):
        if not self._odom_buffer:
            return
        if self._odom_writer is None:
            f = open(self._odom_file, "wb")
            self._odom_writer = ipc.new_stream(f, self._odom_schema)
            self._odom_file_handle = f
        batch = pa.RecordBatch.from_pylist(self._odom_buffer, schema=self._odom_schema)
        self._odom_writer.write_batch(batch)
        self._odom_buffer.clear()

    def finalize(self):
        self._flush_pc()
        self._flush_odom()
        if self._pc_writer:
            self._pc_writer.close()
            self._pc_file_handle.close()
        if self._odom_writer:
            self._odom_writer.close()
            self._odom_file_handle.close()
        pc_count = self._pc_seq
        odom_count = self._odom_seq
        self.get_logger().info(
            f"Finalized: {pc_count} pointclouds, {odom_count} odometry msgs → {self.log_dir}"
        )


def main():
    parser = argparse.ArgumentParser(description="ROS2 sensor logger (PointCloud2 + Odometry)")
    parser.add_argument("--config", default="config/ros2.toml", help="ROS2 topics config")
    parser.add_argument("--output", required=True, help="Log session directory (e.g. logs/log_20250101_120000)")
    parser.add_argument("--batch-size", type=int, default=50)
    args = parser.parse_args()

    if not ROS2_AVAILABLE:
        print("ERROR: rclpy not available. Install ROS2 or run on the vehicle.", file=sys.stderr)
        sys.exit(1)

    config = parse_ros2_config(args.config)
    log_dir = Path(args.output)
    log_dir.mkdir(parents=True, exist_ok=True)

    # Write ROS2 topic metadata into session
    session_meta_path = log_dir / "session.json"
    meta = {}
    if session_meta_path.exists():
        with open(session_meta_path) as f:
            meta = json.load(f)
    meta["ros2_topics"] = config.get("topics", {})
    with open(session_meta_path, "w") as f:
        json.dump(meta, f, indent=2)

    rclpy.init()
    node = Ros2Logger(config, log_dir, args.batch_size)

    spin_thread = threading.Thread(target=rclpy.spin, args=(node,), daemon=True)
    spin_thread.start()

    print(f"ROS2 logger running → {log_dir}")
    print("Press Ctrl+C to stop.")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        node.finalize()
        node.destroy_node()
        rclpy.shutdown()


if __name__ == "__main__":
    main()
