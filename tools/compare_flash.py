#!/usr/bin/env python3
"""Compare the program area of the light with a reference, block by block.

Reads the area through the resident stub in 1536-byte blocks, as sums,
and compares each sum with the sum of the same block of the reference.

  reference file       the blocks of a file, from --base in the light's
                       flash (default 0x11000, the start of the program area)
  no file              the reference is the firmware's profile: the sums of
                       public flash dumps of that firmware, for the whole
                       program area

Use it to confirm that a light runs the firmware you expect before you
change anything.  Every block must match.  The other tools check a sample
of the same blocks; this one compares all of them.

Needs the resident stub on the current boot (install_stub.py).
"""

import argparse
import asyncio
from pathlib import Path

import firmwares
from bk_ble import CMD_CHECKSUM, InstallFailed, Session

BLOCK = 0x600


async def run(address, firmware, reference, base):
    if reference is None:
        base, sums = firmware.reference["base"], firmware.reference["sums"]
        what = f"public flash dumps of firmware {firmware.version}"
    else:
        whole = reference.read_bytes()
        sums = [sum(whole[off:off + BLOCK]) for off in range(0, BLOCK * (len(whole) // BLOCK), BLOCK)]
        what = str(reference)
    session = Session(address, firmware)
    try:
        mismatches = 0
        print(f"comparing {len(sums)} blocks of 1536 bytes from {base:#x} with {what}", flush=True)
        for index, want in enumerate(sums):
            offset = base + index * BLOCK
            got = await session.run(lambda l, o=offset: l.result(CMD_CHECKSUM, o))
            if got != want & 0xFFFFFFFF:
                mismatches += 1
                print(f"  {offset:#09x}..{offset + BLOCK:#09x}: light {got:#010x} reference {want & 0xFFFFFFFF:#010x} "
                      "MISMATCH", flush=True)
            if (index + 1) % 100 == 0:
                print(f"  compared {index + 1}/{len(sums)} blocks, {mismatches} mismatches", flush=True)
        print(f"\n{len(sums) * BLOCK} bytes compared in {len(sums)} blocks; {mismatches} mismatches")
        return 0 if mismatches == 0 else 1
    except InstallFailed as exc:
        print(f"FAILED: {exc}; {session.connections} connections, {session.writes} writes", flush=True)
        return 1
    finally:
        await session.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("address", help="Bluetooth address of the light")
    parser.add_argument("reference", nargs="?", type=Path, help="file holding the expected bytes")
    parser.add_argument("--base", type=lambda v: int(v, 0), default=0x11000,
                        help="flash address of the file's first byte (default 0x11000)")
    firmwares.add_argument(parser)
    args = parser.parse_args()
    firmware = firmwares.load(args.firmware)
    if firmware.notice:
        print(firmware.notice, flush=True)
    return asyncio.run(run(args.address, firmware, args.reference, args.base))


if __name__ == "__main__":
    raise SystemExit(main())
