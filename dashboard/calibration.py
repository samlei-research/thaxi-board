"""Camera calibration — loads ROS-style YAML intrinsics and undistorts images.

Intrinsics in the YAML are at the NATIVE calibration resolution (e.g. 2448x2048).
At runtime, K is scaled on-the-fly to match the actual frame size (binning/ROI).
"""

from pathlib import Path
from typing import Optional

import numpy as np


class CameraCalibration:
    def __init__(self, name: str, width: int, height: int,
                 K: np.ndarray, dist: np.ndarray,
                 R: Optional[np.ndarray] = None, P: Optional[np.ndarray] = None):
        self.name = name
        self.native_w = width   # native calibration resolution — NEVER mutated
        self.native_h = height
        self.K = K              # 3x3 intrinsics at native resolution
        self.dist = dist        # plumb_bob: k1,k2,p1,p2,k3
        self.R = R if R is not None else np.eye(3)
        self.P = P
        self._map_x: Optional[np.ndarray] = None
        self._map_y: Optional[np.ndarray] = None
        self._map_size = (0, 0)

    @classmethod
    def load(cls, path: str) -> "CameraCalibration":
        import yaml
        with open(path) as f:
            data = yaml.safe_load(f)
        K = np.array(data["camera_matrix"]["data"], dtype=np.float64).reshape(3, 3)
        dist = np.array(data["distortion_coefficients"]["data"], dtype=np.float64)
        R = np.array(data["rectification_matrix"]["data"], dtype=np.float64).reshape(3, 3)
        P = np.array(data["projection_matrix"]["data"], dtype=np.float64).reshape(3, 4)
        return cls(name=data.get("camera_name", Path(path).stem),
                   width=data["image_width"], height=data["image_height"],
                   K=K, dist=dist, R=R, P=P)

    def _scaled_K(self, w: int, h: int) -> np.ndarray:
        """Scale intrinsic matrix from native calibration res to (w, h)."""
        sx = w / self.native_w
        sy = h / self.native_h
        K = self.K.copy()
        K[0, 0] *= sx; K[1, 1] *= sy; K[0, 2] *= sx; K[1, 2] *= sy
        return K

    def _build_remap(self, w: int, h: int):
        import cv2
        K = self._scaled_K(w, h)
        self._map_x, self._map_y = cv2.initUndistortRectifyMap(
            K, self.dist, self.R, K, (w, h), cv2.CV_32FC1)  # both K at output res
        self._map_size = (w, h)

    def precompute_remap(self):
        """Precompute remap at native resolution (will be rebuilt if frame size differs)."""
        self._build_remap(self.native_w, self.native_h)

    def undistort(self, img: np.ndarray) -> np.ndarray:
        """Full-quality undistort at the image's own resolution."""
        import cv2
        h, w = img.shape[:2]
        K = self._scaled_K(w, h)
        return cv2.undistort(img, K, self.dist, None, K)  # K at image res

    def undistort_fast(self, img: np.ndarray) -> np.ndarray:
        """Fast undistort via cv2.remap. Remap is always built for the actual frame size."""
        import cv2
        h, w = img.shape[:2]
        if self._map_x is None or self._map_size != (w, h):
            self._build_remap(w, h)
        return cv2.remap(img, self._map_x, self._map_y, cv2.INTER_LINEAR)

    def scaled_to(self, target_w: int, target_h: int) -> "CameraCalibration":
        """No-op — scaling is handled automatically per-frame. Kept for API compat."""
        return self


def slot_resolution_from_config(slot: str, config_path: str = "config/cameras.toml") -> tuple[int, int]:
    """Read effective resolution for a slot from cameras.toml (accounts for binning)."""
    try:
        import tomllib
    except ImportError:
        import tomli as tomllib
    try:
        with open(config_path, "rb") as f:
            cfg = tomllib.load(f)
        for s in cfg.get("slots", []):
            if s.get("name") == slot:
                w = int(s.get("width", 0))
                h = int(s.get("height", 0))
                bh = int(s.get("binning_h", 1))
                bv = int(s.get("binning_v", 1))
                if w > 0 and bh > 1: w //= bh
                if h > 0 and bv > 1: h //= bv
                return w, h
    except Exception:
        pass
    return 0, 0


def load_for_slot(slot: str, calib_dir: str = "config/calibration",
                  target_w: int = 0, target_h: int = 0) -> Optional[CameraCalibration]:
    """Load calibration YAML for a slot. target_w/h are informational only."""
    mapping = {
        "front_mid": "camera_front",
        "front_left": "camera_front_side_left",
        "front_right": "camera_front_side_right",
        "rear_left": "camera_rear_side_left",
        "rear_mid": "camera_rear",
        "rear_right": "camera_rear_side_right",
    }
    name = mapping.get(slot, slot)
    path = Path(calib_dir) / f"{name}.yaml"
    if not path.exists():
        path = Path(calib_dir) / f"{slot}.yaml"
    if not path.exists():
        return None
    return CameraCalibration.load(str(path))
