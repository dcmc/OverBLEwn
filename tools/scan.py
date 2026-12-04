#!/usr/bin/env python3
"""List nearby devices that advertise Tuya's Bluetooth service data.

The light shows up with the name 'TY'.  Pass the address to the other
tools.
"""

import asyncio

from bk_ble import find_tuya_lights


async def main():
    devices = await find_tuya_lights(10.0)
    for address, (name, rssi) in sorted(devices.items(), key=lambda item: -item[1][1]):
        print(f"{address}  name {name!r}  signal {rssi} dBm")


if __name__ == "__main__":
    asyncio.run(main())
