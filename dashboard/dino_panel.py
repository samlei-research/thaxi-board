"""DINO feature panel — computes and visualizes DINOv2 patch features for one camera."""

import time
from typing import Optional

import numpy as np
import torch
import torch.nn.functional as F
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QComboBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget,
)

from transport import Frame, FrameSubscriber


class DINOPanel(QWidget):
    """Panel that runs DINOv2 on the selected camera's frames and shows PCA viz."""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.slot: Optional[str] = None
        self._sub: Optional[FrameSubscriber] = None
        self._model = None
        self._device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
        self._feat_fps = 0.0
        self._frame_count = 0
        self._fps_window_start = time.time()
        self._pca_components: Optional[torch.Tensor] = None
        self._viz_mode = "pca"

        self._build_ui()
        self._load_model()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)

        # Header
        header = QHBoxLayout()
        title = QLabel("DINO Feature Panel")
        title.setStyleSheet("color: #111111; font-weight: 700; font-size: 16px; text-transform: uppercase; letter-spacing: 1px;")
        header.addWidget(title)
        header.addStretch()

        self.viz_combo = QComboBox()
        self.viz_combo.addItems(["PCA Features", "Similarity Map"])
        self.viz_combo.currentTextChanged.connect(self._on_viz_changed)
        self.viz_combo.setStyleSheet("color: #111111; background-color: #ffffff; border: 2px solid #111111; border-radius: 0px;")
        header.addWidget(self.viz_combo)
        layout.addLayout(header)

        # Image display (PCA overlay)
        self.image_label = QLabel()
        self.image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image_label.setMinimumSize(320, 240)
        self.image_label.setStyleSheet("background-color: #ffffff; border: 4px solid #111111; border-radius: 0px; color: #555555;")
        self.image_label.setText("Select a camera to start DINO")
        layout.addWidget(self.image_label, stretch=1)

        # Info bar
        info = QHBoxLayout()
        self.info_label = QLabel("Model: loading...")
        self.info_label.setStyleSheet("color: #555555; font-size: 11px; font-weight: 500;")
        info.addWidget(self.info_label)
        info.addStretch()
        self.fps_label = QLabel("0 feat FPS")
        self.fps_label.setStyleSheet("color: #555555; font-size: 11px; font-weight: 500;")
        info.addWidget(self.fps_label)
        layout.addLayout(info)

    def _load_model(self):
        """Load DINOv2-small model."""
        try:
            self._model = torch.hub.load(
                "facebookresearch/dinov2", "dinov2_vits14", pretrained=True
            )
            self._model = self._model.to(self._device).eval()
            self.info_label.setText(
                f"Model: dinov2_vits14 | device: {self._device} | "
                f"patch: 14x14"
            )
        except Exception as e:
            self.info_label.setText(f"Model load failed: {e}")
            # Fallback: use timm
            try:
                import timm
                self._model = timm.create_model(
                    "vit_small_patch14_dinov2.lvd142m", pretrained=True
                )
                self._model = self._model.to(self._device).eval()
                self.info_label.setText(f"Model: timm dinov2_vits14 | device: {self._device}")
            except Exception as e2:
                self.info_label.setText(f"All model loads failed: {e} / {e2}")

    def _on_viz_changed(self, text: str):
        self._viz_mode = "pca" if "PCA" in text else "similarity"

    def set_camera(self, slot: Optional[str], endpoint_prefix: str = "ipc:///tmp/cam"):
        """Switch to a different camera slot."""
        if self._sub:
            self._sub.close()
            self._sub = None
        self.slot = slot
        if slot:
            self._sub = FrameSubscriber(slot, endpoint_prefix)
            self.image_label.setText(f"DINO on {slot}...")
        else:
            self.image_label.setText("Select a camera to start DINO")

    def update(self):
        """Poll latest frame, run DINO, update visualization. Called by timer."""
        if not self._sub or not self._model:
            return
        frame = self._sub.poll()
        if frame is None:
            return

        now = time.time()
        self._frame_count += 1
        elapsed = now - self._fps_window_start
        if elapsed >= 1.0:
            self._feat_fps = self._frame_count / elapsed
            self._frame_count = 0
            self._fps_window_start = now
            self.fps_label.setText(f"{self._feat_fps:.1f} feat FPS")

        img = frame.as_image_fast(max_w=392, bayer_pattern="RG")  # DINO input size
        self._process_frame(img)

    def _process_frame(self, img: np.ndarray):
        """Run DINO on the frame and produce visualization."""
        import cv2

        h, w = img.shape[:2]
        # Downscale to 392px short side for speed
        short = min(h, w)
        scale = 392 / short
        new_h, new_w = int(h * scale), int(w * scale)
        # DINOv2 expects multiples of 14
        new_h = (new_h // 14) * 14
        new_w = (new_w // 14) * 14
        img_small = cv2.resize(img, (new_w, new_h), interpolation=cv2.INTER_LINEAR)

        # Preprocess
        tensor = torch.from_numpy(img_small).permute(2, 0, 1).float() / 255.0
        tensor = tensor.unsqueeze(0).to(self._device)
        # ImageNet normalization
        mean = torch.tensor([0.485, 0.456, 0.406], device=self._device).view(1, 3, 1, 1)
        std = torch.tensor([0.229, 0.224, 0.225], device=self._device).view(1, 3, 1, 1)
        tensor = (tensor - mean) / std

        with torch.inference_mode():
            features = self._model.forward_features(tensor)
            # features: [1, 1+N, D] — first token is CLS, rest are patch tokens
            if isinstance(features, dict):
                patch_feats = features["x_norm_patchtokens"]  # [1, N, D]
            else:
                patch_feats = features[:, 1:, :]  # remove CLS token

            patch_feats = patch_feats.squeeze(0)  # [N, D]
            gh = new_h // 14
            gw = new_w // 14
            feat_map = patch_feats.reshape(gh, gw, -1)  # [gh, gw, D]

            if self._viz_mode == "pca":
                viz = self._pca_visualize(feat_map)
            else:
                viz = self._similarity_visualize(feat_map)

        # Resize viz to display size and overlay on original
        viz_resized = cv2.resize(viz, (w, h), interpolation=cv2.INTER_LINEAR)
        if self._viz_mode == "pca":
            # Overlay PCA on grayscale version of image
            gray = cv2.cvtColor(img, cv2.COLOR_RGB2GRAY)
            gray3 = cv2.cvtColor(gray, cv2.COLOR_GRAY2RGB)
            display = cv2.addWeighted(gray3, 0.3, viz_resized, 0.7, 0)
        else:
            display = viz_resized

        self._show_image(display)

    def _pca_visualize(self, feat_map: torch.Tensor) -> np.ndarray:
        """PCA of patch features → false-color RGB map."""
        fm = feat_map.reshape(-1, feat_map.shape[-1]).cpu().float()  # [N, D]
        # Center
        fm = fm - fm.mean(dim=0, keepdim=True)
        # SVD for PCA
        _, _, v = torch.linalg.svd(fm, full_matrices=False)
        comps = v[:3]  # [3, D]
        # Project
        pca = fm @ comps.T  # [N, 3]
        pca = pca.reshape(feat_map.shape[0], feat_map.shape[1], 3)
        # Normalize to 0-255
        pca_min = pca.min()
        pca_max = pca.max()
        if pca_max - pca_min > 1e-6:
            pca = (pca - pca_min) / (pca_max - pca_min)
        else:
            pca = torch.zeros_like(pca)
        return (pca.numpy() * 255).astype(np.uint8)

    def _similarity_visualize(self, feat_map: torch.Tensor) -> np.ndarray:
        """Cosine similarity of center patch to all others."""
        gh, gw, d = feat_map.shape
        fm = feat_map.reshape(-1, d).cpu().float()
        fm_norm = F.normalize(fm, dim=-1)
        # Center patch
        center = fm_norm[gh * gw // 2]
        sim = (fm_norm @ center).reshape(gh, gw)
        sim = (sim - sim.min()) / (sim.max() - sim.min() + 1e-6)
        sim_np = (sim.numpy() * 255).astype(np.uint8)
        # Apply colormap
        import cv2
        return cv2.applyColorMap(sim_np, cv2.COLORMAP_JET)

    def _show_image(self, img: np.ndarray):
        """Display numpy image in the label."""
        max_w = max(self.image_label.width(), 320)
        max_h = max(self.image_label.height(), 240)
        h, w = img.shape[:2]
        scale = min(max_w / w, max_h / h)
        if scale < 1.0:
            import cv2
            img = cv2.resize(img, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_LINEAR)

        if img.dtype != np.uint8:
            img = img.astype(np.uint8)
        if len(img.shape) == 2:
            img = np.stack([img] * 3, axis=-1)

        qimg = QImage(
            img.data, img.shape[1], img.shape[0],
            img.strides[0], QImage.Format.Format_RGB888,
        ).copy()
        self.image_label.setPixmap(QPixmap.fromImage(qimg))
