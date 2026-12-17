#!/usr/bin/env python3
"""Arena SDK acquisition bridge — uses Lucid's official arena_api Python bindings."""
import argparse, json, os, signal, struct, sys, threading, time
import zmq

_cfg = '/opt/ArenaSDK_Linux_x64/OutputDirectory/Linux/Miniconda3/envs/lucid_env/lib/python3.12/site-packages/arena_api/arena_api_config.py'
try:
    with open(_cfg) as f: _s = f.read()
    if 'libarena.so' in _s and 'libarenac.so' not in _s:
        _s = _s.replace('/opt/ArenaSDK_Linux_x64/lib64/libarena.so', '/opt/ArenaSDK_Linux_x64/lib64/libarenac.so')
        with open(_cfg, 'w') as f: f.write(_s)
except Exception:
    pass

from arena_api.system import system


def frame_to_wire(meta, payload):
    h = json.dumps(meta).encode()
    return struct.pack("<I", len(h)) + h + payload


def parse_toml(path):
    try:
        import tomllib
    except ImportError:
        import tomli as tomllib
    with open(path, "rb") as f:
        return tomllib.load(f)


def parse_toml_slots(path):
    return [s for s in parse_toml(path).get("slots", []) if s.get("enabled", True)]


class ArenaCam:
    def __init__(self, slot, dev_id, w, h, fps, exp, gain, pixfmt, pub,
                 binning_h=1, binning_v=1, use_default=False,
                 exposure_auto=False, exposure_target=187.0,
                 gain_auto=False, gain_target=1.0, gamma=1.0,
                 ptp_enabled=False, ptp_timeout=10.0, packet_delay_base=80, trigger_offset_ms=0.0, start_delay_ms=0.0,
                 exposure_limit_us=0.0, raw_slot=None, binning_mode="Average"):
        self.raw_slot = raw_slot or {}
        self.binning_mode = binning_mode
        self.slot, self.dev_id = slot, dev_id
        self.w, self.h, self.fps = w, h, fps
        self.exp, self.gain, self.pixfmt = exp, gain, pixfmt
        self.binning_h, self.binning_v = binning_h, binning_v
        self.use_default = use_default
        self.exposure_auto, self.exposure_target = exposure_auto, exposure_target
        self.gain_auto, self.gain_target = gain_auto, gain_target
        self.gamma = gamma
        self.ptp_enabled = ptp_enabled
        self.ptp_timeout = ptp_timeout
        self._cam_index = 0  # set by main() for unique GevSCPD
        self.packet_delay_base = packet_delay_base
        self.trigger_offset_ms = trigger_offset_ms  # trigger-to-capture latency for timestamp correction
        self.start_delay_ms = start_delay_ms  # negative = start streaming earlier to align frame arrival
        self.exposure_limit_us = exposure_limit_us  # 0 = no limit
        self.ptp_status = "disabled"   # disabled | waiting | locked | timeout | error
        self.ptp_grandmaster = ""
        self.ptp_raw_status = ""       # raw GevIEEE1588Status from camera
        self.pub = pub
        self.running = False
        self.device = None
        self.captured = 0
        self.dropped = 0
        self.seq = 0

    def start(self):
        infos = system.device_infos
        dev_info = None
        seen = set()
        for d in infos:
            key = d["serial"] + d["ip"]
            if key in seen:
                continue
            seen.add(key)
            if d["serial"] == self.dev_id or d["ip"] == self.dev_id:
                dev_info = d
                break
        if not dev_info and infos:
            dev_info = infos[0]
        if not dev_info:
            raise RuntimeError(f"Device {self.dev_id} not found")
        print(f"[{self.slot}] creating device...", flush=True)
        devs = system.create_device(dev_info)
        print(f"[{self.slot}] device created", flush=True)
        self.device = devs[0] if isinstance(devs, list) else devs
        nm = self.device.nodemap

        rs = self.raw_slot
        def is_set(key): return key in rs

        if not self.use_default:
            # Full control mode
            try: nm.get_node("BinningHorizontal").value = 1
            except Exception: pass
            try: nm.get_node("BinningVertical").value = 1
            except Exception: pass
            if self.binning_h > 1:
                try: nm.get_node("BinningHorizontal").value = self.binning_h
                except Exception as e: print(f"[{self.slot}] BinH={self.binning_h} failed: {e}", flush=True)
            if self.binning_v > 1:
                try: nm.get_node("BinningVertical").value = self.binning_v
                except Exception as e: print(f"[{self.slot}] BinV={self.binning_v} failed: {e}", flush=True)
            if self.binning_h > 1 or self.binning_v > 1:
                try: nm.get_node("BinningMode").value = self.binning_mode
                except Exception: pass
            if is_set("width") and self.w > 0: nm.get_node("Width").value = self.w
            if is_set("height") and self.h > 0: nm.get_node("Height").value = self.h
            if is_set("width") or is_set("height"):
                nm.get_node("OffsetX").value = 0
                nm.get_node("OffsetY").value = 0
            if is_set("pixfmt"): nm.get_node("PixelFormat").value = self.pixfmt
        else:
            # use_default_device_settings=true: ONLY write keys explicitly in config
            if is_set("binning_h") and self.binning_h > 1:
                try: nm.get_node("BinningHorizontal").value = self.binning_h
                except Exception as e: print(f"[{self.slot}] BinH={self.binning_h} failed: {e}", flush=True)
            if is_set("binning_v") and self.binning_v > 1:
                try: nm.get_node("BinningVertical").value = self.binning_v
                except Exception as e: print(f"[{self.slot}] BinV={self.binning_v} failed: {e}", flush=True)
            if (is_set("binning_h") and self.binning_h > 1) or (is_set("binning_v") and self.binning_v > 1):
                try: nm.get_node("BinningMode").value = self.binning_mode
                except Exception: pass
            if is_set("width") and self.w > 0: nm.get_node("Width").value = self.w
            if is_set("height") and self.h > 0: nm.get_node("Height").value = self.h
            if is_set("pixfmt"): nm.get_node("PixelFormat").value = self.pixfmt

        nm.get_node("AcquisitionMode").value = "Continuous"

        # Only write settings for keys explicitly present in config
        settings = [("GevSCPSPacketSize", rs.get("packet_size", 9014)),
                    ("GevSCPD", self.packet_delay_base + self._cam_index * 400)]
        if is_set("fps"):
            settings += [("AcquisitionFrameRateEnable", True), ("AcquisitionFrameRate", self.fps)]
        if self.exposure_limit_us > 0:
            settings.append(("ExposureTimeLimit", self.exposure_limit_us))
        if is_set("exposure_auto"):
            settings.append(("ExposureAuto", "Continuous" if self.exposure_auto else "Off"))
            if not self.exposure_auto and is_set("exposure_us"):
                settings.append(("ExposureTime", self.exp))
        elif is_set("exposure_us"):
            settings += [("ExposureAuto", "Off"), ("ExposureTime", self.exp)]
        if is_set("gain_auto"):
            settings.append(("GainAuto", "Continuous" if self.gain_auto else "Off"))
            if not self.gain_auto and is_set("gain_db"):
                settings.append(("Gain", self.gain))
        elif is_set("gain_db"):
            settings += [("GainAuto", "Off"), ("Gain", self.gain)]
        if is_set("gamma"):
            settings.append(("Gamma", self.gamma))

        for name, val in settings:
            try:
                nm.get_node(name).value = val
            except Exception:
                pass

        # ── PTP (IEEE 1588) — camera as slave to vehicle grandmaster ──
        if self.ptp_enabled:
            import time as _time

            def _read_node(name):
                try:
                    return str(nm.get_node(name).value)
                except Exception:
                    return ""

            def _write_node(name, val):
                try:
                    nm.get_node(name).value = val
                    return True
                except Exception:
                    return False

            try:
                # Toggle PTP off→on so the camera re-listens for announce messages
                _write_node("GevIEEE1588", False)
                _time.sleep(0.5)
                _write_node("GevIEEE1588", True)
                domain = _read_node("GevIEEE1588Domain")
                print(f"[{self.slot}] PTP enabled (domain={domain or '?'}, waiting for lock...)", flush=True)

                deadline = _time.time() + self.ptp_timeout
                last_status = ""
                while _time.time() < deadline:
                    status = _read_node("GevIEEE1588Status")
                    gm = _read_node("GevIEEE1588GrandmasterIdentity") or \
                         _read_node("GevIEEE1588BestMasterClockIdentity")
                    last_status = status
                    has_gm = gm and gm.strip("0.:-") != ""
                    if status.lower() in ("locked", "synchronized") and has_gm:
                        self.ptp_status = "locked"
                        self.ptp_grandmaster = gm
                        self.ptp_raw_status = status
                        print(f"[{self.slot}] PTP locked: status={status} grandmaster={gm}", flush=True)
                        break
                    _time.sleep(0.5)
                else:
                    # Re-trigger once more in case GM started after camera
                    _write_node("GevIEEE1588", False)
                    _time.sleep(0.5)
                    _write_node("GevIEEE1588", True)
                    _time.sleep(2)
                    status = _read_node("GevIEEE1588Status")
                    gm = _read_node("GevIEEE1588GrandmasterIdentity") or \
                         _read_node("GevIEEE1588BestMasterClockIdentity")
                    has_gm = gm and gm.strip("0.:-") != ""
                    if status.lower() in ("locked", "synchronized") and has_gm:
                        self.ptp_status = "locked"
                        self.ptp_grandmaster = gm
                        self.ptp_raw_status = status
                        print(f"[{self.slot}] PTP locked (after re-trigger): status={status} gm={gm}", flush=True)
                    else:
                        self.ptp_status = "timeout"
                        self.ptp_raw_status = status
                        print(f"[{self.slot}] WARNING: PTP not locked within {self.ptp_timeout}s "
                              f"(camera status='{status}', gm='{gm}') — check PTP server on NIC", flush=True)
            except Exception as e:
                self.ptp_status = "error"
                print(f"[{self.slot}] PTP enable failed: {e}", flush=True)

        self.w = int(nm.get_node("Width").value) if self.w == 0 else self.w
        self.h = int(nm.get_node("Height").value) if self.h == 0 else self.h
        # If use_default, read actual values from camera
        if self.use_default:
            self.w = int(nm.get_node("Width").value)
            self.h = int(nm.get_node("Height").value)
        actual_pixfmt = str(nm.get_node("PixelFormat").value)
        if actual_pixfmt != self.pixfmt:
            print(f"[{self.slot}] WARNING: requested pixfmt={self.pixfmt} but camera reports {actual_pixfmt}", flush=True)
            self.pixfmt = actual_pixfmt  # use actual format for downstream decoding
        print(f"[{self.slot}] actual {self.w}x{self.h} pixfmt={self.pixfmt}", flush=True)

        # Stream buffer handling: NewestOnly + 30 buffers to avoid backup when display lags
        try:
            stream_nm = self.device.stream_nodemap if hasattr(self.device, 'stream_nodemap') else None
            if stream_nm:
                try: stream_nm.get_node("StreamBufferHandlingMode").value = "NewestOnly"
                except Exception: pass
        except Exception:
            pass
        # Stagger start so frames from all cameras arrive simultaneously.
        # Cameras with longer trigger latency get a negative delay (start earlier).
        if self.start_delay_ms != 0:
            import time as _t
            delay_s = self.start_delay_ms / 1000.0
            if delay_s > 0:
                _t.sleep(delay_s)
            # negative delay: we can't go back in time, so log intent
            else:
                print(f"[{self.slot}] start_delay={self.start_delay_ms}ms (would start earlier — ensure this camera's start() is called first)", flush=True)
        self.device.start_stream(30)
        self.running = True
        print(f"[{self.slot}] streaming {self.dev_id} {self.w}x{self.h}@{self.fps}fps", flush=True)

    def loop(self):
        while self.running:
            try:
                buf = self.device.get_buffer(timeout=1000)
            except Exception:
                continue
            if buf is None:
                continue
            bw, bh = buf.width, buf.height
            data = buf.data
            payload = data.tobytes() if hasattr(data, 'tobytes') else bytes(data)
            ts = getattr(buf, 'timestamp_ns', int(time.time() * 1e9))
            t_recv = time.time()
            # Correct for trigger-to-capture latency so frames align across cameras
            ts_corrected = int(ts) - int(self.trigger_offset_ms * 1_000_000)
            meta = {
                "monotonic_ns": ts_corrected, "wallclock_ns": int(time.time() * 1e9),
                "serial": self.dev_id, "slot": self.slot,
                "roi": [0, 0, bw, bh], "pixfmt": self.pixfmt,
                "exposure_us": self.exp, "gain_db": self.gain, "seq": self.seq,
            }
            try:
                self.pub.send(frame_to_wire(meta, payload), zmq.DONTWAIT)
                self.captured += 1
                self.seq += 1
                self._last_proc_lat_ms = (time.time() - t_recv) * 1000
            except zmq.Again:
                self.dropped += 1
            self.device.requeue_buffer(buf)

    def stop(self):
        self.running = False
        if self.device:
            try: self.device.stop_stream()
            except Exception: pass
            system.destroy_device(self.device)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config/cameras.toml")
    ap.add_argument("--endpoint-prefix", default="ipc:///tmp/cam")
    ap.add_argument("--ctrl", default="tcp://127.0.0.1:5555")
    args = ap.parse_args()

    os.makedirs("/tmp/cam", exist_ok=True)
    cfg = parse_toml(args.config)
    slots = [s for s in cfg.get("slots", []) if s.get("enabled", True)]
    ptp_enabled = bool(cfg.get("ptp_enabled", False))
    ptp_timeout = float(cfg.get("ptp_wait_timeout_s", 10))
    ctx = zmq.Context.instance()
    cams = []

    infos = system.device_infos
    print(f"{len(infos)} device(s):", flush=True)
    for d in infos:
        print(f"  serial={d["serial"]} ip={d["ip"]} model={d["model"]}", flush=True)

    # Start cameras with most-negative start_delay first so slow cameras trigger early
    slots.sort(key=lambda s: float(s.get("start_delay_ms", 0.0)))
    for slot in slots:
        serial = slot.get("serial", "")
        dev_id = serial if serial else (infos[0]["serial"] if system.device_infos else "")
        pub = ctx.socket(zmq.PUB)
        pub.bind(f"{args.endpoint_prefix}/{slot['name']}")
        c = ArenaCam(slot["name"], dev_id,
                     int(slot.get("width", 0)), int(slot.get("height", 0)),  # 0 = use camera default
                     float(slot.get("fps", 10.0)), float(slot.get("exposure_us", 80000.0)),
                     float(slot.get("gain_db", 0.0)), slot.get("pixfmt", "BGR8"), pub,
                     binning_h=int(slot.get("binning_h", 1)),
                     binning_v=int(slot.get("binning_v", 1)),
                     use_default=bool(slot.get("use_default_device_settings", False)),
                     exposure_auto=bool(slot.get("exposure_auto", False)),
                     exposure_target=float(slot.get("exposure_target", 187.0)),
                     gain_auto=bool(slot.get("gain_auto", False)),
                     gain_target=float(slot.get("gain_target", 1.0)),
                     gamma=float(slot.get("gamma", 1.0)),
                     ptp_enabled=ptp_enabled,
                     ptp_timeout=ptp_timeout,
                     packet_delay_base=int(cfg.get("packet_delay_base", 80)),
                     trigger_offset_ms=float(slot.get("trigger_offset_ms", 0.0)),
                     start_delay_ms=float(slot.get("start_delay_ms", 0.0)),
                     exposure_limit_us=float(slot.get("exposure_limit_us", 0.0)),
                     raw_slot=slot,
                     binning_mode=str(slot.get("binning_mode", "Average")))
        c._cam_index = len(cams)
        try:
            c.start()
            threading.Thread(target=c.loop, daemon=True).start()
            cams.append(c)
        except Exception as e:
            print(f"[{slot['name']}] FAILED: {e}", flush=True)

    def ctrl_loop():
        while True:
            s = ctx.socket(zmq.REP)
            s.setsockopt(zmq.LINGER, 0)
            s.bind(args.ctrl)
            try:
                while True:
                    try:
                        m = s.recv_json()
                    except Exception:
                        break  # bad message — recreate socket
                    op = m.get("op", "")
                    try:
                        if op == "stats":
                            s.send_json([{"slot": c.slot, "serial": c.dev_id, "fps": c.fps,
                                          "frames_captured": c.captured, "frames_dropped": c.dropped,
                                          "online": c.running,
                                          "ptp_status": c.ptp_status,
                                          "ptp_grandmaster": c.ptp_grandmaster,
                                          "ptp_raw_status": c.ptp_raw_status} for c in cams])
                        elif op == "set_exposure":
                            for c in cams:
                                if c.slot == m.get("slot"):
                                    c.exp = m["value"]
                                    try: c.device.nodemap.get_node("ExposureTime").value = c.exp
                                    except Exception: pass
                            s.send_json({"ok": True})
                        elif op == "set_gain":
                            for c in cams:
                                if c.slot == m.get("slot"):
                                    c.gain = m["value"]
                                    try: c.device.nodemap.get_node("Gain").value = c.gain
                                    except Exception: pass
                            s.send_json({"ok": True})
                        elif op == "list":
                            s.send_json([{"serial": d["serial"], "ip": d["ip"]} for d in infos])
                        else:
                            s.send_json({"ok": False})
                    except Exception as e:
                        try:
                            s.send_json({"ok": False, "error": str(e)})
                        except Exception:
                            break  # recreate socket
            finally:
                s.close(0)

    threading.Thread(target=ctrl_loop, daemon=True).start()

    def stats():
        while True:
            time.sleep(5)
            for c in cams:
                ptp = f" ptp={c.ptp_status}" if c.ptp_enabled else ""
                # Estimate trigger-to-host latency from latest buffer timestamp
                lat = ""
                try:
                    if hasattr(c, '_last_proc_lat_ms'):
                        lat = f" proc_lat={c._last_proc_lat_ms:.1f}ms"
                except Exception:
                    pass
                diag = ""
                diag = ""
                try:
                    nm = c.device.nodemap
                    for node_name in ["AcquisitionResultingFrameRate", "DeviceLinkSpeed",
                                       "ExposureTime", "Gain", "GevSCPSPacketSize", "GevSCPD",
                                       "StreamPacketResendRequestCount", "StreamLostFrameCount"]:
                        try:
                            v = nm.get_node(node_name).value
                            if node_name == "DeviceLinkSpeed":
                                diag += f" link={v/1e9:.1f}Gbps"
                            elif node_name == "AcquisitionResultingFrameRate":
                                diag += f" cam_fps={v:.1f}"
                            else:
                                diag += f" {node_name}={v}"
                        except Exception:
                            pass
                except Exception as e:
                    diag = f" diag_err={e}"
                print(f"[{c.slot}] cap={c.captured} drop={c.dropped}{ptp}{diag}{lat}", flush=True)
    threading.Thread(target=stats, daemon=True).start()

    print("Running. Ctrl+C to stop.", flush=True)
    signal.pause()


if __name__ == "__main__":
    main()
