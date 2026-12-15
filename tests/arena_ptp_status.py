"""Check PTP status on all Lucid cameras — run inside the container or on the vehicle."""
import sys
sys.path.insert(0, '/opt/ArenaSDK_Linux_x64/OutputDirectory/Linux/Miniconda3/envs/lucid_env/lib/python3.12/site-packages')
from arena_api.system import system

NODES = [
    "GevIEEE1588", "GevIEEE1588Status", "GevIEEE1588GrandmasterIdentity",
    "GevIEEE1588BestMasterClockIdentity", "GevIEEE1588ClockIdentity",
    "GevIEEE1588Domain", "GevIEEE1588PortState", "GevIEEE1588Profile",
    "GevIEEE1588MasterOffset", "GevIEEE1588MeanDelay",
    "TimestampTickFrequency", "GevTimestampTickFrequency",
]

infos = system.device_infos
print(f"{len(infos)} device(s) found")
for info in infos:
    devs = system.create_device(info)
    dev = devs[0] if isinstance(devs, list) else devs
    nm = dev.nodemap
    print(f"\n  serial={info['serial']} ip={info['ip']} model={info['model']}")
    for name in NODES:
        try:
            n = nm.get_node(name)
            try:
                print(f"    {name} = {n.value}")
            except Exception:
                print(f"    {name} = <present, unreadable>")
        except Exception:
            pass
    system.destroy_device(dev)
