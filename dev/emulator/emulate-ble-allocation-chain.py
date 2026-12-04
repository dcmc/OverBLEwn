#!/usr/bin/env python3
"""Run the reference allocator and BLE fragment decoder in one RAM model.

Synthetic free lists show whether the same two host writes reach the callback
when the first receive allocations are adjacent or separated. This executes
firmware routines, but does not reconstruct the light's live heap or radio
mbuf placement. No device is contacted.
"""

import argparse
from pathlib import Path
import runpy
import struct

from unicorn import Uc, UcError, UC_ARCH_ARM, UC_MODE_THUMB
from unicorn.arm_const import (UC_ARM_REG_LR, UC_ARM_REG_R0, UC_ARM_REG_R1,
                               UC_ARM_REG_R2, UC_ARM_REG_SP)


ALLOC = 0xB41F8
DECODER = 0xC2568
HEAP = 0x400800
CALLBACK = 0x3F9284
STOCK = 0x82EE5
GADGET = 0x2F8A7
SOURCE = 0x480000
STACK = 0x48F000
STOP = 0x200100


def word(uc, address, value):
    uc.mem_write(address, struct.pack("<I", value))


def read_word(uc, address):
    return struct.unpack("<I", uc.mem_read(address, 4))[0]


def run_function(uc, address, *args):
    for reg, value in zip((UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2), args):
        uc.reg_write(reg, value)
    uc.reg_write(UC_ARM_REG_SP, STACK)
    uc.reg_write(UC_ARM_REG_LR, STOP | 1)
    uc.emu_start(address | 1, STOP, count=15000)
    return uc.reg_read(UC_ARM_REG_R0)


def scenario(image, sizes, packets):
    uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
    uc.mem_map(0x10000, 0xF0000)
    uc.mem_write(0x10000, image)
    uc.mem_map(0x200000, 0x1000)
    uc.mem_write(0x200000, b"\x70\x47")  # lock callback: bx lr
    uc.mem_map(0x3F0000, 0xA0000)
    word(uc, 0x407134, 0x200001)
    word(uc, 0x407138, 0x200001)
    word(uc, 0x407140, sum(sizes))
    addresses = [0x410000 + i * 0x10000 for i in range(len(sizes))]
    word(uc, HEAP, addresses[0])
    word(uc, HEAP + 0xC, sum(sizes))
    for i, (address, size) in enumerate(zip(addresses, sizes)):
        word(uc, address, size)
        word(uc, address + 4, addresses[i + 1] if i + 1 < len(sizes) else 0)

    state = run_function(uc, ALLOC, HEAP, 24)
    fragment = run_function(uc, ALLOC, HEAP, 20)
    if not state or not fragment:
        raise AssertionError("receive allocation failed")
    uc.mem_write(state, b"\x00" * 24)
    uc.mem_write(fragment, b"\x00" * 20)
    word(uc, state + 0x14, fragment)
    word(uc, CALLBACK, STOCK)
    state_size = read_word(uc, state - 4)
    fragment_size = read_word(uc, fragment - 4)
    guards = ((state - 4 + state_size - 1),
              (fragment - 4 + fragment_size - 1))
    initial_guards = [bytes(uc.mem_read(address, 1)) for address in guards]
    results = []
    for packet in packets:
        uc.mem_write(SOURCE, packet)
        try:
            result = run_function(uc, DECODER, state, SOURCE, len(packet))
            results.append(hex(result))
        except UcError as exc:
            results.append("fault:" + type(exc).__name__)
            break
    return {
        "state_minus_fragment": state - fragment,
        "adjacent": state - fragment == 28,
        "decoder_results": results,
        "callback_redirected": read_word(uc, CALLBACK) == GADGET,
        "destination_after": hex(read_word(uc, state + 0x14)),
        "guards_initial": [x.hex() for x in initial_guards],
        "guards_after": [bytes(uc.mem_read(address, 1)).hex() for address in guards],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    args = parser.parse_args()
    image = args.image.read_bytes()
    # The two host writes, as the chain module builds them (55 and 5 bytes).
    chain = runpy.run_path(str(Path(__file__).resolve().parent / "emulate-ble-ota-v2.py"))
    first, second = chain["setup_packets"]()
    for name, sizes in (
            ("one_large_free_block", [4096]),
            ("state_block_consumed", [56, 4096]),
            ("small_state_block_preferred", [4096, 36]),
            ("fragment_selects_other_block", [80, 28])):
        print(name, scenario(image, sizes, (first, second)))


if __name__ == "__main__":
    main()
