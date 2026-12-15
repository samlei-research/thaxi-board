from arena_api.system import system
ds = system.devices
print(f"devices: {len(ds)}")
for d in ds:
    print(f"  serial={d.serial} ip={d.ip} model={d.model}")
