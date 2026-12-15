import sys, time
sys.path.insert(0, '/opt/ArenaSDK_Linux_x64/OutputDirectory/Linux/Miniconda3/envs/lucid_env/lib/python3.12/site-packages')
from arena_api.system import system

print("getting device_infos...", flush=True)
infos = system.device_infos
print(f"{len(infos)} infos", flush=True)
d = infos[0]
print(f"first: serial={d['serial']} ip={d['ip']}", flush=True)

print("creating device...", flush=True)
dev = system.create_device(d)
if isinstance(dev, list):
    dev = dev[0]
print(f"device created: {type(dev)}", flush=True)

nm = dev.nodemap
print(f"nodemap: {type(nm)}", flush=True)
w = nm.get_node("Width")
print(f"Width node: {w}, value={w.value}", flush=True)

print("starting stream...", flush=True)
dev.start_stream(4)
print("stream started", flush=True)

for i in range(5):
    buf = dev.get_buffer(timeout=2000)
    if buf:
        print(f"buf {i}: {buf.width}x{buf.height} size={len(buf.data.tobytes()) if hasattr(buf.data,'tobytes') else '?'}", flush=True)
        dev.requeue_buffer(buf)
    else:
        print(f"buf {i}: TIMEOUT", flush=True)

dev.stop_stream()
system.destroy_device(dev)
print("DONE", flush=True)
