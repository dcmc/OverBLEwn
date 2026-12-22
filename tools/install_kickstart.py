#!/usr/bin/env python3
"""Write an ESPHome kickstart image to the light's download partition,
verify it, and (only with --reset) reboot the light.

Needs the resident stub on the current boot (install_stub.py).  Name the
firmware the light runs with --firmware: the image goes to the staging area
through the program images of that firmware, and before anything is erased
the light's program area is compared with public flash dumps of the firmware.
The run stops if they differ.

The image is the release file named kickstart-<chip>-tuya-<date>.ota.ug.bin
from the esphome-kickstart project.  Only the BK7231N build was tested.

For a firmware that has not been run on a light (a beta), the script asks
for confirmation before it erases anything, unless --yes is given.

Steps:

  ERASE   every 4 KiB sector the image touches, each must return 0
  WRITE   the inner RBL of the image in pieces of at most 224 bytes that
          never straddle a sector.  The image is padded to a whole number
          of checksum blocks with 0xFF, which is how erased flash reads.
  VERIFY  byte sums read back through the flash driver in 1536-byte blocks
          against sums computed here.  A block that differs has its sector
          erased and rewritten once.  Then the run stops.
  RESET   only with --reset

The sector holding the image header is written last, after the rest has
been verified.  An interrupted run therefore leaves nothing in the download
partition that the boot loader would install.

Writing the header sector is the point of no return: from then on the boot
loader installs the image on the next start, with or without --reset.
"""

import argparse
import asyncio
import hashlib
import struct
from pathlib import Path

import firmwares
from bk_ble import (FINGERPRINT_STEP, Session, InstallFailed, CMD_ERASE, CMD_WRITE, CMD_CHECKSUM,
                   check_firmware)

UG_SHA256 = "30e87e73e2b7e2e42dbbd5e032bb24d5492d8c2e309d1254f3506c260e2f8443"
RBL_SHA256 = "0416d8592ea66fc49d1abbe0ab152e9dc1466ff2091e4b826279fda6a1e622ef"
SECTOR = 0x1000
PIECE = 224                       # data bytes per command write (the stub's limit)
BLOCK = 0x600                     # bytes per checksum block (the stub always sums 1536)


class FirmwareMismatch(InstallFailed):
    """The light's program area differs from public dumps of the firmware named."""


def extract_rbl(ug_path):
    """The inner RBL of a kickstart UG file, after checking both known hashes."""
    ug = ug_path.read_bytes()
    if hashlib.sha256(ug).hexdigest() != UG_SHA256:
        raise ValueError("UG image SHA-256 mismatch: this is not the tested release file "
                          f"(expected {UG_SHA256[:12]}...)")
    if ug[:4] != b"\x55\xaa\x55\xaa" or ug[28:32] != b"\xaa\x55\xaa\x55":
        raise ValueError("invalid Tuya UG wrapper")
    size, checksum, header_checksum = struct.unpack_from(">III", ug, 16)
    rbl = ug[32:]
    if size != len(rbl) or checksum != sum(rbl) & 0xFFFFFFFF:
        raise ValueError("UG payload size or checksum mismatch")
    if header_checksum != sum(ug[:24]) & 0xFFFFFFFF:
        raise ValueError("UG wrapper checksum mismatch")
    if rbl[:4] != b"RBL\x00":
        raise ValueError("not a BK7231N RBL")
    if hashlib.sha256(rbl).hexdigest() != RBL_SHA256:
        raise ValueError("inner RBL SHA-256 mismatch")
    return rbl


def plan(image):
    pad = (-len(image)) % BLOCK
    data = image + b"\xff" * pad
    count = (len(data) + SECTOR - 1) // SECTOR
    sectors = [[(off, data[off:min(off + PIECE, s * SECTOR + SECTOR)])
               for off in range(s * SECTOR, min((s + 1) * SECTOR, len(data)), PIECE)]
              for s in range(count)]
    return data, sectors


async def install(session, image, do_reset, on_header=None, on_reset=None):
    """Erase, write and verify the image over `session`. `on_header` is called
    just before the header sector is written, which is the point of no return;
    a caller can use it to tell a failure before that point from one after.
    With `do_reset`, `on_reset` is called with True if the link dropped after
    the reset, False if the reset could not be sent or the link stayed up."""
    firmware = session.firmware
    start = firmware.staging_start
    data, sectors = plan(image)
    pieces = sum(len(s) for s in sectors)
    blocks = (len(data) + BLOCK - 1) // BLOCK
    print(f"image {len(image)} bytes (padded {len(data)}); {len(sectors)} sectors; "
          f"{pieces} write commands; {blocks} checksum blocks", flush=True)

    def sector_range(off):
        return range(off // SECTOR, (off + BLOCK - 1) // SECTOR + 1)

    async def erase(sector):
        """Erase one image sector; the flash driver must report success."""
        rc = await session.run(lambda l: l.result(CMD_ERASE, start + sector * SECTOR))
        if rc != 0:
            raise InstallFailed(f"erase of sector {sector} returned {rc}")

    async def write(sector, check):
        """Write one sector's pieces; with `check`, read the result of its last write."""
        for n, (off, piece) in enumerate(sectors[sector]):
            if check and n == len(sectors[sector]) - 1:
                rc = await session.run(lambda l: l.result(CMD_WRITE, start + off, len(piece), piece))
            else:
                await session.run(lambda l: l.command(CMD_WRITE, start + off, len(piece), piece))
                rc = 0
            if rc != 0:
                raise InstallFailed(f"write at offset {off:#x} returned {rc}")

    async def verify(offs):
        """The offsets among `offs` of blocks whose sum differs from the image."""
        bad = []
        for off in offs:
            got = await session.run(lambda l: l.result(CMD_CHECKSUM, start + off))
            if got != sum(data[off:off + BLOCK]) & 0xFFFFFFFF:
                bad.append(off)
        return bad

    await session.run(lambda l: l.reload())                 # make sure the standard stage 2 is in place

    bad = await check_firmware(session)
    checked = firmware.blocks_checked(FINGERPRINT_STEP)
    if bad:
        raise FirmwareMismatch(f"the light does not run firmware {firmware.version}: {len(bad)} of {checked} sampled "
                               "blocks of its program area differ from public dumps of that firmware. Nothing was erased.")
    print(f"the light runs firmware {firmware.version}: all {checked} sampled blocks of the program area match "
          "public dumps of that firmware", flush=True)

    for sector in range(len(sectors)):
        await erase(sector)
        if sector % 16 == 15 or sector == len(sectors) - 1:
            print(f"erased {sector + 1}/{len(sectors)} sectors", flush=True)

    for sector in range(1, len(sectors)):                   # the header sector (0) comes last
        await write(sector, check=sector % 10 == 0)
        if sector % 16 == 15 or sector == len(sectors) - 1:
            print(f"wrote sectors 1..{sector} of {len(sectors)}", flush=True)

    bad = await verify([off for off in range(0, len(data), BLOCK) if off >= SECTOR])
    if bad:
        rewritten = {s for b in bad for s in sector_range(b)}
        print(f"the body differs in blocks at {[hex(o) for o in bad]}; "
              f"rewriting sectors {sorted(rewritten)} once", flush=True)
        for s in sorted(rewritten):
            await erase(s)
            await write(s, check=True)
        again = [o for o in range(0, len(data), BLOCK) if o >= SECTOR and rewritten & set(sector_range(o))]
        if await verify(again):
            raise InstallFailed("the image body still differs after one rewrite")
    print(f"body verified: {sum(1 for o in range(0, len(data), BLOCK) if o >= SECTOR)} blocks match", flush=True)

    if on_header is not None:
        on_header()
    await write(0, check=True)                              # point of no return
    header_blocks = list(range(0, SECTOR, BLOCK))            # blocks starting in the header sector
    bad = await verify(header_blocks)
    if bad:
        await erase(0)
        await write(0, check=True)
        if await verify(header_blocks):
            raise InstallFailed("the header sector still differs after one rewrite")
    magic = await session.run(lambda l: l.readmem(start, 1))
    if magic != b"RBL\x00":
        raise InstallFailed(f"the staged image starts with {magic.hex()}, not the RBL magic")
    print(f"verified: all {(len(data) + BLOCK - 1) // BLOCK} blocks of {len(data)} bytes match; "
          f"the header is in place", flush=True)

    if do_reset:
        dropped = False
        try:
            dropped = await session.reset()
        except InstallFailed as exc:
            print(f"the reset could not be sent ({exc}). The image is in place and the boot loader installs it "
                  "on the next start; power-cycle the light when ready.", flush=True)
        else:
            if dropped:
                print("reset sent. The boot loader installs the staged image on this boot. "
                      "Leave the light powered on.", flush=True)
            else:
                print("reset command sent, but the link did not drop within 10 seconds. The image is in place; "
                      "power-cycle the light if it does not restart.", flush=True)
        if on_reset is not None:
            on_reset(dropped)
    else:
        print("reset NOT sent (pass --reset to reboot into the install)", flush=True)
    return 0


async def run(args):
    image = extract_rbl(args.image)
    firmware = firmwares.load(args.firmware)
    if firmware.beta and not args.yes:
        print("Writing the kickstart replaces the light's firmware for good. Type 'yes' to go on: ", end="", flush=True)
        if input().strip().lower() != "yes":
            print("nothing was changed")
            return 1
    session = Session(args.address, firmware)
    try:
        return await install(session, image, args.reset)
    except InstallFailed as exc:
        print(f"FAILED: {exc}; {session.connections} connections, {session.writes} writes sent", flush=True)
        return 1
    finally:
        await session.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("address", help="Bluetooth address of the light")
    parser.add_argument("--image", required=True, type=Path, help="kickstart .ota.ug.bin file")
    parser.add_argument("--dry-run", action="store_true", help="check the image and print the plan only")
    parser.add_argument("--reset", action="store_true", help="reboot after a verified write")
    parser.add_argument("--yes", action="store_true", help="do not ask for confirmation on a firmware that is a beta")
    firmwares.add_argument(parser)
    args = parser.parse_args()
    firmware = firmwares.load(args.firmware)
    if firmware.beta and not args.yes:
        print(firmware.notice, flush=True)
    if args.dry_run:
        image = extract_rbl(args.image)
        data, sectors = plan(image)
        print(f"image {len(image)} bytes (padded {len(data)}); {len(sectors)} sectors; "
              f"{sum(len(s) for s in sectors)} write commands; {(len(data) + BLOCK - 1) // BLOCK} checksum blocks")
        return 0
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
