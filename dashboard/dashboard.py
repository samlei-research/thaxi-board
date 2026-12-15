"""Main dashboard — 6-camera grid + DINO toggle + recording start/stop."""
import argparse, subprocess, sys, time
from pathlib import Path
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QApplication, QComboBox, QGridLayout, QHBoxLayout,
    QLabel, QMainWindow, QPushButton, QVBoxLayout, QWidget)
from camera_panel import SLOT_NAMES, CameraPanel
from dino_panel import DINOPanel
from transport import ControlClient

ROOT = Path(__file__).parent.parent

class DashboardWindow(QMainWindow):
    def __init__(self, endpoint_prefix="ipc:///tmp/cam", ctrl_endpoint="tcp://127.0.0.1:5555"):
        super().__init__()
        self.setWindowTitle("thaxi-board")
        self.resize(1400, 900)
        self.endpoint_prefix = endpoint_prefix
        self.ctrl = ControlClient(ctrl_endpoint)
        self.selected_slot = None
        self.panels = {}
        self.dino_enabled = True
        self.logger_proc = None

        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)
        main_layout.setContentsMargins(8, 8, 8, 8)
        main_layout.setSpacing(8)

        grid = QGridLayout()
        grid.setSpacing(8)
        for i, slot in enumerate(SLOT_NAMES):
            panel = CameraPanel(slot)
            panel.clicked.connect(self._on_camera_selected)
            panel.start(endpoint_prefix)
            self.panels[slot] = panel
            row, col = divmod(i, 3)
            grid.addWidget(panel, row, col)
        main_layout.addLayout(grid, stretch=3)

        bottom = QHBoxLayout()
        self.dino = DINOPanel()
        bottom.addWidget(self.dino, stretch=2)

        ctrl_widget = QWidget()
        cl = QVBoxLayout(ctrl_widget)
        cl.setContentsMargins(8, 8, 8, 8)
        t = QLabel("Controls")
        t.setStyleSheet("color: #2196f3; font-weight: bold; font-size: 13px;")
        cl.addWidget(t)
        st = QLabel("Selected Camera")
        st.setStyleSheet("color: #888; font-size: 11px;")
        cl.addWidget(st)
        self.sel_label = QLabel("(none)")
        self.sel_label.setStyleSheet("color: #ccc; font-size: 12px;")
        cl.addWidget(self.sel_label)
        cl.addSpacing(8)

        self.dino_btn = QPushButton("Disable DINO Panel")
        self.dino_btn.setCheckable(True)
        self.dino_btn.setChecked(True)
        self.dino_btn.setStyleSheet(
            "QPushButton { background-color: #1a1a2e; color: #4caf50; padding: 8px;"
            " border: 1px solid #333; border-radius: 4px; font-weight: bold; }"
            "QPushButton:!checked { color: #888; }")
        self.dino_btn.clicked.connect(self._on_dino_toggled)
        cl.addWidget(self.dino_btn)
        cl.addSpacing(4)

        self.rec_btn = QPushButton("● Start Recording")
        self.rec_btn.setCheckable(True)
        self.rec_btn.setStyleSheet(
            "QPushButton { background-color: #1a1a2e; color: #ccc; padding: 8px;"
            " border: 1px solid #333; border-radius: 4px; font-weight: bold; }"
            "QPushButton:checked { background-color: #4a1a1a; color: #f44336; }")
        self.rec_btn.clicked.connect(self._on_record_toggled)
        cl.addWidget(self.rec_btn)
        self.rec_status = QLabel("not recording")
        self.rec_status.setStyleSheet("color: #666; font-size: 10px;")
        cl.addWidget(self.rec_status)
        cl.addStretch()
        bottom.addWidget(ctrl_widget, stretch=1)
        main_layout.addLayout(bottom, stretch=2)

        self.status_label = QLabel("Initializing...")
        self.status_label.setStyleSheet("color: #888; font-size: 11px; padding: 4px;")
        self.statusBar().addWidget(self.status_label, stretch=1)

        self.bayer_combo = QComboBox()
        self.bayer_combo.addItems(["RG", "BG", "GB", "GR"])
        self.bayer_combo.setCurrentText("RG")
        self.bayer_combo.setStyleSheet("color: #ccc; background-color: #1a1a2e; max-width: 60px;")
        self.bayer_combo.currentTextChanged.connect(self._on_bayer_changed)
        bl = QLabel("Bayer:")
        bl.setStyleSheet("color: #888; font-size: 11px;")
        self.statusBar().addPermanentWidget(bl)
        self.statusBar().addPermanentWidget(self.bayer_combo)

        self._frame_timer = QTimer()
        self._frame_timer.timeout.connect(self._update_frames)
        self._frame_timer.start(33)
        self._stats_timer = QTimer()
        self._stats_timer.timeout.connect(self._update_stats)
        self._stats_timer.start(1000)

    def _on_bayer_changed(self, pattern):
        for p in self.panels.values():
            p.bayer_pattern = pattern

    def _on_camera_selected(self, slot):
        for s, p in self.panels.items():
            p.set_selected(s == slot)
        self.selected_slot = slot
        self.sel_label.setText(slot)
        if self.dino_enabled:
            self.dino.set_camera(slot, self.endpoint_prefix)

    def _on_dino_toggled(self, checked):
        self.dino_enabled = checked
        self.dino_btn.setText("Enable DINO Panel" if not checked else "Disable DINO Panel")
        self.dino.setVisible(checked)
        if not checked:
            self.dino.set_camera(None, self.endpoint_prefix)
        elif self.selected_slot:
            self.dino.set_camera(self.selected_slot, self.endpoint_prefix)

    def _on_record_toggled(self, checked):
        if checked:
            active = [s for s, p in self.panels.items() if p.online] or ["front_mid"]
            cmd = [sys.executable, str(ROOT / "logger" / "logger.py"),
                   "--output", str(ROOT / "logs"), "--slots", *active, "--batch-size", "30"]
            self.logger_proc = subprocess.Popen(cmd, cwd=ROOT,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.rec_btn.setText("■ Stop Recording")
            self.rec_status.setText(f"recording {len(active)} cam(s) -> logs/")
            self.rec_status.setStyleSheet("color: #f44336; font-size: 10px;")
        else:
            if self.logger_proc:
                self.logger_proc.terminate()
                try: self.logger_proc.wait(timeout=10)
                except subprocess.TimeoutExpired: self.logger_proc.kill()
                self.logger_proc = None
            self.rec_btn.setText("● Start Recording")
            self.rec_status.setText("not recording")
            self.rec_status.setStyleSheet("color: #666; font-size: 10px;")

    def _update_frames(self):
        for panel in self.panels.values():
            panel.update_frame()
        if self.dino_enabled and self.dino.isVisible():
            self.dino.update()

    def _update_stats(self):
        try:
            stats = self.ctrl.stats()
            online = sum(1 for s in stats if s.get("online"))
            total_fps = sum(s.get("fps", 0) for s in stats)
            dropped = sum(s.get("frames_dropped", 0) for s in stats)
            ptp_locked = sum(1 for s in stats if s.get("ptp_status") == "locked")
            ptp_total = sum(1 for s in stats if s.get("ptp_status") and s.get("ptp_status") != "disabled")
            if ptp_total:
                ptp_color = "#4caf50" if ptp_locked == ptp_total else "#f44336"
                ptp_txt = f" | PTP: {ptp_locked}/{ptp_total} locked"
            else:
                ptp_txt = ""
            rec = " ● REC" if self.logger_proc and self.logger_proc.poll() is None else ""
            self.status_label.setText(
                f"Acq: {online} cameras online | total {total_fps:.1f} FPS | "
                f"dropped: {dropped}{ptp_txt} | selected: {self.selected_slot or 'none'}{rec}")
            # Push per-camera PTP status to panels
            for s in stats:
                panel = self.panels.get(s.get("slot"))
                if panel:
                    panel.set_ptp_status(s.get("ptp_status", ""))
        except Exception as e:
            self.status_label.setText(f"Control API error: {e}")

    def closeEvent(self, event):
        if self.logger_proc and self.logger_proc.poll() is None:
            self.logger_proc.terminate()
            try: self.logger_proc.wait(timeout=5)
            except subprocess.TimeoutExpired: self.logger_proc.kill()
        for panel in self.panels.values():
            panel.stop()
        self.ctrl.close()
        event.accept()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--endpoint-prefix", default="ipc:///tmp/cam")
    parser.add_argument("--ctrl", default="tcp://127.0.0.1:5555")
    args = parser.parse_args()
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    from PySide6.QtGui import QPalette, QColor
    pal = QPalette()
    for role, c in [(QPalette.ColorRole.Window, QColor(15,15,26)),
                     (QPalette.ColorRole.WindowText, QColor(200,200,200)),
                     (QPalette.ColorRole.Base, QColor(26,26,46)),
                     (QPalette.ColorRole.Text, QColor(200,200,200)),
                     (QPalette.ColorRole.Button, QColor(26,26,46)),
                     (QPalette.ColorRole.ButtonText, QColor(200,200,200)),
                     (QPalette.ColorRole.Highlight, QColor(33,150,243)),
                     (QPalette.ColorRole.HighlightedText, QColor(255,255,255))]:
        pal.setColor(role, c)
    app.setPalette(pal)
    win = DashboardWindow(args.endpoint_prefix, args.ctrl)
    win.show()
    sys.exit(app.exec())

if __name__ == "__main__":
    main()
