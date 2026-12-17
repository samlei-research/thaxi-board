# thaxi-board — Docker image
# Contains: Rust acq (sim mode), Arena bridge, dashboard, logger, DINO panel
FROM ubuntu:22.04

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1

# ── System deps ──
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    pkg-config \
    libzmq3-dev \
    python3 python3-pip \
    libaravis-0.8-0 \
    libglib2.0-0 libgl1 libegl1 libxkbcommon0 libdbus-1-3 \
    libfontconfig1 \
    libxcb-cursor0 libxcb-icccm4 libxcb-image0 libxcb-keysyms1 libxcb-util1 \
    libxcb-randr0 libxcb-render-util0 libxcb-shape0 libxcb-xinerama0 \
    libxcb-xkb1 libxkbcommon-x11-0 \
    iproute2 ethtool \
    curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# ── Rust toolchain (for building acq) ──
RUN curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --default-toolchain stable
ENV PATH="/root/.cargo/bin:${PATH}"

# ── Python deps ──
RUN pip3 install --no-cache-dir \
    PySide6 \
    pyzmq \
    numpy \
    opencv-python-headless \
    pillow \
    pyarrow \
    py123d \
    timm \
    tomli \
    && pip3 install --no-cache-dir \
    torch torchvision --index-url https://download.pytorch.org/whl/cpu

# ── ROS2 Humble (for ros2_logger — LiDAR/odometry) ──
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl gnupg lsb-release \
    && curl -sSL https://raw.githubusercontent.com/ros/rosdistro/master/ros.key -o /usr/share/keyrings/ros-archive-keyring.gpg \
    && echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/ros-archive-keyring.gpg] http://packages.ros.org/ros2/ubuntu $(lsb_release -cs) main" > /etc/apt/sources.list.d/ros2.list \
    && apt-get update && apt-get install -y --no-install-recommends \
    ros-humble-ros-base \
    ros-humble-sensor-msgs \
    ros-humble-nav-msgs \
    python3-rosdep \
    && rm -rf /var/lib/apt/lists/*

# ── Arena SDK runtime deps + linuxptp (separate layer to preserve pip cache) ──
RUN apt-get update && apt-get install -y --no-install-recommends \
    libibverbs1 librdmacm1 \
    linuxptp \
    && rm -rf /var/lib/apt/lists/*

# ── Build Rust acq ──
WORKDIR /app
COPY acq/ ./acq/
RUN cd acq && cargo build --release

# ── Copy Python services ──
COPY dashboard/ ./dashboard/
COPY logger/ ./logger/
COPY config/ ./config/
COPY scripts/ ./scripts/
COPY tests/ ./tests/
COPY README.md ./

# ── Runtime dirs ──
RUN mkdir -p /tmp/cam /app/logs

# ── Entrypoint: starts acq (sim by default), then dashboard ──
# Override CMD to run individual services, e.g.:
#   docker run ... thaxi-board python3 logger/logger.py --output logs/
COPY docker-entrypoint.sh /entrypoint.sh
COPY acq/run_arena.sh /app/acq/run_arena.sh
RUN chmod +x /entrypoint.sh /app/acq/run_arena.sh

# ── Healthcheck: verify acq process is running ──
HEALTHCHECK --interval=10s --timeout=5s --start-period=15s --retries=3 \
    CMD pgrep -f "acq --" > /dev/null || exit 1

ENTRYPOINT ["/entrypoint.sh"]
CMD ["dashboard"]
