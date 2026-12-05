#!/usr/bin/env python3
"""Offline check of the resident program the tools install, against one firmware image.

The program is the one in tools/stub.S, in the images the tools ship for the
firmware. Every write goes through the real Bluetooth access callback of the
image, with the write value placed where the Bluetooth stack puts it. Three
things are stopped at their entry and modelled instead of being run:

  - the stock Bluetooth callback, which stands in for the receive path:
    before the program exists, a write is decoded by the image's real
    packet decoder, and that is what is run for it;
  - the raw flash read, write and erase routines;
  - the reboot routine.

The bytes sent are built by the tools' own functions in tools/bk_ble.py.

Three further things are checked, which running the program cannot show:

  - the firmware keeps the same record after the callback slot as 1.5.21,
    so the two bytes the program leaves in place there are the right ones;
  - the flash routines, the reboot routine, the stock callback, the
    Bluetooth access callback and the decoder are the same code as in
    1.5.21, where the flash routines and the reboot ran on lights;
  - the image's own memory allocator places the two receive blocks side by
    side on a free list that allows it, and the overflow write of the
    tools then aims the copy address at the callback slot through the
    image's real decoder.

No light is contacted.

  python dev/emulator/test_resident_stub.py <app.bin> --profile 1.5.21
  python dev/emulator/test_resident_stub.py <app.bin> --profile 1.5.40 \\
         --record dev/profiles/1.5.40.json --dump <a public flash dump of that firmware>

`--record` writes the firmware's profile for the tools. It needs `--dump`
for the reference sums of the program area, and `--reference`, the 1.5.21
application image, for the code comparison, unless 1.5.21 is the firmware
being tested.
"""

import argparse
import hashlib
import importlib.util
import json
import re
import struct
import sys
from pathlib import Path

from capstone import CS_ARCH_ARM, CS_MODE_THUMB, Cs
from capstone.arm import ARM_OP_IMM, ARM_OP_MEM, ARM_OP_REG
from capstone.arm_const import ARM_REG_PC
from unicorn import Uc, UcError, UC_ARCH_ARM, UC_MODE_THUMB, UC_HOOK_CODE
from unicorn.arm_const import (UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1,
                               UC_ARM_REG_R2, UC_ARM_REG_SP)

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "dev"))
import bk_ble  # noqa: E402
import firmwares  # noqa: E402
import fwtool  # noqa: E402
import locate  # noqa: E402
import same_code  # noqa: E402

ROM = 0x10000
RAM = 0x3F0000
HEAP = 0x418000                    # the two receive blocks, built by hand as the allocator makes them
PACKET_BUFFER = 0x41A000           # the 0x808-byte buffer the firmware decodes into
VALUE = 0x481000
MBUF = 0x483000
CTXT = 0x483100
STACK = 0x48F000
STOP = 0x200000

PROGRAM_BASE = 0x11000             # where the application sits in flash
BLOCK = 0x600
STAGING = (0x12A000, 0xA6000)       # the download partition: set by the boot loader the 1.5.21 dumps carry
BOOT_LOADER = "926a570bff3722a759130eb4fca83f001d22a502e6025ad0be9352674ffb7baf"

# What the code of 1.5.21 refers to around the callback slot: the words at
# these offsets from the slot, and the places in the record that starts at
# slot + 0x10 that it reads, writes and passes on. Every other firmware is
# compared with this.
SLOT_WORDS = {0x14C, 0x144, -4, 0x10C, 0x114, 0x110, 0x4, 0x10, 0x148, 0}
RECORD_USES = {("read", 0x50), ("read", 4), ("read", 0xE4), ("write", 0xE4), ("write", 0),
               ("argument", 0), ("argument", 4), ("argument", 0x50), ("argument", 0xE4), ("argument", 0xE6)}
ALLOCATOR_ENTRY = bytes.fromhex("f7b5002801d100205ce00029fbd00429")
SAME_CODE = {                      # routine: how many calls deep it is compared with 1.5.21
    "flash": (4, ("flash_read", "flash_write", "flash_erase")),
    "reboot": (2, ("reboot",)),
    "stock_callback": (1, ("stock_callback",)),
    "gatt_callback": (1, ("gatt_callback",)),
    "decoder": (0, ("decoder",)),
}
STATUS = {                         # what has been shown for each firmware; a decision, not a test result
    "1.5.21": "device-proven",    # two lights, 2026-12-03 and 2026-12-04
    "1.5.40": "device-proven",    # one light, 2026-12-04
}
EVIDENCE = {                       # how far each firmware has been taken beyond the emulator
    "1.5.21": "run on two lights, and emulated",
    "1.5.40": "run on one light, and emulated",
    None: "emulated only: not run on a light. The flash and reboot routines are the same code as in 1.5.21",
}

md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
md.detail = True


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


# ------------------------------------------------- what the firmware keeps around the slot

def slot_words(image, slot):
    """Offsets from the callback slot of the words near it that the code
    holds as constants, and the places in the record after the slot that it
    reaches from them."""
    words = {address - slot for address in range(slot - 0x20, slot + 0x180)
             if image.constants(address)}
    uses = set()
    for literal in image.constants(slot + 0x10):
        for site in locate.literal_loads(image, literal):
            uses |= reach(image, site, slot + 0x10)
    return words, uses


def reach(image, site, base, count=40):
    """How far into the record at `base` the code reaches within `count`
    instructions after `site`, which loads the record's address: a set of
    (kind, offset)."""
    regs = {}                          # register -> its offset from the base
    uses = set()
    offset = site - fwtool.ROM
    for ins in md.disasm(image.code[offset:offset + 2 * count], site):
        ops = ins.operands
        mnemonic = ins.mnemonic
        fresh = {}
        if same_code.loads_constant(ins):
            if image.u32(same_code.literal_of(ins)) == base:
                fresh[ins.reg_name(ops[0].reg)] = 0
        elif mnemonic.startswith("ldr") and len(ops) == 2 and ops[1].type == ARM_OP_MEM and ops[1].mem.base != ARM_REG_PC:
            origin = regs.get(ins.reg_name(ops[1].mem.base))
            if origin is not None:
                uses.add(("read", origin + ops[1].mem.disp))
        elif mnemonic.startswith("str") and len(ops) == 2 and ops[1].type == ARM_OP_MEM:
            origin = regs.get(ins.reg_name(ops[1].mem.base))
            if origin is not None:
                uses.add(("write", origin + ops[1].mem.disp))
        elif mnemonic in ("bl", "blx"):
            for register, origin in list(regs.items()):
                if register in ("r0", "r1", "r2", "r3"):
                    uses.add(("argument", origin))      # a pointer into the record handed to another function
                    regs.pop(register)                    # a call may change the argument registers
        elif ops and ops[0].type == ARM_OP_REG:
            destination = ins.reg_name(ops[0].reg)
            if len(ops) == 2 and ops[1].type == ARM_OP_REG and regs.get(ins.reg_name(ops[1].reg)) is not None:
                fresh[destination] = regs[ins.reg_name(ops[1].reg)]                    # a copy
            elif len(ops) == 3 and ops[1].type == ARM_OP_REG and ops[2].type == ARM_OP_IMM \
                    and regs.get(ins.reg_name(ops[1].reg)) is not None:
                fresh[destination] = regs[ins.reg_name(ops[1].reg)] + ops[2].imm        # a copy plus a distance
            elif len(ops) == 2 and ops[1].type == ARM_OP_IMM and regs.get(destination) is not None:
                fresh[destination] = regs[destination] + (ops[1].imm if not mnemonic.startswith("sub") else -ops[1].imm)
        for register in (ins.reg_name(r) for r in ins.regs_access()[1]):
            regs.pop(register, None)            # a register written in any other way loses its meaning
        regs.update(fresh)
    return uses


# ------------------------------------------------------- the allocator and the first write

def allocator(image):
    """The image's memory allocator, by its first sixteen bytes."""
    sites = [ROM + match.start() for match in re.finditer(re.escape(ALLOCATOR_ENTRY), image.code)]
    return locate.one(sites, "allocator")


def allocated_together(image, profile):
    """Take the two receive blocks from the image's own allocator out of one
    large free block, then send the tools' overflow write through the image's
    own decoder. Returns (state minus fragment, the copy address afterwards)."""
    uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
    uc.mem_map(ROM, (len(image.code) + 0xFFF) & ~0xFFF)
    uc.mem_write(ROM, image.code)
    uc.mem_map(STOP, 0x1000)
    uc.mem_write(STOP + 0x100, b"\x70\x47")      # a lock callback that does nothing; functions return to STOP
    uc.mem_map(RAM, 0xA0000)
    controls = next(value for ins in same_code.Function(image, allocator(image)).code if same_code.loads_constant(ins)
                    for value in [image.u32(same_code.literal_of(ins))] if value in locate.RAM_VARIABLES)
    heap = 0x400800
    block = 0x410000
    for address, value in ((controls, STOP + 0x101), (controls + 4, STOP + 0x101), (controls + 0xC, 4096),
                            (heap, block), (heap + 0xC, 4096), (block, 4096), (block + 4, 0)):
        uc.mem_write(address, struct.pack("<I", value))

    def allocate(size):
        for register, value in zip((UC_ARM_REG_R0, UC_ARM_REG_R1), (heap, size)):
            uc.reg_write(register, value)
        uc.reg_write(UC_ARM_REG_SP, STACK)
        uc.reg_write(UC_ARM_REG_LR, STOP | 1)
        uc.emu_start(allocator(image) | 1, STOP, count=15000)
        return uc.reg_read(UC_ARM_REG_R0)

    state, fragment = allocate(24), allocate(20)
    assert state and fragment, "the receive allocations failed"
    uc.mem_write(state, b"\0" * 24)
    uc.mem_write(fragment, b"\0" * 20)
    uc.mem_write(state + 0x14, struct.pack("<I", fragment))
    packet = bk_ble.overflow_packet(profile["callback_slot"])
    uc.mem_write(VALUE, packet)
    for register, value in zip((UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2), (state, VALUE, len(packet))):
        uc.reg_write(register, value)
    uc.reg_write(UC_ARM_REG_SP, STACK)
    uc.reg_write(UC_ARM_REG_LR, STOP | 1)
    uc.emu_start(profile["decoder"] | 1, STOP, count=15000)
    return state - fragment, struct.unpack("<I", uc.mem_read(state + 0x14, 4))[0]


# -------------------------------------------------------------------------- profiles

def build_stubs(profile):
    """Stage images assembled for addresses that the tools do not ship images for (see tools/stub.S)."""
    spec = importlib.util.spec_from_file_location("build", ROOT / "tools" / "build_stub.py")
    build = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build)
    return build.build(ROOT / "tools" / "stub.S", False, {
        "SLOT": profile["callback_slot"], "STATEPTR": profile["state_variable"], "PPTR": profile["packet_variable"],
        "STOCK": profile["stock_callback"] | 1, "RESET": profile["reboot"] | 1,
        "MARK": profile["marker"], "READ": profile["flash_read"] | 1})


def images_for(version, profile):
    """The program images the tools ship for `version`, checked against the
    source. For a firmware the tools do not offer, they are assembled here."""
    try:
        firmware = firmwares.load(version)
    except ValueError:
        stage1, stage2 = build_stubs(profile)
        return {"stage1": stage1, "stage2": stage2, "stage2_memread": b""}
    spec = importlib.util.spec_from_file_location("build", ROOT / "tools" / "build_stub.py")
    build = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build)
    assert build.images(ROOT / "tools" / "stub.S", version) == tuple(firmware.images.values()), \
        "the shipped images are not what the source builds to for these addresses"
    return {name: firmware.stage(name) for name in ("stage1", "stage2", "stage2_memread")}


def containers_of(dump):
    """The decrypted boot loader and application of a flash dump, through the
    code of the census. Either is None when the dump holds no such container."""
    import importlib
    census = importlib.import_module("firmware_census")
    found = {"bootloader": None, "app": None}
    for _offset, layout, container in census.containers(dump):
        partition = next(p for p in layout.partitions if p.name == container.header.name)
        found[container.header.name] = bytes(census.decrypt_code(partition, container.payload))
    return found["bootloader"], found["app"]


def reference_sums(dump, image):
    """The sums of the whole 1536-byte blocks of the program area of a public
    flash dump that holds `image`, as the flash driver reads them."""
    return [sum(dump[PROGRAM_BASE + i * BLOCK:PROGRAM_BASE + (i + 1) * BLOCK]) & 0xFFFFFFFF
            for i in range(len(image) // BLOCK)]


def check(results, condition, label):
    results.append(bool(condition))
    print(("PASS " if condition else "FAIL ") + label)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("image", type=Path)
    parser.add_argument("--profile", default="1.5.21", help="firmware version of the image (default 1.5.21)")
    parser.add_argument("--record", type=Path, help="write the addresses, the image checksums and the results to this file")
    parser.add_argument("--dump", type=Path, help="a public 2 MB flash dump of this firmware, for the reference sums")
    parser.add_argument("--reference", type=Path, default=ROOT / "access" / "extracted" / "gleco_1.5.21" / "app.bin",
                        help="the 1.5.21 application image, for the code comparison")
    args = parser.parse_args()
    image_bytes = args.image.read_bytes()
    image = fwtool.Image(image_bytes)
    profile = locate.profile(image)
    if args.profile == "1.5.21":
        for name, expected in locate.REFERENCE.items():
            assert profile[name] == expected, name               # the tools' own stub images are used
    images = images_for(args.profile, profile)
    stage1, stage2 = images["stage1"], images["stage2"]
    light = Light(image_bytes, profile, stage1, stage2)
    slot = profile["callback_slot"]
    results = []

    # ---- install ------------------------------------------------------------
    writes = [light.write(bk_ble.overflow_packet(slot))]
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

    # ---- what the firmware keeps around the slot -----------------------------
    words, uses = slot_words(image, slot)
    check(results, words == SLOT_WORDS,
          f"the code refers to the same words around the callback slot as in 1.5.21 ({len(words)} words)")
    check(results, uses == RECORD_USES,
          f"the record after the slot is read, written and passed on at the same places as in 1.5.21 ({sorted(uses)})")

    # ---- the same code as 1.5.21 --------------------------------------------
    reference = fwtool.Image(image_bytes) if args.profile == "1.5.21" else fwtool.Image(args.reference.read_bytes())
    reference_profile = locate.REFERENCE if args.profile == "1.5.21" else locate.profile(reference)
    for name, (levels, routines) in SAME_CODE.items():
        compared, functions, same = 0, 0, True
        for routine in routines:
            verdict, record = same_code.same(reference, reference_profile[routine], image, profile[routine], levels)
            compared, functions = compared + 1, functions + record.functions
            same &= verdict
        check(results, same, f"the {name.replace('_', ' ')} code is the same as in 1.5.21, {levels} calls deep "
                              f"({functions} functions)")

    # ---- the allocator and the first write -----------------------------------
    distance, aimed = allocated_together(image, profile)
    check(results, distance == 28, f"the image's allocator places the two receive blocks side by side ({distance})")
    check(results, aimed == slot, f"the overflow write then aims the copy address at the callback slot ({aimed:#x})")

    passed = sum(results)
    print()
    print(f"{passed}/{len(results)} checks passed ({args.profile}, fault: {light.fault})")
    if args.record:
        record_profile(args, profile, images, image_bytes, f"{passed}/{len(results)}")
    return 0 if passed == len(results) else 1


def record_profile(args, profile, images, image, checks):
    """Write the firmware's profile for the tools."""
    if args.dump is None:
        raise SystemExit("recording needs --dump: a public flash dump of this firmware")
    record = {
        "version": args.profile,
        "status": STATUS.get(args.profile, "emulated only"),
        "application_sha256": hashlib.sha256(image).hexdigest(),
        "addresses": {name: f"{value:#010x}" for name, value in profile.items()},
        "stub_sha256": {name: hashlib.sha256(data).hexdigest() for name, data in images.items() if data},
        "emulator_checks": checks,
        "flash": {"staging_start": f"{STAGING[0]:#x}", "staging_size": f"{STAGING[1]:#x}"},
        "program": {"base": PROGRAM_BASE, "block": BLOCK},
        "evidence": EVIDENCE.get(args.profile, EVIDENCE[None]),
        "note": ("The stage 1 image the tools ship reaches the reboot routine through a "
                 "two-instruction trampoline at 0x44A89." if args.profile == "1.5.21" else ""),
    }
    dump = args.dump.read_bytes()
    boot_loader, application = containers_of(dump)
    if application != image:
        raise SystemExit("the dump does not hold this application image")
    record["program"].update(sums=reference_sums(dump, image), size=len(image))
    record["flash"]["boot_loader"] = hashlib.sha256(boot_loader).hexdigest()
    # The staging area's place and size are known from the lights that run 1.5.21. A dump
    # with the same boot loader installs a staged image in the same way.
    record["flash"]["staging_layout_verified"] = record["flash"]["boot_loader"] == BOOT_LOADER
    args.record.parent.mkdir(parents=True, exist_ok=True)
    args.record.write_text(json.dumps(record, indent=1) + "\n")
    print(f"profile written to {args.record}")


if __name__ == "__main__":
    raise SystemExit(main())
