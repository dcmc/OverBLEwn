#!/usr/bin/env python3
"""Run the real Tuya BLE fragment decoder in decrypted BK7231N app images.

Pass one or more decrypted application binaries from the same
oem_bk7231n_light_ty firmware line. This exercises the decoder and its
real copy routine with an isolated 20-byte fragment buffer. It does not
model GATT, heap placement, callback redirection or firmware installation.
Requires the Unicorn Python package. No device is contacted.
"""

import argparse
import hashlib
import re
import struct
from pathlib import Path

from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB
from unicorn.arm_const import (
    UC_ARM_REG_LR,
    UC_ARM_REG_R0,
    UC_ARM_REG_R1,
    UC_ARM_REG_R2,
    UC_ARM_REG_SP,
)


ROM = 0x10000
RAM = 0x400000
STATE = RAM + 0x1000
DEST = RAM + 0x2000
SRC = RAM + 0x3000
STACK = RAM + 0x10000
STOP = 0x200000
BUFFER_SIZE = 20
GUARD = 0xA5

# The unique entry bytes of the 1.5.21 decoder. If a build changes these,
# it needs review before it can be tested with this harness.
DECODER_PREFIX = bytes.fromhex("f7b50192002900d181e0002800d17ee0")


def find_decoder(image):
    first = image.find(DECODER_PREFIX)
    if first < 0 or image.find(DECODER_PREFIX, first + 1) >= 0:
        raise ValueError("decoder signature missing or ambiguous")
    return ROM + first


def run_case(image, decoder, count):
    uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
    uc.mem_map(ROM, (len(image) + 0xFFF) & ~0xFFF)     # the whole image, whatever its size
    uc.mem_write(ROM, image)
    uc.mem_map(RAM, 0x20000)
    uc.mem_map(STOP, 0x1000)

    payload = bytes((0, count, 0x30)) + bytes(range(count))
    uc.mem_write(STATE + 0x14, struct.pack("<I", DEST))
    uc.mem_write(DEST, bytes((GUARD,)) * 0x100)
    uc.mem_write(SRC, payload)
    uc.reg_write(UC_ARM_REG_R0, STATE)
    uc.reg_write(UC_ARM_REG_R1, SRC)
    uc.reg_write(UC_ARM_REG_R2, len(payload))
    uc.reg_write(UC_ARM_REG_SP, STACK)
    uc.reg_write(UC_ARM_REG_LR, STOP | 1)
    uc.emu_start(decoder | 1, STOP, count=10000)

    copied = bytes(uc.mem_read(DEST, count))
    guard = bytes(uc.mem_read(DEST + BUFFER_SIZE, 0x100 - BUFFER_SIZE))
    expected = bytes(range(count))
    if copied != expected:
        raise ValueError(f"decoder copied unexpected data for {count} bytes")
    return sum(byte != GUARD for byte in guard)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("images", nargs="+", type=Path, help="decrypted application binaries")
    args = parser.parse_args()

    print("version  sha256            decoder   20-byte  21-byte  64-byte")
    for path in args.images:
        image = path.read_bytes()
        decoder = find_decoder(image)
        results = [run_case(image, decoder, count) for count in (20, 21, 64)]
        version = re.search(r"\d+\.\d+\.\d+", path.name)
        label = version.group() if version else path.name
        digest = hashlib.sha256(image).hexdigest()[:16]
        print(f"{label:<8} {digest} {decoder:#08x}  {results[0]:>7}  "
              f"{results[1]:>7}  {results[2]:>7}")
        if results != [0, 1, 44]:
            raise ValueError(f"unexpected buffer effects in {path}")


if __name__ == "__main__":
    main()
