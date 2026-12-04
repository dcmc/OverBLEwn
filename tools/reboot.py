#!/usr/bin/env python3
"""Reboot the light through the resident stub.

Needs the stub on the current boot (install_stub.py).  The script first
asks the stub for the first bytes of the erased test sector; only the stub
can answer that, so a light that was power-cycled is left alone.

The stub calls the stock software reset.  On the restart the boot loader
checks the download partition and installs a valid image found there.  Do
not power-cycle the light while the boot loader is copying the image.
"""

import argparse
import asyncio

from bleak import BleakClient
from bleak.exc import BleakError

import firmwares
from bk_ble import CMD_RESET, Light, NOTIFY_UUID


async def run(address, firmware):
    async with BleakClient(address, timeout=15) as client:
        light = Light(client, firmware)
        await client.start_notify(NOTIFY_UUID, lambda _s, d: light.notifications.append(bytes(d)))
        got = await light.readmem(firmware.test_sector, 5)
        if got != b"\xff" * 20:
            print("the stub does not answer. If the light was power-cycled, run install_stub.py first.")
            return 2
        try:
            await light.command(CMD_RESET)
        except BleakError:
            pass                                         # the light reboots before it can answer
        print("reset command sent")
        for _ in range(40):                               # the link should drop as the light reboots
            await asyncio.sleep(0.25)
            if not client.is_connected:
                print("link dropped: the light is rebooting")
                return 0
        print("the link is still up after 10 seconds; the reset may not have run")
        return 1


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("address", help="Bluetooth address of the light")
    firmwares.add_argument(parser)
    args = parser.parse_args()
    return asyncio.run(run(args.address, firmwares.load(args.firmware)))


if __name__ == "__main__":
    raise SystemExit(main())
