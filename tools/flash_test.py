#!/usr/bin/env python3
"""Test flash access on the light through the resident stub.

Needs the stub on the current boot (install_stub.py).  The script first
checks that the light runs the firmware it was given with --firmware: it
compares sums of blocks of the program area with public flash dumps of
that firmware.  It then loads stage 2 again, reads the first bytes of the
staging area and of its last sector through the flash driver, and runs
one erase / write / read-back / erase cycle on the last sector
(0x1CF000).  Eight bytes are written and the sector is erased again, so
nothing remains on the flash.

Every read must show erased bytes except the read-back, which must be the
written text.

This is the step that shows the chain works on a light. Run it before
anything that stays on the flash.
"""

import argparse
import asyncio

import firmwares
from bk_ble import (FINGERPRINT_STEP, CMD_ERASE, CMD_WRITE, InstallFailed, Session,
                   check_firmware)


async def test(session, firmware):
    """Run the flash test over an existing session. Returns 0 when the read-back
    matched, 3 when the light does not run the declared firmware, and 1 when
    the read-back differs. Raises InstallFailed when the stub cannot be kept."""
    sector = firmware.test_sector
    bad = await check_firmware(session)
    checked = firmware.blocks_checked(FINGERPRINT_STEP)
    if bad:
        print(f"The light does not run firmware {firmware.version}: {len(bad)} of {checked} sampled "
              "blocks of the program area differ from public dumps of that firmware.", flush=True)
        return 3
    print(f"the light runs firmware {firmware.version}: all {checked} sampled blocks of the program "
          "area match public dumps of that firmware", flush=True)

    await session.run(lambda l: l.reload())
    print("stage 2 loaded", flush=True)

    start = firmware.staging_start
    print(f"staging area start {start:#x}: {(await session.run(lambda l: l.readmem(start, 2))).hex()}")
    print(f"test sector {sector:#x} before:  {(await session.run(lambda l: l.readmem(sector, 2))).hex()}")

    rc = await session.run(lambda l: l.result(CMD_ERASE, sector))
    print(f"erase {sector:#x}: result {rc}")
    print(f"  after erase: {(await session.run(lambda l: l.readmem(sector, 2))).hex()}")

    rc = await session.run(lambda l: l.result(CMD_WRITE, sector + 0x10, 8, b"NOVOTEST"))
    print(f"write 8 bytes at {sector + 0x10:#x}: result {rc}")
    back = await session.run(lambda l: l.readmem(sector + 0x10, 2))
    print(f"  read back:  {back.hex()} ({'OK' if back == b'NOVOTEST' else 'MISMATCH'})")

    rc = await session.run(lambda l: l.result(CMD_ERASE, sector))
    print(f"final erase {sector:#x}: result {rc}")
    print(f"  now:        {(await session.run(lambda l: l.readmem(sector + 0x10, 2))).hex()}")
    return 0 if back == b"NOVOTEST" else 1


async def run(address, firmware):
    session = Session(address, firmware)
    try:
        return await test(session, firmware)
    except InstallFailed as exc:
        print(f"FAILED: {exc}; {session.connections} connections, {session.writes} writes", flush=True)
        return 1
    finally:
        await session.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("address", help="Bluetooth address of the light")
    firmwares.add_argument(parser)
    args = parser.parse_args()
    firmware = firmwares.load(args.firmware)
    if firmware.notice:
        print(firmware.notice, flush=True)
    return asyncio.run(run(args.address, firmware))


if __name__ == "__main__":
    raise SystemExit(main())
