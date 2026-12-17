"""Main dashboard — 6-camera grid + DINO toggle + recording start/stop."""
import argparse, subprocess, sys, time
from pathlib import Path
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QApplication, QComboBox, QGridLayout, QHBoxLayout,
    QLabel, QMainWindow, QPushButton, QVBoxLayout, QWidget)
from camera_panel import SLOT_NAMES, CameraPanel
from dino_panel import DINOPanel
from sensor_panel import SensorPanel
from transport import ControlClient

ROOT = Path(__file__).parent.parent

class DashboardWindow(QMainWindow):
    def __init__(self, endpoint_prefix="ipc:///tmp/cam", ctrl_endpoint="tcp://127.0.0.1:5555"):
        super().__init__()
        self.setWindowTitle("THAXI-BOARD")
        self.resize(1400, 900)
        self.endpoint_prefix = endpoint_prefix
        self.ctrl = ControlClient(ctrl_endpoint)
        self.selected_slot = None
        self.panels = {}
        self.dino_enabled = False
        self.logger_proc = None

        central = QWidget()
        central.setStyleSheet("background-color: #ffffff;")
        self.setStyleSheet("QMainWindow { background-color: #ffffff; }")
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)
        main_layout.setContentsMargins(24, 24, 24, 24)
        main_layout.setSpacing(16)

        grid = QGridLayout()
        grid.setSpacing(16)
        grid.setRowStretch(0, 1)
        grid.setRowStretch(1, 1)
        for c in range(3):
            grid.setColumnStretch(c, 1)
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
        self.sensor_panel = SensorPanel()
        bottom.addWidget(self.dino, stretch=2)
        bottom.addWidget(self.sensor_panel, stretch=2)
        # DINO disabled by default → show sensor panel instead
        self.dino.setVisible(self.dino_enabled)
        self.sensor_panel.setVisible(not self.dino_enabled)

        ctrl_widget = QWidget()
        ctrl_widget.setStyleSheet("background-color: #ffffff; border: 3px solid #111111; border-top: 14px solid #14402b;")
        cl = QVBoxLayout(ctrl_widget)
        cl.setContentsMargins(16, 16, 16, 16)
        t = QLabel("Controls")
        t.setStyleSheet("color: #111111; font-weight: 700; font-size: 14px; text-transform: uppercase; letter-spacing: 1px;")
        cl.addWidget(t)
        st = QLabel("Selected Camera")
        st.setStyleSheet("color: #555555; font-size: 11px; font-weight: 500;")
        cl.addWidget(st)
        self.sel_label = QLabel("(none)")
        self.sel_label.setStyleSheet("color: #111111; font-size: 12px; font-weight: 600;")
        cl.addWidget(self.sel_label)
        cl.addSpacing(8)

        self.dino_btn = QPushButton("Disable DINO Panel")
        self.dino_btn.setCheckable(True)
        self.dino_btn.setChecked(False)
        self.dino_btn.setStyleSheet(
            "QPushButton { background-color: #111111; color: #ffffff; padding: 10px 20px;"
            " border: none; border-radius: 0px; font-weight: 600; font-size: 12px;"
            " text-transform: uppercase; letter-spacing: 1px; }"
            "QPushButton:hover { background-color: #3a8a62; }"
            "QPushButton:!checked { background-color: #ffffff; color: #111111; border: 2px solid #111111; }"
            "QPushButton:!checked:hover { background-color: #cfe3d6; }")
        self.dino_btn.clicked.connect(self._on_dino_toggled)
        cl.addWidget(self.dino_btn)
        cl.addSpacing(4)

        self.rec_btn = QPushButton("● Start Recording")
        self.rec_btn.setCheckable(True)
        self.rec_btn.setStyleSheet(
            "QPushButton { background-color: #111111; color: #ffffff; padding: 10px 20px;"
            " border: none; border-radius: 0px; font-weight: 600; font-size: 12px;"
            " text-transform: uppercase; letter-spacing: 1px; }"
            "QPushButton:hover { background-color: #3a8a62; }"
            "QPushButton:checked { background-color: #14402b; color: #cfe3d6; }"
            "QPushButton:!checked { background-color: #ffffff; color: #111111; border: 2px solid #111111; }")
        self.rec_btn.clicked.connect(self._on_record_toggled)
        cl.addWidget(self.rec_btn)
        self.rec_status = QLabel("not recording")
        self.rec_status.setStyleSheet("color: #555555; font-size: 10px; font-weight: 500;")
        cl.addWidget(self.rec_status)
        cl.addStretch()
        bottom.addWidget(ctrl_widget, stretch=1)
        main_layout.addLayout(bottom, stretch=2)

        self.status_label = QLabel("Initializing...")
        self.status_label.setStyleSheet("color: #555555; font-size: 11px; font-weight: 500; padding: 4px;")
        self.statusBar().addWidget(self.status_label, stretch=1)

        self.bayer_combo = QComboBox()
        self.bayer_combo.addItems(["RG", "BG", "GB", "GR"])
        self.bayer_combo.setCurrentText("BG")
        self.bayer_combo.setStyleSheet("color: #111111; background-color: #ffffff; border: 2px solid #111111; border-radius: 0px; max-width: 60px;")
        self.bayer_combo.currentTextChanged.connect(self._on_bayer_changed)
        bl = QLabel("Bayer:")
        bl.setStyleSheet("color: #555555; font-size: 11px; font-weight: 500;")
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
        self.sensor_panel.setVisible(not checked)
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
            self.rec_status.setStyleSheet("color: #555555; font-size: 10px; font-weight: 500;")

    def _update_frames(self):
        for panel in self.panels.values():
            panel.update_frame()
        if self.dino_enabled and self.dino.isVisible():
            self.dino.update()
        if self.sensor_panel.isVisible():
            self.sensor_panel.update()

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
    from PySide6.QtGui import QPalette, QColor, QFont
    # Bauhaus theme matching samlei.io
    INK    = QColor(17, 17, 17)       # #111111
    PAPER  = QColor(255, 255, 255)    # #ffffff
    GREEN  = QColor(58, 138, 98)      # #3a8a62
    SAGE   = QColor(207, 227, 214)    # #cfe3d6
    FOREST = QColor(20, 64, 43)        # #14402b
    MUTED  = QColor(85, 85, 85)        # #555555
    RULE   = 4

    pal = QPalette()
    for role, c in [(QPalette.ColorRole.Window, PAPER),
                     (QPalette.ColorRole.WindowText, INK),
                     (QPalette.ColorRole.Base, PAPER),
                     (QPalette.ColorRole.Text, INK),
                     (QPalette.ColorRole.Button, PAPER),
                     (QPalette.ColorRole.ButtonText, INK),
                     (QPalette.ColorRole.Highlight, GREEN),
                     (QPalette.ColorRole.HighlightedText, PAPER),
                     (QPalette.ColorRole.PlaceholderText, MUTED)]:
        pal.setColor(role, c)
    app.setPalette(pal)
    app.setFont(QFont("Jost", 10))

    app.setStyleSheet(f"""
        QMainWindow {{ background-color: #ffffff; }}
        QWidget {{ background-color: #ffffff; color: #111111; font-family: 'Jost', sans-serif; }}
        QLabel {{ color: #555555; }}

        /* Section headers — uppercase bold like the site */
        QLabel[class="title"] {{ color: #111111; font-weight: 700; font-size: 16px;
            text-transform: uppercase; letter-spacing: 1px; }}

        QPushButton {{
            background-color: #111111;
            color: #ffffff;
            border: none;
            border-radius: 0px;
            padding: 10px 20px;
            font-weight: 600;
            font-size: 13px;
            text-transform: uppercase;
            letter-spacing: 1px;
        }}
        QPushButton:hover {{ background-color: #3a8a62; }}
        QPushButton:checked {{ background-color: #3a8a62; color: #ffffff; }}
        QPushButton:!checked {{ background-color: #ffffff; color: #111111;
            border: 2px solid #111111; }}
        QPushButton:!checked:hover {{ background-color: #cfe3d6; }}

        QComboBox {{
            background-color: #ffffff;
            color: #111111;
            border: 2px solid #111111;
            border-radius: 0px;
            padding: 4px 8px;
        }}

        QStatusBar {{
            background-color: #ffffff;
            color: #555555;
            border-top: {RULE}px solid #111111;
            font-size: 12px;
        }}
    """)

    win = DashboardWindow(args.endpoint_prefix, args.ctrl)
    win.show()
    sys.exit(app.exec())

if __name__ == "__main__":
    main()
