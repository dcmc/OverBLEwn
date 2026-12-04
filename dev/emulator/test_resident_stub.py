#!/usr/bin/env python3
"""Offline check of the resident program the tools install, against one firmware image.

The program is the one in tools/stub.S. Every write goes through the real
Bluetooth access callback of the image, with the write value placed where
the Bluetooth stack puts it. Three things are stopped at their entry and
modelled instead of being run:

  - the stock Bluetooth callback, which stands in for the receive path:
    before the program exists, a write is decoded by the image's real
    packet decoder, and that is what is run for it;
  - the raw flash read, write and erase routines;
  - the reboot routine.

The bytes sent are built by the tools' own functions in tools/bk_ble.py.
No light is contacted.

  python dev/emulator/test_resident_stub.py <app.bin> --profile 1.5.21
"""

import argparse
import hashlib
import importlib.util
import json
import struct
import sys
from pathlib import Path

from unicorn import Uc, UcError, UC_ARCH_ARM, UC_MODE_THUMB, UC_HOOK_CODE
from unicorn.arm_const import (UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1,
                               UC_ARM_REG_R2, UC_ARM_REG_SP)

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "dev"))
import bk_ble  # noqa: E402
import fwtool  # noqa: E402
import locate  # noqa: E402

ROM = 0x10000
RAM = 0x3F0000
HEAP = 0x418000                    # the two receive blocks, built by hand as the allocator makes them
PACKET_BUFFER = 0x41A000           # the 0x808-byte buffer the firmware decodes into
VALUE = 0x481000
MBUF = 0x483000
CTXT = 0x483100
STACK = 0x48F000
STOP = 0x200000


class Light:
    """One firmware image with the stub installed in it."""

    def __init__(self, image, profile, stage1, stage2):
        self.profile, self.stage1, self.stage2 = profile, stage1, stage2
        self.uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
        uc = self.uc
        uc.mem_map(ROM, (len(image) + 0xFFF) & ~0xFFF)
        uc.mem_write(ROM, image)
        uc.mem_map(RAM, 0xA0000)
        uc.mem_map(STOP, 0x1000)
        uc.mem_write(profile["callback_slot"] - 0x40, b"\xA5" * 0x400)   # a pattern around the callback slot
        self.fragment = HEAP
        self.state = HEAP + 28
        self.put(HEAP - 4, 28)
        uc.mem_write(HEAP + 23, b"\x55")
        self.put(self.state - 4, 32)
        uc.mem_write(self.state + 27, b"\x55")           # the guard is the last byte of each block
        self.put(self.state + 0x14, self.fragment)          # where a decoded fragment is copied to
        self.put(profile["state_variable"], self.state)
        self.put(profile["packet_variable"], PACKET_BUFFER)
        self.put(profile["callback_slot"], profile["stock_callback"] | 1)
        uc.mem_write(profile["marker"], b"StockMetadata\0".ljust(22, b"\0"))
        self.pending = None
        self.stock_calls, self.flash_calls, self.resets = [], [], []
        for name in ("stock_callback", "flash_read", "flash_write", "flash_erase", "reboot"):
            self.hook(profile[name], name)

    def put(self, address, value):
        self.uc.mem_write(address, struct.pack("<I", value))

    def get(self, address):
        return struct.unpack("<I", self.uc.mem_read(address, 4))[0]

    def bytes(self, address, count):
        return bytes(self.uc.mem_read(address, count))

    def hook(self, address, name):
        def stop(uc, _address, _size, _user):
            self.pending = name
            uc.emu_stop()
        self.uc.hook_add(UC_HOOK_CODE, stop, begin=address, end=address + 1)

    def run_function(self, address, *args):
        """Run one firmware function on a private stack and return its r0."""
        uc = self.uc
        for register, value in zip((UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2), args):
            uc.reg_write(register, value)
        uc.reg_write(UC_ARM_REG_SP, STACK)
        uc.reg_write(UC_ARM_REG_LR, STOP | 1)
        uc.emu_start(address | 1, STOP, count=200000)
        return uc.reg_read(UC_ARM_REG_R0)

    def decode(self, data, length):
        """The receive path: the image's own decoder, with the state the firmware uses."""
        state = self.get(self.profile["state_variable"])
        return self.run_function(self.profile["decoder"], state, data, length)

    def write(self, value, attribute=0x2B11):
        """One Bluetooth write: its bytes go through the real access callback."""
        uc = self.uc
        data = b"\x12\x03\x00" + value                 # opcode and handle, as the stack strips them
        uc.mem_write(VALUE, b"\0" * (0x400 + len(data)))
        uc.mem_write(VALUE, data)
        uc.mem_write(MBUF, struct.pack("<IHHII", VALUE + 3, 0, len(value), 0, 0))
        uc.mem_write(CTXT, b"\x01\0\0\0" + struct.pack("<I", MBUF))
        uc.reg_write(UC_ARM_REG_R0, 1)                # connection handle
        uc.reg_write(UC_ARM_REG_R1, attribute)
        uc.reg_write(UC_ARM_REG_R2, CTXT)
        uc.reg_write(UC_ARM_REG_SP, STACK - 0x1000)
        uc.reg_write(UC_ARM_REG_LR, STOP | 1)
        self.pending, self.fault = None, None
        pc = self.profile["gatt_callback"] | 1
        try:
            for _ in range(16):
                uc.emu_start(pc, STOP, count=200000)
                if self.pending is None:
                    return True                            # back in the caller without a fault
                pc, sp = uc.reg_read(UC_ARM_REG_LR), uc.reg_read(UC_ARM_REG_SP)
                if not self.serve():
                    return False                         # the reboot routine was reached
                uc.reg_write(UC_ARM_REG_SP, sp)          # the callback's own stack, not the decoder's
            raise AssertionError("a write did not return within 16 intercepted calls")
        except UcError as exc:
            self.fault = f"{exc} at pc={uc.reg_read(UC_ARM_REG_PC):#x}"
            return False

    def serve(self):
        """Model the routine that was entered, and say whether to go on."""
        uc, kind = self.uc, self.pending
        self.pending = None
        if kind == "stock_callback":
            event = uc.reg_read(UC_ARM_REG_R0)
            data = self.get(event + 0x10)
            length = struct.unpack("<H", uc.mem_read(event + 0xC, 2))[0]
            self.stock_calls.append((self.bytes(data, length), self.decode(data, length)))
            uc.reg_write(UC_ARM_REG_R0, 0)
        elif kind in ("flash_read", "flash_write", "flash_erase"):
            args = tuple(uc.reg_read(r) for r in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2))
            self.flash_calls.append((kind, args))
            if kind == "flash_read":
                uc.mem_write(args[1], bytes((0xA0 + i) & 0xFF for i in range(args[2])))
            uc.reg_write(UC_ARM_REG_R0, 0)
        elif kind == "reboot":
            self.resets.append(True)
            return False
        return True


def check(results, condition, label):
    results.append(bool(condition))
    print(("PASS " if condition else "FAIL ") + label)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("image", type=Path)
    parser.add_argument("--profile", default="1.5.21", help="firmware version of the image (default 1.5.21)")
    parser.add_argument("--record", type=Path, help="write the addresses, the stub hashes and the result to this file")
    args = parser.parse_args()
    image = args.image.read_bytes()
    profile = locate.profile(fwtool.Image(image))
    if args.profile == "1.5.21":
        for name, expected in locate.REFERENCE.items():
            assert profile[name] == expected, name               # the tools' own stub images are used
        stage1, stage2 = bk_ble.STAGE1.read_bytes(), bk_ble.STAGE2.read_bytes()
    else:
        stage1, stage2 = build_stubs(profile)
    light = Light(image, profile, stage1, stage2)
    slot = profile["callback_slot"]
    results = []

    # ---- install ------------------------------------------------------------
    bk_ble.TARGET = slot
    writes = [light.write(bk_ble.overflow_packet())]
    check(results, writes[0] and light.get(light.state + 0x14) == slot,
          "the first write aims the copy address at the callback slot and returns")
    writes.append(light.write(b"\x01" + stage1))
    check(results, writes[1] and light.get(slot) == slot + 5, "the second write puts the program's entry in the slot and returns")
    check(results, light.bytes(light.fragment + 23, 1) == b"\x55" and light.bytes(light.state + 27, 1) == b"\x55",
          "both allocation guard bytes are intact")
    check(results, light.bytes(slot, len(stage1)) == stage1, "the second write lays down stage 1 byte for byte")
    writes.append(light.write(b"\x02" + b"\0" * 4 + struct.pack("<I", bk_ble.CMD_LOAD) + stage2))
    check(results, writes[2], "the third write returns without a fault")
    check(results, light.bytes(slot + 0x6C, len(stage2)) == stage2, "the third write lays down stage 2 byte for byte")
    check(results, light.get(light.state + 0x14) == slot + 0x64, "the third write leaves the copy address just above stage 1")
    check(results, light.bytes(slot + 0x5C, 8) == b"\xA5" * 8 and light.bytes(slot + 0xE4, 0x11C) == b"\xA5" * 0x11C,
          "the program writes nothing outside its three pieces")

    # ---- a genuine request through the program -----------------------------
    packet = bk_ble.info_packet(1001)
    before = len(light.stock_calls)
    check(results, light.write(packet), "a device-info request returns without a fault")
    check(results, len(light.stock_calls) == before + 1 and light.stock_calls[-1][0] == packet,
          "the request is handed to the receive path unchanged")
    check(results, light.stock_calls[-1][1] == 0, "the request decodes completely")
    check(results, light.get(light.state + 0x14) == PACKET_BUFFER + 0x700, "the copy address is parked in the packet buffer")
    check(results, light.bytes(PACKET_BUFFER + 0x700, 17) == packet[3:], "the request lands in the packet buffer")
    check(results, light.bytes(slot, len(stage1)) == stage1 and light.bytes(slot + 0x6C, len(stage2)) == stage2,
          "the program is intact after the request")

    # ---- flash commands -----------------------------------------------------
    results_of = lambda: struct.unpack_from("<I", light.bytes(light.profile["marker"], 22), 4)[0]  # noqa: E731
    read = light.write(bk_ble.command(bk_ble.CMD_READ, 0x12A000, 20))
    check(results, read and light.flash_calls[-1] == ("flash_read", (0x12A000, light.profile["marker"], 20)),
          f"read: the raw reader is called with the address, the marker and the count ({light.flash_calls[-1]})")
    check(results, light.bytes(light.profile["marker"], 20) == bytes((0xA0 + i) & 0xFF for i in range(20)),
          "read: the bytes read sit in the marker")
    light.write(bk_ble.command(bk_ble.CMD_ERASE, 0x12B000))
    check(results, light.flash_calls[-1][0] == "flash_erase" and light.flash_calls[-1][1][:2] == (0x12B000, 0x1000),
          f"erase: the raw eraser is called with the address and one sector ({light.flash_calls[-1]})")
    check(results, results_of() == 0, "erase: the result is stored in the marker")
    piece = bytes(range(60))
    light.write(bk_ble.command(bk_ble.CMD_WRITE, 0x12A000 + 0x1000, len(piece), piece))
    address, source, length = light.flash_calls[-1][1]
    check(results, light.flash_calls[-1][0] == "flash_write" and (address, length) == (0x12B000, 60),
          f"write: the raw writer is called with the address and the length ({light.flash_calls[-1]})")
    check(results, light.bytes(source, length) == piece, "write: the source pointer addresses the data sent")
    light.write(bk_ble.command(bk_ble.CMD_CHECKSUM, 0x12A000))
    check(results, light.flash_calls[-1] == ("flash_read", (0x12A000, PACKET_BUFFER + 0x100, 0x600)),
          f"checksum: the raw reader fills the packet buffer with 1536 bytes ({light.flash_calls[-1]})")
    check(results, results_of() == sum((0xA0 + i) & 0xFF for i in range(0x600)) & 0xFFFFFFFF,
          "checksum: the sum of those bytes is stored in the marker")
    check(results, len(light.stock_calls) == before + 1, "no command frame reaches the receive path")

    # ---- reload, as the tools send it before every long operation ----------
    reload_writes = [light.write(b"\x00\x80\x06\x30" + b"\0" * 8),
                     light.write(b"\x01" + b"\0" * 4 + struct.pack("<I", bk_ble.CMD_LOAD) + stage2)]
    check(results, all(reload_writes) and light.bytes(slot + 0x6C, len(stage2)) == stage2, "reload: stage 2 is laid down again")

    # ---- reset --------------------------------------------------------------
    check(results, not light.write(bk_ble.command(bk_ble.CMD_RESET)) and light.resets == [True],
          "reset: the reboot routine is reached, and nothing follows it")

    print()
    print(f"{sum(results)}/{len(results)} checks passed ({args.profile}, fault: {light.fault})")
    if args.record:
        args.record.parent.mkdir(parents=True, exist_ok=True)
        args.record.write_text(json.dumps({
            "version": args.profile,
            "application_sha256": hashlib.sha256(image).hexdigest(),
            "addresses": {name: f"{value:#010x}" for name, value in profile.items()},
            "stub_sha256": {"stage1": hashlib.sha256(stage1).hexdigest(), "stage2": hashlib.sha256(stage2).hexdigest()},
            "emulator_checks": f"{sum(results)}/{len(results)}",
            "evidence": ("run on two lights, and emulated" if args.profile == "1.5.21" else
                         "emulated only: not run on a light. The flash and reboot routines were found by "
                         "the shape of their code and were not run in the emulator"),
            "note": ("The stage 1 image the tools ship reaches the reboot routine through a "
                     "two-instruction trampoline at 0x44A89." if args.profile == "1.5.21" else ""),
        }, indent=1) + "\n")
    return 0 if all(results) else 1


def build_stubs(profile):
    """Stage images assembled for the addresses of `profile` (see tools/stub.S)."""
    spec = importlib.util.spec_from_file_location("build", ROOT / "tools" / "build_stub.py")
    build = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build)
    addresses = {
        "SLOT": profile["callback_slot"],
        "STATEPTR": profile["state_variable"],
        "PPTR": profile["packet_variable"],
        "STOCK": profile["stock_callback"] | 1,
        "RESET": profile["reboot"] | 1,
        "MARK": profile["marker"],
        "READ": profile["flash_read"] | 1,
    }
    return build.build(ROOT / "tools" / "stub.S", False, addresses)


if __name__ == "__main__":
    raise SystemExit(main())
