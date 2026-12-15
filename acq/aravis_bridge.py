#!/usr/bin/env python3
"""Aravis acquisition bridge via ctypes — publishes ZeroMQ frames from real Triton cameras."""
import argparse, ctypes, json, os, signal, struct, threading, time
import zmq

lib = ctypes.CDLL("libaravis-0.8.so.0")
BAYER_RG8 = 0x01100009
MONO_8 = 0x01080001

lib.arv_update_device_list.restype = None
lib.arv_get_n_devices.restype = ctypes.c_uint
lib.arv_get_device_address.restype = ctypes.c_char_p
lib.arv_get_device_address.argtypes = [ctypes.c_uint]
lib.arv_get_device_serial_nbr.restype = ctypes.c_char_p
lib.arv_get_device_serial_nbr.argtypes = [ctypes.c_uint]

lib.arv_camera_new.restype = ctypes.c_void_p
lib.arv_camera_new.argtypes = [ctypes.c_char_p]
lib.arv_camera_set_region.restype = None
lib.arv_camera_set_region.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
lib.arv_camera_set_pixel_format.restype = None
lib.arv_camera_set_pixel_format.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
lib.arv_camera_set_frame_rate.restype = None
lib.arv_camera_set_frame_rate.argtypes = [ctypes.c_void_p, ctypes.c_double]
lib.arv_camera_set_exposure_time.restype = None
lib.arv_camera_set_exposure_time.argtypes = [ctypes.c_void_p, ctypes.c_double]
lib.arv_camera_set_gain.restype = None
lib.arv_camera_set_gain.argtypes = [ctypes.c_void_p, ctypes.c_double]
lib.arv_camera_start_acquisition.restype = None
lib.arv_camera_start_acquisition.argtypes = [ctypes.c_void_p]
lib.arv_camera_stop_acquisition.restype = None
lib.arv_camera_stop_acquisition.argtypes = [ctypes.c_void_p]
lib.arv_camera_create_stream.restype = ctypes.c_void_p
lib.arv_camera_create_stream.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
lib.arv_camera_get_payload.restype = ctypes.c_uint64
lib.arv_camera_get_payload.argtypes = [ctypes.c_void_p]
lib.arv_camera_get_device.restype = ctypes.c_void_p
lib.arv_camera_get_device.argtypes = [ctypes.c_void_p]
lib.arv_device_get_integer_feature_value.restype = ctypes.c_int64
lib.arv_device_get_integer_feature_value.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
lib.arv_buffer_get_image_width.restype = ctypes.c_uint
lib.arv_buffer_get_image_width.argtypes = [ctypes.c_void_p]
lib.arv_buffer_get_image_height.restype = ctypes.c_uint
lib.arv_buffer_get_image_height.argtypes = [ctypes.c_void_p]
lib.arv_stream_timeout_pop_buffer.restype = ctypes.c_void_p
lib.arv_stream_timeout_pop_buffer.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
lib.arv_stream_push_buffer.restype = None
lib.arv_stream_push_buffer.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
lib.arv_buffer_new.restype = ctypes.c_void_p
lib.arv_buffer_new.argtypes = [ctypes.c_size_t, ctypes.c_void_p]
lib.arv_buffer_get_data.restype = ctypes.POINTER(ctypes.c_uint8)
lib.arv_buffer_get_data.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_size_t)]
lib.arv_buffer_get_timestamp.restype = ctypes.c_uint64
lib.arv_buffer_get_timestamp.argtypes = [ctypes.c_void_p]
lib.arv_buffer_get_status.restype = ctypes.c_int
lib.arv_buffer_get_status.argtypes = [ctypes.c_void_p]


def frame_to_wire(meta, payload):
    h = json.dumps(meta).encode()
    return struct.pack("<I", len(h)) + h + payload


class Cam:
    def __init__(self, slot, dev_id, w, h, fps, exp, gain, pixfmt, pub):
        self.slot, self.dev_id, self.w, self.h = slot, dev_id, w, h
        self.fps, self.exp, self.gain, self.pixfmt = fps, exp, gain, pixfmt
        self.pub = pub
        self.running = False
        self.cam = None
        self.stream = None
        self.captured = 0
        self.dropped = 0
        self.seq = 0

    def start(self):
        self.cam = lib.arv_camera_new(self.dev_id.encode())
        if not self.cam:
            raise RuntimeError(f"Cannot open {self.dev_id}")
        # Don't set region/pixel_format — camera rejects writes (access-denied).
        # Read actual dimensions from device/buffer instead.
        dev = lib.arv_camera_get_device(self.cam)
        aw = lib.arv_device_get_integer_feature_value(dev, b"Width")
        ah = lib.arv_device_get_integer_feature_value(dev, b"Height")
        ap = lib.arv_camera_get_payload(self.cam)
        if aw > 0 and ah > 0: self.w, self.h = aw, ah
        payload_size = ap if ap > 0 else self.w * self.h
        print(f'[{self.slot}] actual {self.w}x{self.h} payload={payload_size}', flush=True)
        self.stream = lib.arv_camera_create_stream(self.cam, None, None)
        if not self.stream:
            raise RuntimeError("Failed to create stream")
        for _ in range(8):
            buf = lib.arv_buffer_new(payload_size, None)
            lib.arv_stream_push_buffer(self.stream, buf)
        lib.arv_camera_start_acquisition(self.cam)
        self.running = True
        print(f"[{self.slot}] {self.dev_id} {self.w}x{self.h}@{self.fps}fps pixfmt={self.pixfmt}", flush=True)

    def loop(self):
        while self.running:
            buf = lib.arv_stream_timeout_pop_buffer(self.stream, 1000000)
            if not buf:
                continue
            if lib.arv_buffer_get_status(buf) != 0:
                self.dropped += 1
                lib.arv_stream_push_buffer(self.stream, buf)
                continue
            sz = ctypes.c_size_t()
            ptr = lib.arv_buffer_get_data(buf, ctypes.byref(sz))
            payload = ctypes.string_at(ptr, sz.value)
            meta = {
                "monotonic_ns": lib.arv_buffer_get_timestamp(buf),
                "wallclock_ns": int(time.time() * 1e9),
                "serial": self.dev_id, "slot": self.slot,
                "roi": [0, 0, lib.arv_buffer_get_image_width(buf) or self.w, lib.arv_buffer_get_image_height(buf) or self.h], "pixfmt": self.pixfmt,
                "exposure_us": self.exp, "gain_db": self.gain, "seq": self.seq,
            }
            try:
                self.pub.send(frame_to_wire(meta, payload), zmq.DONTWAIT)
                self.captured += 1
                self.seq += 1
            except zmq.Again:
                self.dropped += 1
            lib.arv_stream_push_buffer(self.stream, buf)

    def stop(self):
        self.running = False
        if self.cam:
            lib.arv_camera_stop_acquisition(self.cam)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config/cameras.toml")
    ap.add_argument("--endpoint-prefix", default="ipc:///tmp/cam")
    ap.add_argument("--ctrl", default="tcp://127.0.0.1:5555")
    args = ap.parse_args()

    os.makedirs("/tmp/cam", exist_ok=True)
    import tomllib
    with open(args.config, "rb") as f:
        slots = [s for s in tomllib.load(f).get("slots", []) if s.get("enabled", True)]

    ctx = zmq.Context.instance()
    cams = []

    lib.arv_update_device_list()
    n = lib.arv_get_n_devices()
    print(f"{n} GigE device(s):", flush=True)
    addrs = []
    for i in range(n):
        a = lib.arv_get_device_address(i).decode()
        s = lib.arv_get_device_serial_nbr(i).decode()
        print(f"  [{i}] addr={a} serial={s}", flush=True)
        addrs.append(a)

    for slot in slots:
        serial = slot.get("serial", "")
        dev_id = serial if serial else (addrs[0] if addrs else "")
        pub = ctx.socket(zmq.PUB)
        pub.bind(f"{args.endpoint_prefix}/{slot['name']}")
        c = Cam(slot["name"], dev_id,
                int(slot.get("width", 1440)), int(slot.get("height", 1080)),
                float(slot.get("fps", 10.0)), float(slot.get("exposure_us", 80000.0)),
                float(slot.get("gain_db", 0.0)), slot.get("pixfmt", "BayerRG8"), pub)
        try:
            c.start()
            threading.Thread(target=c.loop, daemon=True).start()
            cams.append(c)
        except Exception as e:
            print(f"[{slot['name']}] FAILED: {e}", flush=True)

    def ctrl_loop():
        s = ctx.socket(zmq.REP)
        s.bind(args.ctrl)
        while True:
            try:
                m = s.recv_json()
                op = m.get("op", "")
                if op == "stats":
                    s.send_json([{"slot": c.slot, "serial": c.dev_id, "fps": c.fps,
                                  "frames_captured": c.captured, "frames_dropped": c.dropped,
                                  "online": c.running} for c in cams])
                elif op == "set_exposure":
                    for c in cams:
                        if c.slot == m.get("slot"):
                            c.exp = m["value"]
                            lib.arv_camera_set_exposure_time(c.cam, c.exp)
                    s.send_json({"ok": True})
                elif op == "set_gain":
                    for c in cams:
                        if c.slot == m.get("slot"):
                            c.gain = m["value"]
                            lib.arv_camera_set_gain(c.cam, c.gain)
                    s.send_json({"ok": True})
                elif op == "list":
                    s.send_json(addrs)
                else:
                    s.send_json({"ok": False})
            except Exception as e:
                s.send_json({"ok": False, "error": str(e)})

    threading.Thread(target=ctrl_loop, daemon=True).start()

    def stats():
        while True:
            time.sleep(2)
            for c in cams:
                print(f"[{c.slot}] cap={c.captured} drop={c.dropped}", flush=True)
    threading.Thread(target=stats, daemon=True).start()

    print("Running. Ctrl+C to stop.", flush=True)
    signal.pause()

if __name__ == "__main__":
    main()
