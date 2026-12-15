"""List PTP/IEEE1588-related GenICam nodes on the first Lucid camera."""
from arena_api.system import system

infos = system.device_infos
if not infos:
    print("No devices found")
    raise SystemExit(1)

devs = system.create_device(infos[0])
dev = devs[0] if isinstance(devs, list) else devs
nm = dev.nodemap

PTP_NAMES = [
    "GevIEEE1588", "GevIEEE1588Status", "GevIEEE1588ClockIdentity",
    "GevIEEE1588DataSetUpdate", "GevIEEE1588ModeActive",
    "PtpEnable", "PtpStatus", "PtpClockIdentity", "PtpDataSetUpdate",
    "TimestampTickFrequency", "GevTimestampTickFrequency",
    "DeviceClockSelector", "DeviceClockSource",
    "GevIEEE1588Aim", "GevIEEE1588BestMaster",
    "GevIEEE1588PortState", "GevIEEE1588LeapPending",
]

for name in PTP_NAMES:
    try:
        n = nm.get_node(name)
        try:
            print(f"  {name} = {n.value}")
        except Exception:
            print(f"  {name} = <present, value unreadable>")
    except Exception:
        pass

system.destroy_device(dev)
