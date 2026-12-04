#!/usr/bin/env python3
"""Read a flash range of the light into a file.

Each read fetches 20 bytes through the flash driver, about 55 bytes a
second; the 64 KiB settings store takes about 20 minutes.  Connections are
re-made every 20 seconds (the light ends them after about 30 seconds).
When the range is complete, every 1536-byte block of it is read again as
a sum and compared with the file.

The settings stores of a light hold its Wi-Fi credentials and device
keys.  Keep the output private and delete it from the Bluetooth host when
you are done with it.

Needs the resident stub on the current boot (install_stub.py).
"""

import argparse
import asyncio
import os
from pathlib import Path

import firmwares
from bk_ble import BLOCK, CMD_CHECKSUM, InstallFailed, Session


async def dump(session, start, size, out):
    size = (size + BLOCK - 1) // BLOCK * BLOCK       # whole verification blocks only
    done = out.stat().st_size if out.exists() else 0
    if done > size:
        raise InstallFailed(f"{out} is larger than the requested range")
    done -= done % 20
    if done and done < out.stat().st_size:
        os.truncate(out, done)                    # drop a partial trailing read
    print(f"reading {size} bytes from {start:#x} into {out}"
          f"{' (resuming at %d)' % done if done else ''}", flush=True)
    with out.open("ab") as f:
        while done < size:
            n = min(20, size - done)
            data = await session.run(lambda l: l.readmem(start + done, (n + 3) // 4))
            f.write(data[:n])
            f.flush()
            done += n
            if done % 0x1000 < 20 or done == size:
                print(f"  {done}/{size} bytes", flush=True)

    image = out.read_bytes()
    bad = [off for off in range(0, size, BLOCK)
           if await session.run(lambda l: l.result(CMD_CHECKSUM, start + off))
           != sum(image[off:off + BLOCK]) & 0xFFFFFFFF]
    if bad:
        raise InstallFailed(f"blocks at {[hex(o) for o in bad]} do not match their sums; "
                            "the file may be incomplete")
    print(f"verified: every 1536-byte sum of {size} bytes matches the file", flush=True)
    return 0


async def run(args):
    start = int(args.start, 0)
    size = int(args.size, 0)
    out = Path(args.out)
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    os.close(fd)                                    # created private, even on resume
    session = Session(args.address, firmwares.load(args.firmware))
    try:
        await session.run(lambda l: l.reload())     # the standard stage 2, in case a variant is loaded
        return await dump(session, start, size, out)
    except InstallFailed as exc:
        print(f"FAILED: {exc}; {session.connections} connections, {session.writes} writes", flush=True)
        return 1
    finally:
        await session.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("address", help="Bluetooth address of the light")
    parser.add_argument("start", help="first flash address, e.g. 0x1EE000")
    parser.add_argument("size", help="bytes to read, e.g. 0x10000")
    parser.add_argument("out", help="output file (appended to if it exists)")
    firmwares.add_argument(parser)
    args = parser.parse_args()
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
