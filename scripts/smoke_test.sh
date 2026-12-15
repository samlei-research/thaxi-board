#!/usr/bin/env bash
# Smoke test: runs acq (sim mode) + logger end-to-end, verifies output.
# Usage: ./scripts/smoke_test.sh [--duration 10]

set -euo pipefail
cd "$(dirname "$0")/.."

DURATION=10
if [[ "${1:-}" == "--duration" ]]; then
    DURATION="$2"
fi

echo "=== Smoke Test: acq (sim) + logger ==="
echo "Duration: ${DURATION}s"

# Cleanup
mkdir -p /tmp/cam
rm -f /tmp/cam/* 2>/dev/null || true
rm -rf logs/smoke_test 2>/dev/null || true

# Start acq in background
echo "Starting acq (sim mode, 3 cameras)..."
./acq/target/release/acq --sim --sim-cameras 3 --config config/cameras.toml &
ACQ_PID=$!
sleep 2

# Start logger in background
echo "Starting logger..."
python3 logger/logger.py --output logs/smoke_test \
    --slots front_left front_mid front_right \
    --batch-size 50 --max-size-gb 1 &
LOGGER_PID=$!

# Let it run
echo "Running for ${DURATION}s..."
sleep "$DURATION"

# Stop logger first (it finalizes on SIGINT)
echo "Stopping logger..."
kill -INT $LOGGER_PID 2>/dev/null || true
wait $LOGGER_PID 2>/dev/null || true

# Stop acq
echo "Stopping acq..."
kill $ACQ_PID 2>/dev/null || true
wait $ACQ_PID 2>/dev/null || true

# Verify the log
echo "Verifying logged data..."
LOG_DIR=$(ls -td logs/smoke_test/log_* 2>/dev/null | head -1)
if [[ -n "$LOG_DIR" ]]; then
    python3 logger/logger.py --verify "$LOG_DIR"
    echo "=== SMOKE TEST PASSED ==="
else
    echo "=== SMOKE TEST FAILED: no log directory found ==="
    exit 1
fi
