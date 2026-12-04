#!/usr/bin/env python3
"""Compare the placement model with the reference allocator in Unicorn.

The input image is a locally supplied public 1.5.21 application binary.
Only synthetic free lists are emulated. This does not contact the light or
measure its live heap.
"""

import argparse
from pathlib import Path
import runpy
import struct

from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB
from unicorn.arm_const import (UC_ARM_REG_LR, UC_ARM_REG_R0, UC_ARM_REG_R1,
                               UC_ARM_REG_SP)


ROM = 0x10000
ALLOC = 0xB41F8
HEAP = 0x400800
LOCK_CALLBACK = 0x200001
STOP = 0x200100


def word(uc, address, value):
    uc.mem_write(address, struct.pack("<I", value))


def emulate(image, sizes):
    uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
    uc.mem_map(ROM, 0xF0000)
    uc.mem_write(ROM, image)
    uc.mem_map(0x200000, 0x1000)
    uc.mem_write(0x200000, b"\x70\x47")  # Thumb BX LR for the lock callbacks.
    uc.mem_map(0x3F0000, 0x80000)
    word(uc, 0x407134, LOCK_CALLBACK)
    word(uc, 0x407138, LOCK_CALLBACK)
    word(uc, 0x407140, sum(sizes))
    addresses = [0x410000 + i * 0x10000 for i in range(len(sizes))]
    word(uc, HEAP, addresses[0])
    word(uc, HEAP + 0xC, sum(sizes))
    for i, (address, size) in enumerate(zip(addresses, sizes)):
        word(uc, address, size)
        word(uc, address + 4,
             addresses[i + 1] if i + 1 < len(addresses) else 0)

    result = []
    for request in (24, 20):
        uc.reg_write(UC_ARM_REG_R0, HEAP)
        uc.reg_write(UC_ARM_REG_R1, request)
        uc.reg_write(UC_ARM_REG_SP, 0x46F000)
        uc.reg_write(UC_ARM_REG_LR, STOP | 1)
        uc.emu_start(ALLOC | 1, STOP, count=1000)
        result.append(uc.reg_read(UC_ARM_REG_R0))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    args = parser.parse_args()
    image = args.image.read_bytes()
    if len(image) < ALLOC - ROM + 0x100:
        parser.error("image does not contain allocator")
    model = runpy.run_path(str(Path(__file__).with_name(
        "model-ble-heap-placement.py")))
    for name, sizes in (
        ("one_large_free_block", [4096]),
        ("just_large_enough_to_split", [60]),
        ("small_state_block_consumed", [56, 4096]),
        ("smaller_state_block_preferred", [4096, 36]),
        ("fragment_selects_other_block", [80, 28]),
    ):
        free = [model["FreeBlock"](0x410000 + i * 0x10000, size)
                for i, size in enumerate(sizes)]
        predicted = [model["allocate"](free, request)[0]
                     for request in (24, 20)]
        actual = emulate(image, sizes)
        if actual != predicted:
            raise AssertionError((name, predicted, actual))
        print(f"{name}: model_matches_reference_allocator, "
              f"adjacent={actual[0] - actual[1] == 28}")
    print("All reference-allocator comparisons passed.")


if __name__ == "__main__":
    main()
