"""Frame transport: ZeroMQ subscriber that receives frames from the acq service.

Wire format from Rust acq: [4-byte LE header length][JSON metadata][raw payload]
"""

import json
import struct
import time
from dataclasses import dataclass, field
from typing import Optional

import numpy as np
import zmq


# ── Debayer ──

# Bayer CFA patterns mapped to OpenCV conversion codes.
# The pattern name describes the 2x2 top-left pixel arrangement:
#   RG = [R G; G B], BG = [B G; G R], GB = [G B; R G], GR = [G R; B G]
BAYER_CODES = {
    "RG": None,  # filled lazily (cv2 may not have all variants)
    "BG": None,
    "GB": None,
    "GR": None,
}

_BAYER_INIT = False

def _init_bayer_codes():
    global _BAYER_INIT
    if _BAYER_INIT:
        return
    import cv2
    BAYER_CODES["RG"] = cv2.COLOR_BAYER_RG2RGB
    BAYER_CODES["BG"] = cv2.COLOR_BAYER_BG2RGB
    BAYER_CODES["GB"] = cv2.COLOR_BAYER_GB2RGB
    BAYER_CODES["GR"] = cv2.COLOR_BAYER_GR2RGB
    _BAYER_INIT = True


def debayer(raw: np.ndarray, pattern: str = "BG") -> np.ndarray:
    """Debayer a single-channel BayerRG8 image to RGB.

    Args:
        raw: (h, w) uint8 single-channel Bayer image.
        pattern: CFA pattern — "RG", "BG", "GB", or "GR".

    Returns:
        (h, w, 3) uint8 RGB image.
    """
    import cv2
    _init_bayer_codes()
    code = BAYER_CODES.get(pattern, cv2.COLOR_BAYER_BG2RGB)
    return cv2.cvtColor(raw, code)


def debayer_fast(raw: np.ndarray, max_w: int, pattern: str = "BG") -> np.ndarray:
    """Debayer full-res then downscale to max_w (INTER_AREA for quality).

    Debayer must happen at full resolution to avoid CFA misalignment;
    downscaling the RGB result is safe.
    """
    import cv2
    rgb = debayer(raw, pattern)
    h, w = rgb.shape[:2]
    if max_w > 0 and w > max_w:
        scale = max_w / w
        nw, nh = max(2, int(w * scale)), max(2, int(h * scale))
        return cv2.resize(rgb, (nw, nh), interpolation=cv2.INTER_AREA)
    return rgb


@dataclass
class FrameMeta:
    monotonic_ns: int
    wallclock_ns: int
    serial: str
    slot: str
    roi: list  # [x, y, w, h]
    pixfmt: str
    exposure_us: float
    gain_db: float
    seq: int


@dataclass
class Frame:
    meta: FrameMeta
    data: bytes

    def as_image(self, bayer_pattern: str = "BG") -> np.ndarray:
        """Convert raw payload to RGB numpy image. Full resolution debayer."""
        w, h = self.meta.roi[2], self.meta.roi[3]
        import cv2
        if self.meta.pixfmt in ("BayerRG8", "BayerGR8", "BayerGB8", "BayerBG8"):
            raw = np.frombuffer(self.data, dtype=np.uint8)
            if raw.size < w * h:
                raise ValueError(f"payload {raw.size} < expected {w*h}")
            raw = raw[: w * h].reshape(h, w)
            # Auto-detect pattern from pixfmt suffix if not BayerRG8
            if self.meta.pixfmt != "BayerRG8":
                pattern = self.meta.pixfmt.replace("Bayer", "").replace("8", "")
            return debayer(raw, pattern or bayer_pattern)
        elif self.meta.pixfmt == "Mono8":
            raw = np.frombuffer(self.data, dtype=np.uint8)[: w * h].reshape(h, w)
            return cv2.cvtColor(raw, cv2.COLOR_GRAY2RGB)
        elif self.meta.pixfmt == "RGB8":
            return np.frombuffer(self.data, dtype=np.uint8)[: w * h * 3].reshape(h, w, 3)
        elif self.meta.pixfmt == "BGR8":
            bgr = np.frombuffer(self.data, dtype=np.uint8)[: w * h * 3].reshape(h, w, 3)
            return cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        elif self.meta.pixfmt in ("YUV422_8_UYVY", "YUV422_8"):
            yuv = np.frombuffer(self.data, dtype=np.uint8)[: w * h * 2].reshape(h, w, 2)
            return cv2.cvtColor(yuv, cv2.COLOR_YUV2RGB_UYVY)
        else:
            raise ValueError(f"Unknown pixfmt: {self.meta.pixfmt}")

    def as_image_fast(self, max_w: int = 0, bayer_pattern: str = "BG") -> np.ndarray:
        """Convert raw payload to RGB numpy image.

        BGR8/RGB8: full resolution, no downscale (max_w=0 means native res).
        Bayer/Mono: debayer then downscale to max_w for display performance.
        """
        import cv2
        w, h = self.meta.roi[2], self.meta.roi[3]

        if self.meta.pixfmt == "BGR8":
            bgr = np.frombuffer(self.data, dtype=np.uint8)[: w * h * 3].reshape(h, w, 3)
            return cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        elif self.meta.pixfmt in ("YUV422_8_UYVY", "YUV422_8"):
            yuv = np.frombuffer(self.data, dtype=np.uint8)[: w * h * 2].reshape(h, w, 2)
            return cv2.cvtColor(yuv, cv2.COLOR_YUV2RGB_UYVY)
        elif self.meta.pixfmt == "RGB8":
            return np.frombuffer(self.data, dtype=np.uint8)[: w * h * 3].reshape(h, w, 3)

        raw = np.frombuffer(self.data, dtype=np.uint8)
        if raw.size < w * h:
            raise ValueError(f"payload {raw.size} < expected {w*h}")
        raw = raw[: w * h].reshape(h, w)

        if self.meta.pixfmt in ("BayerRG8", "BayerGR8", "BayerGB8", "BayerBG8"):
            if self.meta.pixfmt != "BayerRG8":
                bayer_pattern = self.meta.pixfmt.replace("Bayer", "").replace("8", "")
            rgb = debayer(raw, bayer_pattern)
        elif self.meta.pixfmt == "Mono8":
            rgb = cv2.cvtColor(raw, cv2.COLOR_GRAY2RGB)
        else:
            rgb = raw.reshape(h, w, 3) if raw.size >= w * h * 3 else cv2.cvtColor(raw, cv2.COLOR_GRAY2RGB)

        if max_w > 0:
            scale = max_w / w
            if scale < 1.0:
                nw, nh = max(2, int(w * scale)), max(2, int(h * scale))
                return cv2.resize(rgb, (nw, nh), interpolation=cv2.INTER_AREA)
        return rgb


def parse_wire(buf: bytes) -> Frame:
    """Parse the wire format from the Rust acq service."""
    header_len = struct.unpack("<I", buf[:4])[0]
    meta_dict = json.loads(buf[4 : 4 + header_len])
    payload = buf[4 + header_len :]
    meta = FrameMeta(
        monotonic_ns=meta_dict["monotonic_ns"],
        wallclock_ns=meta_dict["wallclock_ns"],
        serial=meta_dict["serial"],
        slot=meta_dict["slot"],
        roi=meta_dict["roi"],
        pixfmt=meta_dict["pixfmt"],
        exposure_us=meta_dict["exposure_us"],
        gain_db=meta_dict["gain_db"],
        seq=meta_dict["seq"],
    )
    return Frame(meta=meta, data=payload)


class FrameSubscriber:
    """ZeroMQ SUB socket that receives frames for one camera slot.

    Uses drop-to-latest semantics: always reads the newest frame.
    """

    def __init__(self, slot: str, endpoint_prefix: str = "ipc:///tmp/cam"):
        self.slot = slot
        self.endpoint = f"{endpoint_prefix}/{slot}"
        self.ctx = zmq.Context.instance()
        self.sock = self.ctx.socket(zmq.SUB)
        self.sock.connect(self.endpoint)
        self.sock.setsockopt(zmq.SUBSCRIBE, b"")
        self.sock.setsockopt(zmq.RCVHWM, 2)  # Drop old frames
        self.sock.setsockopt(zmq.CONFLATE, 1)  # Keep only latest
        self._latest: Optional[Frame] = None
        self._new: bool = False
        self._last_recv_time: float = 0.0

    def poll(self) -> Optional[Frame]:
        """Non-blocking poll for the latest frame. Returns None if no NEW frame since last call."""
        try:
            while True:
                buf = self.sock.recv(flags=zmq.NOBLOCK)
                self._latest = parse_wire(buf)
                self._last_recv_time = time.time()
                self._new = True
        except zmq.Again:
            pass
        if self._new:
            self._new = False
            return self._latest
        return None

    def close(self):
        self.sock.close(0)


class ControlClient:
    """ZeroMQ REQ client for the acq control API.

    REQ sockets enter a broken state if recv times out (EFSM error).
    We recreate the socket on any error so the client always recovers.
    """

    def __init__(self, endpoint: str = "tcp://127.0.0.1:5555"):
        self.ctx = zmq.Context.instance()
        self.endpoint = endpoint
        self.sock = self._new_socket()

    def _new_socket(self):
        sock = self.ctx.socket(zmq.REQ)
        sock.connect(self.endpoint)
        sock.setsockopt(zmq.RCVTIMEO, 2000)
        sock.setsockopt(zmq.SNDTIMEO, 2000)
        sock.setsockopt(zmq.LINGER, 0)
        return sock

    def _call(self, payload: dict) -> dict:
        try:
            self.sock.send_json(payload)
            return self.sock.recv_json()
        except zmq.ZMQError:
            # Socket is in a bad state — recreate and retry once
            try:
                self.sock.close(0)
            except Exception:
                pass
            self.sock = self._new_socket()
            self.sock.send_json(payload)
            return self.sock.recv_json()

    def stats(self) -> list:
        return self._call({"op": "stats"})

    def set_exposure(self, slot: str, value: float) -> dict:
        return self._call({"op": "set_exposure", "slot": slot, "value": value})

    def set_gain(self, slot: str, value: float) -> dict:
        return self._call({"op": "set_gain", "slot": slot, "value": value})

    def list_cameras(self) -> list:
        return self._call({"op": "list"})

    def close(self):
        self.sock.close(0)
