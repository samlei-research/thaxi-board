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

    def as_image(self, bayer_pattern: str = "RG") -> np.ndarray:
        """Convert raw payload to RGB numpy image. Full resolution debayer."""
        w, h = self.meta.roi[2], self.meta.roi[3]
        import cv2
        if self.meta.pixfmt == "BayerRG8":
            raw = np.frombuffer(self.data, dtype=np.uint8)
            if raw.size < w * h:
                raise ValueError(f"payload {raw.size} < expected {w*h}")
            raw = raw[: w * h].reshape(h, w)
            codes = {"RG": cv2.COLOR_BAYER_RG2RGB, "BG": cv2.COLOR_BAYER_BG2RGB,
                     "GB": cv2.COLOR_BAYER_GB2RGB, "GR": cv2.COLOR_BAYER_GR2RGB}
            return cv2.cvtColor(raw, codes.get(bayer_pattern, cv2.COLOR_BAYER_RG2RGB))
        elif self.meta.pixfmt == "Mono8":
            raw = np.frombuffer(self.data, dtype=np.uint8)[: w * h].reshape(h, w)
            return cv2.cvtColor(raw, cv2.COLOR_GRAY2RGB)
        elif self.meta.pixfmt == "RGB8":
            return np.frombuffer(self.data, dtype=np.uint8)[: w * h * 3].reshape(h, w, 3)
        elif self.meta.pixfmt == "BGR8":
            bgr = np.frombuffer(self.data, dtype=np.uint8)[: w * h * 3].reshape(h, w, 3)
            return cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        else:
            raise ValueError(f"Unknown pixfmt: {self.meta.pixfmt}")

    def as_image_fast(self, max_w: int = 0, bayer_pattern: str = "RG") -> np.ndarray:
        """Convert raw payload to RGB numpy image.

        BGR8/RGB8: full resolution, no downscale (max_w=0 means native res).
        Bayer/Mono: debayer then downscale to max_w for display performance.
        """
        import cv2
        w, h = self.meta.roi[2], self.meta.roi[3]

        if self.meta.pixfmt == "BGR8":
            bgr = np.frombuffer(self.data, dtype=np.uint8)[: w * h * 3].reshape(h, w, 3)
            return cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        elif self.meta.pixfmt == "RGB8":
            return np.frombuffer(self.data, dtype=np.uint8)[: w * h * 3].reshape(h, w, 3)

        raw = np.frombuffer(self.data, dtype=np.uint8)
        if raw.size < w * h:
            raise ValueError(f"payload {raw.size} < expected {w*h}")
        raw = raw[: w * h].reshape(h, w)

        if self.meta.pixfmt == "BayerRG8":
            codes = {"RG": cv2.COLOR_BAYER_RG2RGB, "BG": cv2.COLOR_BAYER_BG2RGB,
                     "GB": cv2.COLOR_BAYER_GB2RGB, "GR": cv2.COLOR_BAYER_GR2RGB}
            rgb = cv2.cvtColor(raw, codes.get(bayer_pattern, cv2.COLOR_BAYER_RG2RGB))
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
