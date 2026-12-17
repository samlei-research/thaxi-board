"""ROS2 sensor logger — subscribes to PointCloud2 and Odometry topics and logs
in the official 123D (py123d) Arrow IPC format.

Output layout per session:
    log_<UTC>/
      lidar.arrow          # timestamp_us + data (binary point cloud blob)
      ego_state_se3.arrow  # timestamp_us + pose_se3 [x,y,z,qw,qx,qy,qz] + dyn_state
      sync.arrow           # cross-modal timestamp alignment (lidar, ego)
      session.json

Requires rclpy (ROS2 Humble). If ROS2 is not available, exits with an error.
ROS_DOMAIN_ID defaults to 123.

Usage:
    python ros2_logger.py --config config/ros2.toml --output logs/log_<UTC>/
"""

import argparse
import json
import sys
import threading
import time
from pathlib import Path
from typing import Optional

import numpy as np
import pyarrow as pa
import pyarrow.ipc as ipc
import zmq

# ── Optional ROS2 import ──
try:
    import rclpy
    from rclpy.node import Node
    from sensor_msgs.msg import PointCloud2, PointField
    from nav_msgs.msg import Odometry
    from rclpy.qos import QoSProfile, QoSReliabilityPolicy, QoSDurabilityPolicy
    ROS2_AVAILABLE = True
except ImportError:
    ROS2_AVAILABLE = False
    rclpy = None
    Node = object


def parse_ros2_config(path: str) -> dict:
    try:
        try:
            import tomllib
        except ImportError:
            import tomli as tomllib
    except ImportError:
        import tomli as tomllib
    with open(path, "rb") as f:
        return tomllib.load(f)


# ── 123D official schemas ──

# lidar.arrow: one row per scan, binary blob in `data`
LIDAR_SCHEMA = pa.schema([
    pa.field("timestamp_us", pa.int64()),
    pa.field("data", pa.binary()),
], metadata={
    b"sensor": b"lidar",
    b"codec": b"raw_f32",          # raw float32 NxD point array
    b"frame_id": b"lidar",
})

# ego_state_se3.arrow: pose_se3 = [x,y,z, qw,qx,qy,qz], dyn_state = [vx,vy,vz, wx,wy,wz]
EGO_STATE_SCHEMA = pa.schema([
    pa.field("timestamp_us", pa.int64()),
    pa.field("pose_se3", pa.list_(pa.float64(), 7)),   # x,y,z, qw,qx,qy,qz
    pa.field("dyn_state", pa.list_(pa.float64(), 6)),   # vx,vy,vz, wx,wy,wz
], metadata={
    b"frame": b"global",
    b"convention": b"ISO8855",   # x fwd, y left, z up
})

# sync.arrow: cross-modal alignment
SYNC_SCHEMA = pa.schema([
    pa.field("modality", pa.string()),
    pa.field("timestamp_us", pa.int64()),
])


# ── PointCloud2 → raw float32 NxD binary ──

def pointcloud2_to_raw_bytes(msg) -> tuple[bytes, int, list[str]]:
    """Convert PointCloud2 to raw little-endian float32 bytes (NxD) + point count + field names."""
    fields = [f.name for f in msg.fields]
    dtype_list = []
    for f in msg.fields:
        dt = np.dtype({
            PointField.INT8: np.int8, PointField.UINT8: np.uint8,
            PointField.INT16: np.int16, PointField.UINT16: np.uint16,
            PointField.INT32: np.int32, PointField.UINT32: np.uint32,
            PointField.FLOAT32: np.float32, PointField.FLOAT64: np.float64,
        }[f.datatype])
        dtype_list.append((f.name, dt, f.count))
    dt = np.dtype(dtype_list)
    arr = np.frombuffer(msg.data, dtype=dt)
    n = arr.shape[0]
    # Convert all fields to float32 (flatten each field — count>1 means packed array)
    points = np.zeros((n, len(fields)), dtype=np.float32)
    for i, f in enumerate(msg.fields):
        col = arr[f.name]
        if f.count > 1:
            col = col.reshape(n, f.count).mean(axis=1)  # average packed fields
        else:
            col = col.reshape(n)
        points[:, i] = col.astype(np.float32)
    return points.tobytes(), n, fields


class Ros2Logger(Node if ROS2_AVAILABLE else object):
    """ROS2 node logging PointCloud2 + Odometry in 123D format."""

    def __init__(self, config: dict, log_dir: Path, batch_size: int = 50):
        if not ROS2_AVAILABLE:
            raise RuntimeError("rclpy not available — ROS2 not installed")
        super().__init__("thaxi_ros2_logger")

        self.log_dir = log_dir
        self.batch_size = batch_size

        # Writers
        self._lidar_buf: list[dict] = []
        self._lidar_writer: Optional[ipc.RecordBatchStreamWriter] = None
        self._lidar_file = log_dir / "lidar.arrow"

        self._ego_buf: list[dict] = []
        self._ego_writer: Optional[ipc.RecordBatchStreamWriter] = None
        self._ego_file = log_dir / "ego_state_se3.arrow"

        self._sync_buf: list[dict] = []
        self._sync_writer: Optional[ipc.RecordBatchStreamWriter] = None
        self._sync_file = log_dir / "sync.arrow"

        # ZeroMQ PUB for dashboard visualization (dashboard subscribes to these)
        self._zmq_ctx = zmq.Context.instance()
        self._lidar_pub = self._zmq_ctx.socket(zmq.PUB)
        self._lidar_pub.setsockopt(zmq.SNDHWM, 2)
        self._lidar_pub.bind("tcp://127.0.0.1:5556")
        self._pc_count = 0
        self._odom_count = 0
        self._odom_pub = self._zmq_ctx.socket(zmq.PUB)
        self._odom_pub.setsockopt(zmq.SNDHWM, 10)
        self._odom_pub.bind("tcp://127.0.0.1:5557")

        topics = config.get("topics", {})

        # PointCloud
        pc_cfg = topics.get("pointcloud", {})
        self._pc_enabled = pc_cfg.get("enabled", False)
        self._pc_topic = pc_cfg.get("topic", "/lidar/points")
        # Use SYSTEM_DEFAULT QoS — compatible with both RELIABLE and BEST_EFFORT publishers
        from rclpy.qos import qos_profile_sensor_data
        if self._pc_enabled:
            self.create_subscription(PointCloud2, self._pc_topic, self._on_pointcloud, qos_profile_sensor_data)
            self.get_logger().info(f"Subscribed PointCloud2: {self._pc_topic}")

        # Odometry → ego_state_se3
        odom_cfg = topics.get("odometry", {})
        self._odom_enabled = odom_cfg.get("enabled", False)
        self._odom_topic = odom_cfg.get("topic", "/odom")
        if self._odom_enabled:
            self.create_subscription(Odometry, self._odom_topic, self._on_odometry, 10)
            self.get_logger().info(f"Subscribed Odometry: {self._odom_topic}")

    # ── PointCloud callback → lidar.arrow ──
    def _on_pointcloud(self, msg: "PointCloud2"):
        try:
            ts_us = (msg.header.stamp.sec * 1_000_000) + (msg.header.stamp.nanosec // 1000)
            raw_bytes, num_points, _fields = pointcloud2_to_raw_bytes(msg)
            self._lidar_buf.append({
                "timestamp_us": ts_us,
                "data": raw_bytes,
            })
            self._pc_count += 1
            self._sync_buf.append({"modality": "lidar", "timestamp_us": ts_us})
            # Publish to dashboard: [4-byte header][JSON meta][raw f32 NxD]
            meta = {"timestamp_us": ts_us, "num_points": num_points,
                    "fields": _fields, "frame_id": msg.header.frame_id}
            import struct as _struct, json as _json
            hdr = _json.dumps(meta).encode()
            try:
                self._lidar_pub.send(_struct.pack("<I", len(hdr)) + hdr + raw_bytes, zmq.DONTWAIT)
            except zmq.Again:
                pass
            if len(self._lidar_buf) >= self.batch_size:
                self._flush_lidar()
            if len(self._sync_buf) >= self.batch_size * 2:
                self._flush_sync()
        except Exception as e:
            self.get_logger().error(f"PointCloud error: {e}")

    def _flush_lidar(self):
        if not self._lidar_buf:
            return
        if self._lidar_writer is None:
            f = open(self._lidar_file, "wb")
            self._lidar_writer = ipc.new_stream(f, LIDAR_SCHEMA)
            self._lidar_fh = f
        batch = pa.RecordBatch.from_pylist(self._lidar_buf, schema=LIDAR_SCHEMA)
        self._lidar_writer.write_batch(batch)
        self._lidar_buf.clear()

    # ── Odometry callback → ego_state_se3.arrow ──
    def _on_odometry(self, msg: "Odometry"):
        try:
            ts_us = (msg.header.stamp.sec * 1_000_000) + (msg.header.stamp.nanosec // 1000)
            p = msg.pose.pose.position
            q = msg.pose.pose.orientation
            lin = msg.twist.twist.linear
            ang = msg.twist.twist.angular
            self._ego_buf.append({
                "timestamp_us": ts_us,
                "pose_se3": [p.x, p.y, p.z, q.w, q.x, q.y, q.z],   # x,y,z, qw,qx,qy,qz
                "dyn_state": [lin.x, lin.y, lin.z, ang.x, ang.y, ang.z],
            })
            self._odom_count += 1
            self._sync_buf.append({"modality": "ego", "timestamp_us": ts_us})
            # Publish to dashboard
            odom_msg = {"timestamp_us": ts_us,
                        "x": p.x, "y": p.y, "z": p.z,
                        "qw": q.w, "qx": q.x, "qy": q.y, "qz": q.z,
                        "vx": lin.x, "vy": lin.y, "vz": lin.z}
            try:
                self._odom_pub.send_json(odom_msg, zmq.DONTWAIT)
            except zmq.Again:
                pass
            if len(self._ego_buf) >= self.batch_size:
                self._flush_ego()
            if len(self._sync_buf) >= self.batch_size * 2:
                self._flush_sync()
        except Exception as e:
            self.get_logger().error(f"Odometry error: {e}")

    def _flush_ego(self):
        if not self._ego_buf:
            return
        if self._ego_writer is None:
            f = open(self._ego_file, "wb")
            self._ego_writer = ipc.new_stream(f, EGO_STATE_SCHEMA)
            self._ego_fh = f
        batch = pa.RecordBatch.from_pylist(self._ego_buf, schema=EGO_STATE_SCHEMA)
        self._ego_writer.write_batch(batch)
        self._ego_buf.clear()

    def _flush_sync(self):
        if not self._sync_buf:
            return
        if self._sync_writer is None:
            f = open(self._sync_file, "wb")
            self._sync_writer = ipc.new_stream(f, SYNC_SCHEMA)
            self._sync_fh = f
        batch = pa.RecordBatch.from_pylist(self._sync_buf, schema=SYNC_SCHEMA)
        self._sync_writer.write_batch(batch)
        self._sync_buf.clear()

    def finalize(self):
        self._lidar_pub.close(0)
        self._odom_pub.close(0)
        self._flush_lidar()
        self._flush_ego()
        self._flush_sync()
        for w, fh in [(self._lidar_writer, getattr(self, '_lidar_fh', None)),
                       (self._ego_writer, getattr(self, '_ego_fh', None)),
                       (self._sync_writer, getattr(self, '_sync_fh', None))]:
            if w:
                w.close()
            if fh:
                fh.close()
        self.get_logger().info(f"Finalized 123D log → {self.log_dir}")


def main():
    parser = argparse.ArgumentParser(description="ROS2 sensor logger (123D format)")
    parser.add_argument("--config", default="config/ros2.toml")
    parser.add_argument("--output", required=True, help="Log session directory")
    parser.add_argument("--batch-size", type=int, default=50)
    args = parser.parse_args()

    if not ROS2_AVAILABLE:
        print("ERROR: rclpy not available. Install ROS2 or run on the vehicle.", file=sys.stderr)
        sys.exit(1)

    config = parse_ros2_config(args.config)
    log_dir = Path(args.output)
    log_dir.mkdir(parents=True, exist_ok=True)

    # Merge into session.json
    session_meta = log_dir / "session.json"
    meta = {}
    if session_meta.exists():
        with open(session_meta) as f:
            meta = json.load(f)
    meta["ros2_topics"] = config.get("topics", {})
    meta["format"] = "123D Arrow IPC (py123d compatible)"
    with open(session_meta, "w") as f:
        json.dump(meta, f, indent=2)

    import os
    os.environ.setdefault("ROS_DOMAIN_ID", "123")
    print(f"ROS_DOMAIN_ID={os.environ['ROS_DOMAIN_ID']} (ROS2 Humble)")
    rclpy.init()
    node = Ros2Logger(config, log_dir, args.batch_size)
    threading.Thread(target=rclpy.spin, args=(node,), daemon=True).start()

    print(f"ROS2 logger (123D) running → {log_dir}")
    try:
        while True:
            time.sleep(5)
            print(f"ROS2 rx: {node._pc_count} pointclouds, {node._odom_count} odom msgs", flush=True)
    except KeyboardInterrupt:
        pass
    finally:
        node.finalize()
        node.destroy_node()
        rclpy.shutdown()


if __name__ == "__main__":
    main()
