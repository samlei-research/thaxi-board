"""Benchmark the 123D logger: sim mode, 3 cameras @ 10 FPS, measure throughput."""
import subprocess, sys, time, os, signal, json
from pathlib import Path

ROOT = Path(__file__).parent.parent
LOG_DIR = ROOT / "logs" / "bench_123d"
subprocess.run(["rm", "-rf", str(LOG_DIR)], check=False)
os.makedirs("/tmp/cam", exist_ok=True)

# Start acq sim
acq = subprocess.Popen(
    [str(ROOT / "acq/target/release/acq"), "--sim", "--sim-cameras", "3",
     "--config", str(ROOT / "config/cameras.toml")],
    cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
)
time.sleep(3)

# Start logger with small batch for frequent flushes
logger = subprocess.Popen(
    [sys.executable, str(ROOT / "logger/logger.py"),
     "--output", str(LOG_DIR),
     "--slots", "front_left", "front_mid", "front_right",
     "--batch-size", "30", "--max-size-gb", "10"],
    cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
)

print("Recording for 30 seconds (3 cameras @ 10 FPS = 30 fps total)...")
time.sleep(30)

# Stop
logger.send_signal(signal.SIGINT)
try:
    logger.wait(timeout=15)
except subprocess.TimeoutExpired:
    logger.kill()
acq.terminate()
try:
    acq.wait(timeout=5)
except subprocess.TimeoutExpired:
    acq.kill()

# Measure results
log_dirs = sorted(LOG_DIR.glob("log_*"))
if not log_dirs:
    print("FAIL: no log dir")
    sys.exit(1)

latest = log_dirs[-1]
import pyarrow.ipc as ipc
total_frames = 0
total_arrow_bytes = 0
total_jpg_bytes = 0
total_jpgs = 0
for af in latest.glob("camera_*.arrow"):
    total_arrow_bytes += af.stat().st_size
    with open(af, "rb") as f:
        reader = ipc.open_stream(f)
        for batch in reader:
            total_frames += batch.num_rows
jpgs = list(latest.glob("sensors/**/*.jpg"))
total_jpgs = len(jpgs)
total_jpg_bytes = sum(f.stat().st_size for f in jpgs)

elapsed = 30
print(f"\n=== 123D Logger Benchmark (30s, 3 cameras @ 10 FPS) ===")
print(f"Frames recorded:  {total_frames} (expected ~900)")
print(f"Capture rate:     {total_frames/elapsed:.1f} fps total")
print(f"Arrow IPC size:   {total_arrow_bytes/1e6:.2f} MB")
print(f"JPEG files:       {total_jpgs} ({total_jpg_bytes/1e6:.2f} MB)")
print(f"Total disk:       {(total_arrow_bytes+total_jpg_bytes)/1e6:.2f} MB")
print(f"Write rate:       {(total_arrow_bytes+total_jpg_bytes)/elapsed/1e6:.2f} MB/s")
print(f"Per-frame JPEG:   {total_jpg_bytes/max(total_jpgs,1)/1024:.0f} KB avg")
print(f"Overhead ratio:   {total_arrow_bytes/max(total_jpg_bytes,1)*100:.2f}% (Arrow/JPEG)")

# Extrapolate to 6 cameras
print(f"\n=== Extrapolation to 6 cameras @ 10 FPS ===")
print(f"Expected rate:    {total_frames/elapsed*2:.0f} fps total")
print(f"Expected write:   {(total_arrow_bytes+total_jpg_bytes)/elapsed*2/1e6:.1f} MB/s")
print(f"Per hour:         {(total_arrow_bytes+total_jpg_bytes)/elapsed*3600/1e9:.1f} GB/h")
print(f"Per 10 GB session: ~{(10*1e9)/((total_arrow_bytes+total_jpg_bytes)/elapsed*2):.0f}s")
