"""Sensor visualization panel — shows LiDAR bird's-eye view + odometry trajectory.
Replaces the DINO panel when DINO is disabled.
Subscribes to ZeroMQ sockets published by ros2_logger.py.
"""

import json
import struct
import time
from typing import Optional

import numpy as np
import zmq
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QImage, QPixmap, QPainter, QPen, QColor
from PySide6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget, QComboBox


class SensorPanel(QWidget):
    """Panel showing LiDAR BEV + odometry trajectory."""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._ctx = zmq.Context.instance()

        # LiDAR subscriber
        self._lidar_sock = self._ctx.socket(zmq.SUB)
        self._lidar_sock.connect("tcp://127.0.0.1:5556")
        self._lidar_sock.setsockopt(zmq.SUBSCRIBE, b"")
        self._lidar_sock.setsockopt(zmq.RCVHWM, 2)
        self._lidar_sock.setsockopt(zmq.CONFLATE, 1)

        # Odometry subscriber
        self._odom_sock = self._ctx.socket(zmq.SUB)
        self._odom_sock.connect("tcp://127.0.0.1:5557")
        self._odom_sock.setsockopt(zmq.SUBSCRIBE, b"")
        self._odom_sock.setsockopt(zmq.RCVHWM, 50)

        self._lidar_points: Optional[np.ndarray] = None  # Nx3 float32 (xyz)
        self._odom_trail: list[tuple[float, float]] = []  # (x, y) history
        self._odom_current = {"x": 0, "y": 0, "z": 0, "vx": 0, "vy": 0, "vz": 0}
        self._max_trail = 500
        self._viz_mode = "follow"  # follow | bev | front | odom
        self._last_redraw = 0.0  # throttle redraw to 10 Hz

        self._build_ui()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)

        header = QHBoxLayout()
        title = QLabel("SENSORS")
        title.setStyleSheet("color: #111111; font-weight: 700; font-size: 16px; text-transform: uppercase; letter-spacing: 1px;")
        header.addWidget(title)
        header.addStretch()

        self.mode_combo = QComboBox()
        self.mode_combo.addItems(["LiDAR Follow", "LiDAR BEV", "LiDAR Front", "Odometry"])
        self.mode_combo.setStyleSheet("color: #111111; background-color: #ffffff; border: 2px solid #111111; border-radius: 0px;")
        self.mode_combo.currentTextChanged.connect(self._on_mode_changed)
        header.addWidget(self.mode_combo)
        layout.addLayout(header)

        self.image_label = QLabel()
        self.image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image_label.setMinimumSize(320, 240)
        self.image_label.setStyleSheet("background-color: #ffffff; border: 4px solid #111111; border-radius: 0px; color: #555555;")
        self.image_label.setText("Waiting for sensor data...")
        layout.addWidget(self.image_label, stretch=1)

        self.info_label = QLabel("LiDAR: -- pts | Odom: --")
        self.info_label.setStyleSheet("color: #555555; font-size: 11px; font-weight: 500;")
        layout.addWidget(self.info_label)

    def _on_mode_changed(self, text):
        self._viz_mode = "follow" if "Follow" in text else ("bev" if "BEV" in text else ("front" if "Front" in text else "odom"))

    def update(self):
        """Poll latest sensor data and redraw at max 10 Hz to avoid bursting."""
        import time as _t
        now = _t.time()
        if now - self._last_redraw < 0.1:
            return
        self._last_redraw = now
        # Poll lidar
        try:
            while True:
                buf = self._lidar_sock.recv(flags=zmq.NOBLOCK)
                hlen = struct.unpack("<I", buf[:4])[0]
                meta = json.loads(buf[4:4 + hlen])
                raw = buf[4 + hlen:]
                n = meta.get("num_points", 0)
                fields = meta.get("fields", ["x", "y", "z"])
                arr = np.frombuffer(raw, dtype=np.float32)
                if arr.size >= n * len(fields) and n > 0:
                    pts = arr[:n * len(fields)].reshape(n, len(fields))
                    # Find x, y, z by field name (not position — fields may include intensity, ring, etc.)
                    def col(name):
                        return fields.index(name) if name in fields else 0
                    self._lidar_points = np.stack([
                        pts[:, col("x")], pts[:, col("y")], pts[:, col("z")]
                    ], axis=1).astype(np.float32)
        except zmq.Again:
            pass

        # Poll odometry
        try:
            while True:
                msg = self._odom_sock.recv_json(flags=zmq.NOBLOCK)
                self._odom_current = msg
                self._odom_trail.append((msg["x"], msg["y"]))
                if len(self._odom_trail) > self._max_trail:
                    self._odom_trail.pop(0)
        except zmq.Again:
            pass

        self._redraw()

    def _redraw(self):
        w = max(self.image_label.width(), 320)
        h = max(self.image_label.height(), 240)

        if self._viz_mode == "odom":
            self._draw_odometry(w, h)
        elif self._lidar_points is not None and len(self._lidar_points) > 0:
            if self._viz_mode == "follow":
                self._draw_lidar_follow(w, h)
            elif self._viz_mode == "bev":
                self._draw_lidar_bev(w, h)
            else:
                self._draw_lidar_front(w, h)
        else:
            self.image_label.setText("Waiting for LiDAR...")

        npts = len(self._lidar_points) if self._lidar_points is not None else 0
        o = self._odom_current
        lidar_status = f"{npts} pts" if npts > 0 else "NO DATA (check ROS2 topics / ROS_DOMAIN_ID)"
        odom_status = f"x={o['x']:.2f} y={o['y']:.2f}" if len(self._odom_trail) > 0 else "NO DATA"
        self.info_label.setText(f"LiDAR: {lidar_status} | Odom: {odom_status}")

    def _draw_lidar_follow(self, w: int, h: int):
        """Third-person follow camera: positioned behind and above the ego,
        pitched down, looking forward. Uses proper perspective projection."""
        pts = self._lidar_points
        if pts is None or len(pts) == 0:
            return
        img = np.full((h, w, 3), 255, dtype=np.uint8)
        x, y, z = pts[:, 0], pts[:, 1], pts[:, 2]  # lidar frame: x=fwd, y=left, z=up

        # Camera pose in lidar frame: behind ego, above ground, pitched down
        cam_x, cam_y, cam_z = 6.0, 0.0, 3.0   # 6m behind, 3m up
        pitch = np.radians(15)                     # looking down 15°

        # Translate to camera frame, then rotate 180° around Z (up) to align lidar x with vehicle forward
        dx, dy, dz = -(x - cam_x), -(y - cam_y), z - cam_z
        # Camera axes in world frame: forward=(cos p,0,-sin p), right=(0,-1,0), down=(-sin p,0,-cos p)
        cos_p, sin_p = np.cos(pitch), np.sin(pitch)
        z_cam =  cos_p * dx - sin_p * dz   # dot(d, forward_cam) — depth into scene
        x_cam = -dy                         # dot(d, right_cam) — right on screen
        y_cam = -sin_p * dx - cos_p * dz   # dot(d, down_cam) — down on screen

        # Perspective projection
        focal = (h / 2) / np.tan(np.radians(30))  # 60° vertical FOV
        valid = z_cam > 0.5  # in front of camera
        if not valid.any():
            self._show(img)
            return
        sx = (w / 2 + focal * x_cam[valid] / z_cam[valid]).astype(int)
        sy = (h / 2 + focal * y_cam[valid] / z_cam[valid]).astype(int)
        zv = z[valid]
        sx = np.clip(sx, 0, w - 1)
        sy = np.clip(sy, 0, h - 1)
        # Color by height
        z_norm = np.clip((zv + 2) / 4.0, 0, 1)
        colors = np.stack([z_norm * 255, (1 - z_norm) * 180 + 40, (1 - z_norm) * 255], axis=1).astype(np.uint8)
        img[sy, sx] = colors
        # Ego marker: project ego origin (0,0,0) through the same camera
        ex, ey, ez = -(0 - cam_x), -(0 - cam_y), 0 - cam_z
        ez_cam =  cos_p * ex - sin_p * ez
        ex_cam = -ey
        ey_cam = -sin_p * ex - cos_p * ez
        if ez_cam > 0.5:
            ecx = int(w / 2 + focal * ex_cam / ez_cam)
            ecy = int(h / 2 + focal * ey_cam / ez_cam)
            ecx = max(0, min(w - 1, ecx)); ecy = max(0, min(h - 1, ecy))
            img[max(0,ecy-6):ecy+6, max(0,ecx-10):ecx+10] = [17, 17, 17]
        self._show(img)

    def _draw_lidar_bev(self, w: int, h: int):
        """Bird's eye view: ROS convention x=forward (up on screen), y=left (left on screen)."""
        pts = self._lidar_points
        img = np.full((h, w, 3), 255, dtype=np.uint8)
        x, y, z = pts[:, 0], pts[:, 1], pts[:, 2]  # x=fwd, y=left, z=up
        rng = 30.0  # meters
        scale = min(w, h) / (2 * rng)
        cx, cy = w // 2, h // 2
        # Forward (x) → up (negative screen y); Left (y) → left (negative screen x)
        px = (cx - y * scale).astype(int)
        py = (cy - x * scale).astype(int)
        valid = (np.abs(x) <= rng) & (np.abs(y) <= rng)
        px, py, zv = px[valid], py[valid], z[valid]
        px = np.clip(px, 0, w - 1); py = np.clip(py, 0, h - 1)
        z_norm = np.clip((zv + 2) / 4.0, 0, 1)
        colors = np.stack([z_norm * 255, (1 - z_norm) * 180 + 40, (1 - z_norm) * 255], axis=1).astype(np.uint8)
        img[py, px] = colors
        # Ego marker at center, pointing up (forward)
        img[max(0,cy-6):cy+2, max(0,cx-3):cx+3] = [17, 17, 17]
        self._show(img)

    def _draw_lidar_front(self, w: int, h: int):
        """Front view: what the ego "sees" — y=left/right on screen (x axis), z=up (y axis). Only points ahead (x>0)."""
        pts = self._lidar_points
        img = np.full((h, w, 3), 255, dtype=np.uint8)
        x, y, z = pts[:, 0], pts[:, 1], pts[:, 2]
        rng = 30.0
        scale = min(w, h) / (2 * rng)
        cx, cy = w // 2, h // 2
        # Left (y>0) → screen left (px < cx); Up (z>0) → screen up (py < cy)
        px = (cx - y * scale).astype(int)
        py = (cy - z * scale).astype(int)
        valid = (x >= 0) & (x <= 60) & (np.abs(y) <= rng) & (np.abs(z) <= rng)
        px, py = px[valid], py[valid]
        px = np.clip(px, 0, w - 1); py = np.clip(py, 0, h - 1)
        # Color by distance (x): near=red, far=blue
        d = np.clip(x[valid] / 60.0, 0, 1)
        colors = np.stack([(1 - d) * 255, np.zeros_like(d), d * 255], axis=1).astype(np.uint8)
        img[py, px] = colors
        self._show(img)

    def _draw_odometry(self, w: int, h: int):
        """Trajectory plot: x forward, y left, trail of past positions."""
        img = np.full((h, w, 3), 255, dtype=np.uint8)
        if len(self._odom_trail) < 2:
            self._show(img)
            return
        trail = np.array(self._odom_trail)
        # Auto-scale to fit
        x_min, x_max = trail[:, 0].min(), trail[:, 0].max()
        y_min, y_max = trail[:, 1].min(), trail[:, 1].max()
        x_range = max(x_max - x_min, 1.0)
        y_range = max(y_max - y_min, 1.0)
        scale = min((w - 40) / x_range, (h - 40) / y_range)
        cx, cy = w // 2, h // 2
        px = ((trail[:, 0] - (x_min + x_max) / 2) * scale + cx).astype(int)
        py = ((trail[:, 1] - (y_min + y_max) / 2) * scale + cy).astype(int)
        px = np.clip(px, 0, w - 1)
        py = np.clip(py, 0, h - 1)
        # Draw trail
        for i in range(1, len(px)):
            cv2_line(img, (px[i-1], py[i-1]), (px[i], py[i]), (58, 138, 98), 2)
        # Current position marker
        img[max(0,py[-1]-5):py[-1]+5, max(0,px[-1]-5):px[-1]+5] = [17, 17, 17]
        self._show(img)

    def _show(self, img: np.ndarray):
        qimg = QImage(img.data, img.shape[1], img.shape[0],
                      img.strides[0], QImage.Format.Format_RGB888).copy()
        self.image_label.setPixmap(QPixmap.fromImage(qimg))


def cv2_line(img, p1, p2, color, thickness):
    """Draw line without cv2 (Bresenham)."""
    x1, y1 = p1
    x2, y2 = p2
    dx, dy = abs(x2 - x1), abs(y2 - y1)
    sx = 1 if x1 < x2 else -1
    sy = 1 if y1 < y2 else -1
    err = dx - dy
    while True:
        if 0 <= y1 < img.shape[0] and 0 <= x1 < img.shape[1]:
            img[y1, x1] = color
        if x1 == x2 and y1 == y2:
            break
        e2 = 2 * err
        if e2 > -dy:
            err -= dy
            x1 += sx
        if e2 < dx:
            err += dx
            y1 += sy
