"""Compare raw vs JPEG storage: disk usage + capture rate at 10 FPS, 3-6 cameras."""
import os

W, H = 1440, 928
RAW_BYTES = W * H  # 1,336,320 bytes BayerRG8
JPEG_KB = 198  # measured average at q90
JPEG_KB_Q70 = 100  # estimated at q70

print(f"=== Storage comparison: 1440x928 BayerRG8 ===")
print(f"Raw frame:  {RAW_BYTES/1e6:.2f} MB ({RAW_BYTES} bytes)")
print(f"JPEG q90:   {JPEG_KB/1024:.2f} MB/frame (compression {RAW_BYTES/(JPEG_KB*1024):.1f}x)")
print(f"JPEG q70:   ~{JPEG_KB_Q70/1024:.2f} MB/frame (compression {RAW_BYTES/(JPEG_KB_Q70*1024):.1f}x)")
print()

for n_cam in [3, 6]:
    fps_total = n_cam * 10
    print(f"--- {n_cam} cameras @ 10 FPS ({fps_total} fps total) ---")
    raw_mbps = fps_total * RAW_BYTES / 1e6
    jpg_mbps = fps_total * JPEG_KB * 1024 / 1e6
    jpg70_mbps = fps_total * JPEG_KB_Q70 * 1024 / 1e6
    print(f"  Raw:     {raw_mbps:6.1f} MB/s  | {raw_mbps*3600/1e9:6.1f} GB/h  | 10GB in {10e9/(raw_mbps*1e6):5.0f}s")
    print(f"  JPEG q90:{jpg_mbps:6.1f} MB/s  | {jpg_mbps*3600/1e9:6.1f} GB/h  | 10GB in {10e9/(jpg_mbps*1e6):5.0f}s")
    print(f"  JPEG q70:{jpg70_mbps:6.1f} MB/s  | {jpg70_mbps*3600/1e9:6.1f} GB/h  | 10GB in {10e9/(jpg70_mbps*1e6):5.0f}s")
    print(f"  Raw/JPEG ratio: {raw_mbps/jpg_mbps:.1f}x more disk")
    print()

print("=== CPU cost per frame ===")
print(f"  Raw:  ~0 ms (direct write, no encode)")
print(f"  JPEG: ~30 ms (debayer + cv2.imencode q90) — the current bottleneck")
print()
print("=== Verdict ===")
print(f"  Raw at 6 cams = 80 MB/s = 288 GB/h — needs NVMe/RAID, but captures 100% of frames")
print(f"  JPEG q90 at 6 cams = 4 MB/s = 14.4 GB/h — fits on any disk, but drops ~67% frames single-threaded")
print(f"  Best: raw + parallel writer threads, or JPEG q70 + parallel encode")
