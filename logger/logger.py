"""123D logger — records camera streams into KESAI py123d Arrow IPC format.

Usage:
    python logger.py --output logs/ --slots front_left front_mid front_right \
        [--endpoint-prefix ipc:///tmp/cam] [--batch-size 200] [--max-size-gb 10]

Each session creates a log_<UTC>/ directory containing:
  - Arrow IPC files with camera event dataframes (timestamp, slot, frame_path, etc.)
  - JPEG image files referenced by relative path from the Arrow index
"""

import argparse
import json
import os
import struct
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import cv2
import numpy as np
import pyarrow as pa
import pyarrow.ipc as ipc
import zmq

# Add dashboard to path for transport
sys.path.insert(0, str(Path(__file__).parent.parent / "dashboard"))
from transport import Frame, FrameMeta, parse_wire, debayer  # noqa: E402
from calibration import load_for_slot  # noqa: E402

SLOT_NAMES = [
    "front_left", "front_mid", "front_right",
    "rear_left", "rear_mid", "rear_right",
]


class CameraLogger:
    """Logs one camera's frames to 123D format."""

    def __init__(
        self,
        slot: str,
        log_dir: Path,
        endpoint_prefix: str = "ipc:///tmp/cam",
        batch_size: int = 200,
    ):
        self.slot = slot
        self.log_dir = log_dir
        self.batch_size = batch_size
        self.image_dir = log_dir / "sensors" / f"cam_{slot}"
        self.image_dir.mkdir(parents=True, exist_ok=True)

        # ZeroMQ subscriber
        self.ctx = zmq.Context.instance()
        self.sock = self.ctx.socket(zmq.SUB)
        self.sock.connect(f"{endpoint_prefix}/{slot}")
        self.sock.setsockopt(zmq.SUBSCRIBE, b"")
        self.sock.setsockopt(zmq.RCVHWM, 2)
        self.sock.setsockopt(zmq.CONFLATE, 1)

        # Buffer for batching
        self._buffer: list[dict] = []
        self._total_frames = 0
        self._total_bytes = 0

        # Calibration for undistortion (network-ready output)
        sys.path.insert(0, str(Path(__file__).parent.parent / "dashboard"))
        from calibration import slot_resolution_from_config
        tw, th = slot_resolution_from_config(slot)
        self.calib = load_for_slot(slot, target_w=tw, target_h=th)
        self.undistort_enabled = self.calib is not None
        if self.calib:
            self.calib.precompute_remap()

        # Arrow IPC writer — one file per flush
        self._ipc_file = log_dir / f"camera_{slot}.arrow"
        self._writer: Optional[ipc.RecordBatchStreamWriter] = None
        self._schema = self._build_schema()

    def _build_schema(self) -> pa.Schema:
        """Arrow schema for camera events, following 123D conventions."""
        return pa.schema([
            pa.field("timestamp_ns", pa.uint64()),
            pa.field("camera_id", pa.string()),
            pa.field("serial", pa.string()),
            pa.field("frame_path", pa.string()),
            pa.field("exposure_us", pa.float64()),
            pa.field("gain_db", pa.float64()),
            pa.field("roi_x", pa.uint32()),
            pa.field("roi_y", pa.uint32()),
            pa.field("roi_width", pa.uint32()),
            pa.field("roi_height", pa.uint32()),
            pa.field("pixfmt", pa.string()),
            pa.field("seq", pa.uint64()),
        ])

    def _ensure_writer(self):
        if self._writer is None:
            f = open(self._ipc_file, "wb")
            self._writer = ipc.new_stream(f, self._schema)
            self._file_handle = f

    def poll(self) -> int:
        """Poll for frames, buffer them, flush when batch is full. Returns frames processed."""
        count = 0
        try:
            while True:
                buf = self.sock.recv(flags=zmq.NOBLOCK)
                frame = parse_wire(buf)
                self._buffer_frame(frame)
                count += 1
                if len(self._buffer) >= self.batch_size:
                    self._flush()
        except zmq.Again:
            pass
        return count

    def _buffer_frame(self, frame: Frame):
        """Convert frame to JPEG and buffer the event record."""
        w, h = frame.meta.roi[2], frame.meta.roi[3]
        # Decode raw to image
        if frame.meta.pixfmt.startswith("Bayer"):
            raw = np.frombuffer(frame.data, dtype=np.uint8).reshape(h, w)
            pattern = frame.meta.pixfmt.replace("Bayer", "").replace("8", "") if frame.meta.pixfmt != "BayerBG8" else "BG"
            rgb = debayer(raw, pattern)
            img = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
        elif frame.meta.pixfmt == "Mono8":
            raw = np.frombuffer(frame.data, dtype=np.uint8).reshape(h, w)
            img = cv2.cvtColor(raw, cv2.COLOR_GRAY2BGR)
        elif frame.meta.pixfmt == "BGR8":
            # Already BGR — cv2.imwrite expects BGR, no conversion needed
            img = np.frombuffer(frame.data, dtype=np.uint8).reshape(h, w, 3)
        elif frame.meta.pixfmt in ("YUV422_8_UYVY", "YUV422_8"):
            yuv = np.frombuffer(frame.data, dtype=np.uint8).reshape(h, w, 2)
            img = cv2.cvtColor(yuv, cv2.COLOR_YUV2BGR_UYVY)
        elif frame.meta.pixfmt == "RGB8":
            rgb = np.frombuffer(frame.data, dtype=np.uint8).reshape(h, w, 3)
            img = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
        else:
            img = np.frombuffer(frame.data, dtype=np.uint8).reshape(h, w, 3)

        # Undistort for network-ready output
        if self.undistort_enabled and self.calib:
            rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
            rgb = self.calib.undistort_fast(rgb)
            img = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)

        # Write JPEG
        fname = f"{frame.meta.wallclock_ns}_{frame.meta.seq}.jpg"
        fpath = self.image_dir / fname
        rel_path = f"sensors/cam_{self.slot}/{fname}"
        cv2.imwrite(str(fpath), img, [cv2.IMWRITE_JPEG_QUALITY, 90])
        self._total_bytes += fpath.stat().st_size

        self._buffer.append({
            "timestamp_ns": frame.meta.wallclock_ns,
            "camera_id": self.slot,
            "serial": frame.meta.serial,
            "frame_path": rel_path,
            "exposure_us": frame.meta.exposure_us,
            "gain_db": frame.meta.gain_db,
            "roi_x": frame.meta.roi[0],
            "roi_y": frame.meta.roi[1],
            "roi_width": frame.meta.roi[2],
            "roi_height": frame.meta.roi[3],
            "pixfmt": frame.meta.pixfmt,
            "seq": frame.meta.seq,
        })
        self._total_frames += 1

    def _flush(self):
        """Write buffered records as an Arrow record batch."""
        if not self._buffer:
            return
        self._ensure_writer()
        batch = pa.RecordBatch.from_pylist(self._buffer, schema=self._schema)
        self._writer.write_batch(batch)
        self._buffer.clear()

    def finalize(self):
        """Flush remaining buffer and close writer."""
        self._flush()
        if self._writer:
            self._writer.close()
            self._file_handle.close()
            self._writer = None
        self.sock.close(0)

    def stats(self) -> dict:
        return {
            "slot": self.slot,
            "frames": self._total_frames,
            "bytes": self._total_bytes,
            "buffered": len(self._buffer),
        }


class LoggerSession:
    """Manages a logging session across multiple cameras."""

    def __init__(
        self,
        output_dir: str,
        slots: list[str],
        endpoint_prefix: str = "ipc:///tmp/cam",
        batch_size: int = 200,
        max_size_gb: float = 10.0,
    ):
        utc = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        self.log_dir = Path(output_dir) / f"log_{utc}"
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.max_size_bytes = int(max_size_gb * 1e9)
        self.loggers: dict[str, CameraLogger] = {}

        for slot in slots:
            self.loggers[slot] = CameraLogger(
                slot, self.log_dir, endpoint_prefix, batch_size
            )

        # Write session metadata
        meta = {
            "session_start_utc": utc,
            "slots": slots,
            "endpoint_prefix": endpoint_prefix,
            "format": "123D Arrow IPC",
        }
        with open(self.log_dir / "session.json", "w") as f:
            json.dump(meta, f, indent=2)

        print(f"Logging session: {self.log_dir}")

    def run(self):
        """Main loop: poll all cameras, flush, check size."""
        import signal

        def _signal_handler(signum, frame):
            print("\nReceived stop signal, finalizing...")
            self.finalize()
            sys.exit(0)

        signal.signal(signal.SIGINT, _signal_handler)
        signal.signal(signal.SIGTERM, _signal_handler)

        print("Logger running. Press Ctrl+C to stop.")
        try:
            while True:
                total_bytes = 0
                for logger in self.loggers.values():
                    logger.poll()
                    s = logger.stats()
                    total_bytes += s["bytes"]
                    if s["frames"] > 0 and s["frames"] % 200 == 0:
                        print(f"  {s['slot']}: {s['frames']} frames, "
                              f"{s['bytes']/1e6:.1f} MB")

                if total_bytes > self.max_size_bytes:
                    print(f"Session size limit reached ({total_bytes/1e9:.1f} GB), rotating...")
                    break

                time.sleep(0.01)  # 10ms poll interval
        except KeyboardInterrupt:
            pass
        finally:
            self.finalize()

    def finalize(self):
        for logger in self.loggers.values():
            logger.finalize()
            s = logger.stats()
            print(f"  {s['slot']}: {s['frames']} frames, {s['bytes']/1e6:.1f} MB written")
        print(f"Session saved to: {self.log_dir}")


def verify_log(log_dir: Path) -> bool:
    """Read back a 123D log and verify integrity."""
    log_dir = Path(log_dir)
    arrow_files = list(log_dir.glob("camera_*.arrow"))
    if not arrow_files:
        print(f"ERROR: no Arrow files in {log_dir}")
        return False

    total_frames = 0
    for af in arrow_files:
        try:
            with open(af, "rb") as f:
                reader = ipc.open_stream(f)
                slot = af.stem.replace("camera_", "")
                prev_ts = 0
                count = 0
                for batch in reader:
                    ts = batch.column("timestamp_ns").to_pylist()
                    for t in ts:
                        if t < prev_ts:
                            print(f"ERROR: non-monotonic timestamp in {slot}")
                            return False
                        prev_ts = t
                        count += 1
                    # Verify frame files exist
                    paths = batch.column("frame_path").to_pylist()
                    for p in paths:
                        fp = log_dir / p
                        if not fp.exists():
                            print(f"ERROR: missing frame file {fp}")
                            return False
                total_frames += count
                print(f"  {slot}: {count} frames verified, timestamps monotonic, files exist")
        except Exception as e:
            print(f"  {af.name}: read error (may be truncated): {e}")
            continue

    print(f"OK: {total_frames} total frames verified in {log_dir}")
    return True


def main():
    parser = argparse.ArgumentParser(description="123D camera logger")
    parser.add_argument("--output", default="logs", help="Output directory for logs")
    parser.add_argument("--slots", nargs="+", default=SLOT_NAMES[:3],
                        help="Camera slots to log")
    parser.add_argument("--endpoint-prefix", default="ipc:///tmp/cam")
    parser.add_argument("--batch-size", type=int, default=200)
    parser.add_argument("--max-size-gb", type=float, default=10.0)
    parser.add_argument("--verify", help="Verify an existing log directory and exit")
    args = parser.parse_args()

    if args.verify:
        ok = verify_log(args.verify)
        sys.exit(0 if ok else 1)

    session = LoggerSession(
        args.output, args.slots, args.endpoint_prefix,
        args.batch_size, args.max_size_gb,
    )
    session.run()


if __name__ == "__main__":
    main()
