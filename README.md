# thaxi-board Pipeline

A lightweight, portable Linux pipeline for 3 thaxi-board GigE Vision cameras with:
- Rust acquisition service (Aravis + sim mode)
- PySide6 real-time dashboard (6 camera slots)
- DINOv2 feature visualization panel
- 123D (KESAI py123d) Arrow IPC logger

## Architecture

```
[thaxi-board (GigE Vision)] --Aravis--> [Rust acq service]
        per-camera thread, ring buffer
        --> ZeroMQ PUB (ipc:///tmp/cam/{slot}) --> Dashboard (PySide6, 6 slots)
                                                 --> DINO panel (PyTorch, PCA/similarity)
                                                 --> 123D logger (Arrow IPC + JPEG)
```

## Quick Start (sim mode, no hardware)

```bash
# 1. Build the acquisition service
cd acq && cargo build --release && cd ..

# 2. Run smoke test (acq sim + logger + verify)
./scripts/smoke_test.sh --duration 10

# 3. Run dashboard (in a separate terminal, while acq is running)
./acq/target/release/acq --sim --sim-cameras 3 --config config/cameras.toml &
python3 dashboard/dashboard.py
```

## With real hardware

```bash
# Install Aravis
sudo apt-get install libaravis-dev gir1.2-aravis-0.8 aravis-tools

# Set NIC MTU to jumbo frames
sudo ip link set dev enp4s0 mtu 9014

# Discover cameras
arv-tool-0.8 list

# Fill in serials in config/cameras.toml, then:
./acq/target/release/acq --config config/cameras.toml   # without --sim
```

## Project Structure

```
camera_interface/
├── acq/                  # Rust acquisition service
│   ├── src/
│   │   ├── main.rs       # CLI entry point
│   │   ├── backend.rs    # Camera backend trait
│   │   ├── sim.rs        # Synthetic camera backend
│   │   ├── config.rs     # cameras.toml parsing
│   │   ├── frame.rs      # Frame metadata + wire format
│   │   ├── publisher.rs  # ZeroMQ PUB publisher
│   │   └── server.rs     # Main server orchestration
│   └── Cargo.toml
├── dashboard/            # PySide6 dashboard
│   ├── dashboard.py      # Main window (6-camera grid + DINO)
│   ├── camera_panel.py   # Single camera panel widget
│   ├── dino_panel.py     # DINOv2 feature visualization
│   └── transport.py      # ZeroMQ frame subscriber + control client
├── logger/               # 123D logger
│   └── logger.py         # Arrow IPC writer + verifier
├── config/
│   └── cameras.toml      # Camera slot configuration
└── scripts/
    └── smoke_test.sh     # End-to-end sim test
```

## Wire Format

Frames are published on ZeroMQ PUB sockets as:
```
[4-byte LE header length][JSON metadata][raw pixel payload]
```

Metadata: `{monotonic_ns, wallclock_ns, serial, slot, roi, pixfmt, exposure_us, gain_db, seq}`

## Control API

ZeroMQ REP on `tcp://127.0.0.1:5555`, JSON requests:
- `{"op": "stats"}` → camera statistics
- `{"op": "set_exposure", "slot": "front_mid", "value": 50000}` → set exposure
- `{"op": "set_gain", "slot": "front_mid", "value": 6.0}` → set gain
- `{"op": "list"}` → discovered cameras

## 123D Log Format

Each session creates `logs/log_<UTC>/` containing:
- `camera_<slot>.arrow` — Arrow IPC stream with one record batch per flush
- `sensors/cam_<slot>/*.jpg` — JPEG frames referenced by relative path
- `session.json` — session metadata

Verify: `python3 logger/logger.py --verify logs/log_<UTC>/`

## Performance Targets

| Metric | Target |
|--------|--------|
| FPS per camera | ≥ 10 sustained |
| Latency (shutter→display) | < 100 ms |
| Acq CPU per camera | < 15% |
| Frame drops | < 0.1% |
| Dashboard UI | ≥ 30 FPS |
| DINO feature rate | ≥ 5 FPS |
