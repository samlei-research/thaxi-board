"""Dump raw frames to files and check dimensions/sequence for tearing diagnosis."""
import sys, time, json, struct
sys.path.insert(0, 'dashboard')
import numpy as np, cv2, zmq

ctx = zmq.Context.instance()
sock = ctx.socket(zmq.SUB)
sock.connect('ipc:///tmp/cam/front_mid')
sock.setsockopt(zmq.SUBSCRIBE, b'')
sock.setsockopt(zmq.CONFLATE, 1)
time.sleep(0.5)

frames = []
for i in range(10):
    try:
        buf = sock.recv(flags=zmq.NOBLOCK)
        hlen = struct.unpack('<I', buf[:4])[0]
        meta = json.loads(buf[4:4+hlen])
        payload = buf[4+hlen:]
        w, h = meta['roi'][2], meta['roi'][3]
        frames.append((meta['seq'], w, h, len(payload), payload))
        print(f'frame seq={meta["seq"]} roi={w}x{h} payload={len(payload)} expected={w*h} match={len(payload)==w*h}', flush=True)
    except zmq.Again:
        pass
    time.sleep(0.15)

# Save first two frames as raw + debayered for visual inspection
for idx in [0, 1]:
    if idx < len(frames):
        seq, w, h, sz, payload = frames[idx]
        raw = np.frombuffer(payload, dtype=np.uint8)[:w*h].reshape(h, w)
        cv2.imwrite(f'/tmp/frame_{idx}_raw.png', raw)
        rgb = cv2.cvtColor(raw, cv2.COLOR_BAYER_RG2RGB)
        cv2.imwrite(f'/tmp/frame_{idx}_rgb.png', cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR))
        # Check row correlation: is the image sheared?
        # Print first and last few pixels of row 0 and row 1
        print(f'frame {idx}: row0[:8]={raw[0,:8].tolist()} row1[:8]={raw[1,:8].tolist()} row_last[:8]={raw[-1,:8].tolist()}', flush=True)

# Check if consecutive frames alternate (seq should be sequential)
seqs = [f[0] for f in frames]
print(f'seqs: {seqs}', flush=True)
diffs = [seqs[i+1]-seqs[i] for i in range(len(seqs)-1)]
print(f'seq diffs: {diffs}', flush=True)

sock.close()
