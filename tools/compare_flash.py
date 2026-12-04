#!/usr/bin/env python3
"""Compare a flash range of the light with a reference file.

Reads the range through the resident stub in 1536-byte blocks, as sums,
and compares each with the sum of the same bytes of the file.  The file's
first byte is taken to be at --base in the light's flash (default 0x11000,
the start of the program area).  Only whole blocks are compared.

Use it to confirm that a light runs the firmware you expect before you
change anything.  For firmware 1.5.21, compare the program area with the
same bytes of a public 2 MB flash dump: all blocks must match.

Needs the resident stub on the current boot (install_stub.py).
"""

import argparse
import asyncio
from pathlib import Path

from bleak import BleakClient

from bk_ble import CMD_CHECKSUM, Light, NOTIFY_UUID, STAGE2

BLOCK = 0x600


async def run(address, reference, base):
    whole = reference.read_bytes()
    ref = whole[:BLOCK * (len(whole) // BLOCK)]
    async with BleakClient(address, timeout=15) as client:
        light = Light(client)
        await client.start_notify(NOTIFY_UUID, lambda _s, d: light.notifications.append(bytes(d)))
        try:
            await light.reply()
        except Exception as exc:
            print(f"no reply to a normal request ({type(exc).__name__}); the stub is not active on this boot. "
                  "Run install_stub.py after a power cycle.")
            return 2
        await light.reload(STAGE2.read_bytes())
        mismatches = 0
        for off in range(0, len(ref), BLOCK):
            want = sum(ref[off:off + BLOCK]) & 0xFFFFFFFF
            got = await light.result(CMD_CHECKSUM, base + off)
            ok = got == want
            mismatches += not ok
            print(f"  {base + off:#09x}..{base + off + BLOCK:#09x}: "
                  f"light {got:#010x} file {want:#010x} {'OK' if ok else 'MISMATCH'}", flush=True)
        print(f"\n{len(ref)} bytes compared in {len(ref) // BLOCK} blocks; {mismatches} mismatches")
        return 0 if mismatches == 0 else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("address", help="Bluetooth address of the light")
    parser.add_argument("reference", type=Path, help="file holding the expected bytes")
    parser.add_argument("--base", type=lambda v: int(v, 0), default=0x11000,
                        help="flash address of the file's first byte (default 0x11000)")
    args = parser.parse_args()
    return asyncio.run(run(args.address, args.reference, args.base))


if __name__ == "__main__":
    raise SystemExit(main())
