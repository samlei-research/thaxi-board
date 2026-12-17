"""Camera panel widget — displays one camera's live feed + status."""

import time
from typing import Optional

import numpy as np
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget,
)

from transport import Frame, FrameSubscriber
from calibration import load_for_slot, slot_resolution_from_config

SLOT_NAMES = [
    "front_left", "front_mid", "front_right",
    "rear_left", "rear_mid", "rear_right",
]


class CameraPanel(QFrame):
    """A single camera display panel with status overlay."""

    clicked = Signal(str)  # emits slot name when clicked

    def __init__(self, slot: str, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.slot = slot
        self.selected = False
        self.online = False
        self.fps = 0.0
        self.latency_ms = 0.0
        self.exposure_us = 0.0
        self.gain_db = 0.0
        self._frame_count = 0
        self._fps_window_start = time.time()
        self._last_frame_time: float = 0.0
        self._sub: Optional[FrameSubscriber] = None
        self.bayer_pattern: str = "BG"  # BG is standard; RG, GB, GR if colors look wrong
        self.ptp_status: str = ""  # updated from control API stats
        tw, th = slot_resolution_from_config(slot)
        self.calib = load_for_slot(slot, target_w=tw, target_h=th)
        self.undistort_enabled = self.calib is not None
        if self.calib:
            self.calib.precompute_remap()

        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setMinimumSize(320, 240)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet(
            "CameraPanel { background-color: #ffffff; border: 3px solid #111111; border-top: 14px solid #3a8a62; border-radius: 0px; }"
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)

        # Image display — expands to fill available space, aspect ratio preserved by pixmap
        self.image_label = QLabel()
        self.image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image_label.setScaledContents(False)
        self.image_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.image_label.setStyleSheet("background-color: #ffffff; border: 4px solid #111111; border-radius: 0px;")
        self.image_label.setText("OFFLINE")
        self.image_label.setStyleSheet(
            "background-color: #ffffff; color: #555555; border: 4px solid #111111; border-radius: 0px; "
            "font-size: 13px;"
        )
        layout.addWidget(self.image_label, stretch=1)

        # Status bar
        status_layout = QHBoxLayout()
        self.name_label = QLabel(slot)
        self.name_label.setStyleSheet("color: #111111; font-weight: 700; font-size: 13px; text-transform: uppercase; letter-spacing: 1px;")
        self.status_label = QLabel("offline")
        self.status_label.setStyleSheet("color: #555555; font-size: 11px; font-weight: 500;")
        self.fps_label = QLabel("0 FPS")
        self.fps_label.setStyleSheet("color: #555555; font-size: 11px; font-weight: 500;")
        self.ptp_label = QLabel("")
        self.ptp_label.setStyleSheet("color: #555555; font-size: 10px; font-weight: 500; font-weight: bold;")
        status_layout.addWidget(self.name_label)
        status_layout.addWidget(self.ptp_label)
        status_layout.addWidget(self.status_label, stretch=1)
        status_layout.addWidget(self.fps_label)
        layout.addLayout(status_layout)

        # Exposure/gain readout
        self.params_label = QLabel("")
        self.params_label.setStyleSheet("color: #555555; font-size: 10px; font-weight: 500;")
        layout.addWidget(self.params_label)

        self._update_style()

    def start(self, endpoint_prefix: str = "ipc:///tmp/cam"):
        """Start subscribing to this camera's frame stream."""
        self._sub = FrameSubscriber(self.slot, endpoint_prefix)

    def stop(self):
        if self._sub:
            self._sub.close()
            self._sub = None

    def update_frame(self):
        """Poll for latest frame and update display. Called by timer."""
        if not self._sub:
            return
        frame = self._sub.poll()
        if frame is None:
            # Check if we've gone stale (> 1s without frames)
            if self.online and (time.time() - self._last_frame_time) > 1.0:
                self.online = False
                self._set_offline()
            return

        now = time.time()
        if not self.online:
            self.online = True
            self._set_online()

        self._last_frame_time = now
        self.latency_ms = (now - frame.meta.wallclock_ns / 1e9) * 1000.0
        self.exposure_us = frame.meta.exposure_us
        self.gain_db = frame.meta.gain_db

        # FPS calculation (rolling 1s window)
        self._frame_count += 1
        elapsed = now - self._fps_window_start
        if elapsed >= 1.0:
            self.fps = self._frame_count / elapsed
            self._frame_count = 0
            self._fps_window_start = now
            self.fps_label.setText(f"{self.fps:.1f} FPS")

        # Convert to QPixmap — use fast downscaled debayer to avoid lag
        img = frame.as_image_fast(max_w=0, bayer_pattern=self.bayer_pattern)  # max_w=0 = full res for BGR8
        if self.undistort_enabled and self.calib:
            img = self.calib.undistort_fast(img)
        self._display_image(img)

        ptp_txt = f" PTP:{self.ptp_status}" if self.ptp_status else ""
        self.params_label.setText(
            f"exp={self.exposure_us/1000:.1f}ms gain={self.gain_db:.1f}dB "
            f"lat={self.latency_ms:.0f}ms{ptp_txt}"
        )

    def _display_image(self, img: np.ndarray):
        """Scale image to fit panel, preserving aspect ratio. Resizes panel to match image AR."""
        h, w = img.shape[:2]
        import cv2
        # Resize the panel to match the image aspect ratio (within grid cell constraints)
        # Fixed minimum size — grid stays uniform
        self.setMinimumSize(320, 240)

        # Downscale for display if large
        max_w = self.image_label.width()
        max_h = self.image_label.height()
        if max_w < 10 or max_h < 10:
            max_w, max_h = 320, 240
        scale = min(max_w / w, max_h / h)
        if scale < 1.0:
            new_w, new_h = int(w * scale), int(h * scale)
            img = cv2.resize(img, (new_w, new_h), interpolation=cv2.INTER_LINEAR)
        # Keep aspect ratio in the pixmap
        self.image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        if img.dtype != np.uint8:
            img = (img * 255).astype(np.uint8) if img.max() <= 1.0 else img.astype(np.uint8)
        if len(img.shape) == 2:
            img = np.stack([img] * 3, axis=-1)

        qimg = QImage(
            img.data, img.shape[1], img.shape[0],
            img.strides[0], QImage.Format.Format_RGB888,
        ).copy()
        pix = QPixmap.fromImage(qimg)
        label_w = max(self.image_label.width(), 100)
        label_h = max(self.image_label.height(), 100)
        pix = pix.scaled(label_w, label_h, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        self.image_label.setPixmap(pix)

    def set_ptp_status(self, status: str):
        """Update the PTP sync indicator. Called from dashboard stats timer."""
        self.ptp_status = status
        if status == "locked":
            self.ptp_label.setText("PTP ✓")
            self.ptp_label.setStyleSheet("color: #3a8a62; font-size: 11px; font-weight: 700; text-transform: uppercase;")
        elif status == "timeout":
            self.ptp_label.setText("PTP ✗")
            self.ptp_label.setStyleSheet("color: #111111; background-color: #cfe3d6; font-size: 11px; font-weight: 700; text-transform: uppercase; padding: 1px 6px;")
        elif status == "waiting":
            self.ptp_label.setText("PTP …")
            self.ptp_label.setStyleSheet("color: #14402b; font-size: 11px; font-weight: 700; text-transform: uppercase;")
        elif status == "disabled":
            self.ptp_label.setText("")
        else:
            self.ptp_label.setText(f"PTP:{status}" if status else "")
            self.ptp_label.setStyleSheet("color: #555555; font-size: 10px; font-weight: 500; font-weight: bold;")

    def set_selected(self, selected: bool):
        self.selected = selected
        self._update_style()

    def _set_online(self):
        self.status_label.setText("online")
        self.status_label.setStyleSheet("color: #3a8a62; font-size: 11px; font-weight: 700; text-transform: uppercase;")
        self._update_style()

    def _set_offline(self):
        self.online = False
        self.fps = 0.0
        self.fps_label.setText("0 FPS")
        self.status_label.setText("offline")
        self.status_label.setStyleSheet("color: #555555; font-size: 11px; font-weight: 500;")
        self.image_label.setText("OFFLINE")
        self.image_label.setStyleSheet(
            "background-color: #1a1a2e; color: #555; border-radius: 4px; "
            "font-size: 14px; font-weight: bold;"
        )
        self._update_style()

    def _update_style(self):
        if self.selected:
            self.setStyleSheet(
                "CameraPanel { background-color: #cfe3d6; border: 3px solid #111111; border-top: 14px solid #14402b; border-radius: 0px; }"
            )
        else:
            self.setStyleSheet(
                "CameraPanel { background-color: #ffffff; border: 3px solid #111111; border-top: 14px solid #3a8a62; border-radius: 0px; }"
            )

    def mousePressEvent(self, event):
        self.clicked.emit(self.slot)
        super().mousePressEvent(event)
