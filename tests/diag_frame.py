"""Diagnose frame size + bayer pattern from the live camera stream."""
import sys, time, json, struct
sys.path.insert(0, 'dashboard')
import numpy as np, cv2, zmq

ctx = zmq.Context.instance()
sock = ctx.socket(zmq.SUB)
sock.connect('ipc:///tmp/cam/front_mid')
sock.setsockopt(zmq.SUBSCRIBE, b'')
sock.setsockopt(zmq.CONFLATE, 1)
time.sleep(0.5)

# Grab latest frame
try:
    buf = sock.recv(flags=zmq.NOBLOCK)
except zmq.Again:
    time.sleep(1)
    buf = sock.recv(flags=zmq.NOBLOCK)

hlen = struct.unpack('<I', buf[:4])[0]
meta = json.loads(buf[4:4+hlen])
payload = buf[4+hlen:]
w, h = meta['roi'][2], meta['roi'][3]
print(f'ROI: {w}x{h} = {w*h} bytes expected')
print(f'Payload: {len(payload)} bytes, ratio={len(payload)/(w*h):.4f}')

raw = np.frombuffer(payload, dtype=np.uint8)
print(f'raw: len={len(raw)} min={raw.min()} max={raw.max()} mean={raw.mean():.1f}')

if len(raw) >= w * h:
    img = raw[:w*h].reshape(h, w)
    for name, code in [('RG', cv2.COLOR_BAYER_RG2RGB), ('BG', cv2.COLOR_BAYER_BG2RGB),
                       ('GB', cv2.COLOR_BAYER_GB2RGB), ('GR', cv2.COLOR_BAYER_GR2RGB)]:
        rgb = cv2.cvtColor(img, code)
        r, g, b = rgb[..., 0].mean(), rgb[..., 1].mean(), rgb[..., 2].mean()
        print(f'Bayer{name}: R={r:.1f} G={g:.1f} B={b:.1f}')
    # Save a small crop of each pattern for visual comparison
    crop = img[500:520, 700:720]
    print(f'crop raw[0,:4]={img[500,700:704].tolist()} raw[1,:4]={img[501,700:704].tolist()}')
sock.close()
