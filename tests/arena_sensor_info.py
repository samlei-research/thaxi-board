import sys
sys.path.insert(0, '/opt/ArenaSDK_Linux_x64/OutputDirectory/Linux/Miniconda3/envs/lucid_env/lib/python3.12/site-packages')
from arena_api.system import system

infos = system.device_infos
d = infos[0]
dev = system.create_device(d)
if isinstance(dev, list):
    dev = dev[0]
nm = dev.nodemap

for name in ["SensorWidth", "SensorHeight", "Width", "Height", "WidthMax", "HeightMax",
             "OffsetX", "OffsetY", "OffsetXMax", "OffsetYMax",
             "PixelFormat", "PayloadSize", "DeviceModelName", "DeviceSerialNumber"]:
    try:
        n = nm.get_node(name)
        print(f"{name}: value={n.value} min={getattr(n,'min',None)} max={getattr(n,'max',None)}")
    except Exception as e:
        print(f"{name}: {e}")

system.destroy_device(dev)
