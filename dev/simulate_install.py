#!/usr/bin/env python3
"""Offline test of the image installer.

Runs the install logic from install_kickstart.py against a fake light in
memory, twice:

  - with a write that silently fails once in the body of the image and
    once in the header sector;
  - with the link ending in the middle of several steps.

The fake light's flash starts erased, except for a program area whose block
sums are those of firmware 1.5.21, so that the installer's check of the
firmware passes.  In both runs the image must end up in the staging area
byte for byte, with nothing outside it changed.  No device is contacted
and no Bluetooth adapter is needed.

Run it from the tools directory:

    python ../dev/simulate_install.py
"""

import asyncio
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import bk_ble
import firmwares
import install_kickstart as installer

OTA_START, SECTOR, BLOCK = firmwares.load(firmwares.DEFAULT).staging_start, installer.SECTOR, installer.BLOCK

class FakeLight:
    """A light that answers commands from a bytearray, with a link that
    can be made to end at chosen steps."""

    def __init__(self, flash, dropped, session):
        self.flash, self.dropped, self.session = flash, dropped, session
        self.firmware = session.firmware
        self.writes = 0

    async def reload(self, stage2=None):
        pass

    async def command(self, cmd, address=0, count=0, data=b""):
        self.writes += 1
        if cmd == bk_ble.CMD_WRITE:
            if address - OTA_START in self.dropped:
                self.dropped.discard(address - OTA_START)     # fails once, then works
            else:
                self.flash[address:address + count] = data

    async def readmem(self, address, words=5):
        return bytes(self.flash[address:address + words * 4])

    async def result(self, cmd, address=0, count=0, data=b""):
        self.session.operations += 1
        if self.session.operations in self.session.link_ends_at:
            self.session.link_ends_at.discard(self.session.operations)
            self.session.client.is_connected = False
            raise bk_ble.BleakError("not connected")
        await self.command(cmd, address, count, data)
        if cmd == bk_ble.CMD_ERASE:
            self.flash[address:address + SECTOR] = b"\xff" * SECTOR
            return 0
        if cmd == bk_ble.CMD_CHECKSUM:
            return sum(self.flash[address:address + BLOCK]) & 0xFFFFFFFF
        return 0

class FakeSession(bk_ble.Session):
    """A Session that connects to a FakeLight instead of a device."""

    def __init__(self, flash, dropped, link_ends_at):
        super().__init__("fake", firmwares.load(firmwares.DEFAULT), limit=0)   # limit 0: a new connection for every step
        self.flash, self.dropped, self.link_ends_at = flash, dropped, set(link_ends_at)
        self.operations = 0

    async def connect(self):
        await self.close()
        self.client = type("Client", (), {})()
        self.client.is_connected = True
        self.light = FakeLight(self.flash, self.dropped, self)
        self.connections += 1

async def main():
    rng = random.Random(7)
    image = b"RBL\x00" + bytes(rng.getrandbits(8) for _ in range(397984 - 4))
    _, sectors = installer.plan(image)
    dropped = {sectors[40][3][0], sectors[0][2][0]}       # one piece in the body, one in the header sector
    passed = 0
    for name, link_ends_at in (("with dropped writes", set()), ("with the link ending mid-step", {5, 60, 400, 1500, 2100})):
        session = FakeSession(bytearray(b"\xff" * 0x200000), dropped, link_ends_at)
        reference = session.firmware.reference                       # a program area with the firmware's block sums
        for index, want in enumerate(reference["sums"]):             # bytes that add up to each block's sum
            offset = reference["base"] + index * BLOCK
            share, extra = divmod(want, BLOCK)
            session.flash[offset:offset + BLOCK] = bytes([share + 1] * extra + [share] * (BLOCK - extra))
        rc = await installer.install(session, image, do_reset=False)
        data, _ = installer.plan(image)
        flash = session.flash
        ok = (bytes(flash[OTA_START:OTA_START + len(data)]) == data
              and flash[OTA_START - 16:OTA_START] == b"\xff" * 16
              and bytes(flash[OTA_START + len(data):OTA_START + 0xA6000]) == b"\xff" * (0xA6000 - len(data)))
        passed += bool(ok and rc == 0)
        print(f"== {name}: image in place and nothing else changed: {ok}; {session.connections} connections")
    print(f"{passed}/2 simulations passed")
    return 0 if passed == 2 else 1

if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
