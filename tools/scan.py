#!/usr/bin/env python3
"""List nearby Bluetooth devices and identify the Tuya interface they advertise.

Only lights with the older A201/1910 interface are candidates for the
BK7231N tools. Their firmware must still be confirmed before installation.
"""

import asyncio

from bk_ble import find_tuya_lights, tuya_interface


async def main():
    devices = await find_tuya_lights(10.0, include_services=True)
    for address, (name, rssi, services) in sorted(devices.items(), key=lambda item: -item[1][1]):
        kind = tuya_interface(services)
        if kind == "FD50":
            interface = "FD50 (different interface; current installer unsupported)"
        elif kind == "A201":
            interface = "A201 (check firmware before installing)"
        else:
            interface = "unknown interface"
        print(f"{address}  name {name!r}  signal {rssi} dBm  {interface}")


if __name__ == "__main__":
    asyncio.run(main())
