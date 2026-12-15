#!/usr/bin/env python3
"""Standalone end-to-end test: starts acq (sim), runs logger for N frames, verifies.

Usage: python3 tests/e2e_test.py [--frames 100] [--duration 30]
"""

import argparse
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "dashboard"))
sys.path.insert(0, str(ROOT / "logger"))

from logger import verify_log  # noqa: E402


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--frames", type=int, default=60, help="Target frames per camera")
    parser.add_argument("--duration", type=int, default=20, help="Max seconds to run")
    args = parser.parse_args()

    log_dir = ROOT / "logs" / "e2e_auto"
    subprocess.run(["rm", "-rf", str(log_dir)], check=False)
    os.makedirs("/tmp/cam", exist_ok=True)

    # Start acq
    print("Starting acq (sim mode)...")
    acq = subprocess.Popen(
        [str(ROOT / "acq/target/release/acq"), "--sim", "--sim-cameras", "3",
         "--config", str(ROOT / "config/cameras.toml")],
        cwd=ROOT,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    time.sleep(3)  # Let it bind sockets

    # Start logger with small batch
    print(f"Starting logger (target {args.frames} frames/cam)...")
    logger = subprocess.Popen(
        [sys.executable, str(ROOT / "logger/logger.py"),
         "--output", str(log_dir),
         "--slots", "front_left", "front_mid", "front_right",
         "--batch-size", "10", "--max-size-gb", "1"],
        cwd=ROOT,
    )

    # Wait for enough frames or timeout
    start = time.time()
    while time.time() - start < args.duration:
        time.sleep(1)
        # Check arrow file sizes as proxy for progress
        arrow_files = list(log_dir.glob("log_*/camera_*.arrow"))
        if arrow_files:
            sizes = [f.stat().st_size for f in arrow_files]
            if all(s > 5000 for s in sizes):  # rough threshold
                break

    # Graceful stop: SIGINT to logger, then SIGTERM to acq
    print("Stopping logger...")
    logger.send_signal(signal.SIGINT)
    try:
        logger.wait(timeout=10)
    except subprocess.TimeoutExpired:
        logger.kill()

    print("Stopping acq...")
    acq.terminate()
    try:
        acq.wait(timeout=5)
    except subprocess.TimeoutExpired:
        acq.kill()

    # Verify
    log_dirs = sorted(log_dir.glob("log_*"))
    if not log_dirs:
        print("FAIL: no log directory created")
        sys.exit(1)

    latest = log_dirs[-1]
    print(f"\nVerifying {latest}...")
    ok = verify_log(latest)
    
    # Count frames
    import pyarrow.ipc as ipc
    total = 0
    for af in latest.glob("camera_*.arrow"):
        try:
            with open(af, "rb") as f:
                reader = ipc.open_stream(f)
                for batch in reader:
                    total += batch.num_rows
        except Exception:
            pass
    
    jpgs = len(list(latest.glob("sensors/**/*.jpg")))
    print(f"\nTotal frames in Arrow: {total}, JPEG files: {jpgs}")
    
    if ok and total > 0 and jpgs > 0:
        print("\n=== E2E TEST PASSED ===")
        sys.exit(0)
    else:
        print("\n=== E2E TEST FAILED ===")
        sys.exit(1)


if __name__ == "__main__":
    main()
