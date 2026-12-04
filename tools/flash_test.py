#!/usr/bin/env python3
"""Test flash access on the light through the resident stub.

Needs the stub on the current boot (install_stub.py).  The script loads
stage 2 again, reads the first bytes of the download partition and of its
last sector through the flash driver, then runs one erase / write /
read-back / erase cycle on the last sector (0x1CF000).  Eight bytes are
written and the sector is erased again, so nothing remains on the flash.

Every read must show erased bytes except the read-back, which must be the
written text.
"""

import argparse
import asyncio

from bleak import BleakClient

from bk_ble import CMD_ERASE, CMD_WRITE, Light, NOTIFY_UUID, OTA_START, STAGE2, TEST_SECTOR


async def run(address, sector):
    stage2 = STAGE2.read_bytes()
    async with BleakClient(address, timeout=15) as client:
        light = Light(client)
        await client.start_notify(NOTIFY_UUID, lambda _s, d: light.notifications.append(bytes(d)))

        try:
            await light.reply()
        except Exception as exc:
            print(f"no reply to a normal request ({type(exc).__name__}); the stub is not active on this boot. "
                  "Run install_stub.py after a power cycle.")
            return 2
        await light.reload(stage2)
        print("stage 2 loaded")

        print(f"download partition start {OTA_START:#x}: {(await light.readmem(OTA_START, 2)).hex()}")
        print(f"test sector {sector:#x} before:  {(await light.readmem(sector, 2)).hex()}")

        rc = await light.result(CMD_ERASE, sector)
        print(f"erase {sector:#x}: result {rc}")
        print(f"  after erase: {(await light.readmem(sector, 2)).hex()}")

        rc = await light.result(CMD_WRITE, sector + 0x10, 8, b"NOVOTEST")
        print(f"write 8 bytes at {sector + 0x10:#x}: result {rc}")
        back = await light.readmem(sector + 0x10, 2)
        print(f"  read back:  {back.hex()} ({'OK' if back == b'NOVOTEST' else 'MISMATCH'})")

        rc = await light.result(CMD_ERASE, sector)
        print(f"final erase {sector:#x}: result {rc}")
        print(f"  now:        {(await light.readmem(sector + 0x10, 2)).hex()}")
        return 0 if back == b"NOVOTEST" else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("address", help="Bluetooth address of the light")
    parser.add_argument("--sector", type=lambda v: int(v, 0), default=TEST_SECTOR,
                        help=f"sector to test (default {TEST_SECTOR:#x}, the last of the download partition)")
    args = parser.parse_args()
    return asyncio.run(run(args.address, args.sector))


if __name__ == "__main__":
    raise SystemExit(main())
