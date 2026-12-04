#!/usr/bin/env python3
"""Assemble stub.S and cut out the stage images.

The source places the two stages at their runtime addresses (0x3F9284 for
stage 1, 0x3F92F0 for stage 2), so each image is the object file's text
from its start address up to the stage's end symbol.  Needs clang with the
armv5te target and nm.

  build_stub.py              stub-stage1.bin and stub-stage2.bin
  build_stub.py --memread    also stub-stage2-mem.bin, in which command 5
                             copies memory (RAM, peripheral registers)
                             instead of summing flash

The three images are in the repository.  Rebuilding them must give the
same bytes; check with a checksum if you change the source.
"""

import argparse
import struct
import subprocess
import tempfile
from pathlib import Path

SLOT = 0x3F9284                      # the callback slot of firmware 1.5.21
STAGE1, STAGE2, LIMIT = SLOT, SLOT + 0x6C, SLOT + 0xF4
FLAG = SLOT + 0x60                    # a byte the firmware uses, between the two stages
ADDRESS_NAMES = ("SLOT", "STATEPTR", "PPTR", "STOCK", "RESET", "MARK", "READ")


def build(source, memread, addresses=None):
    """Assemble `source` and cut out the stage images.

    `addresses` maps the names at the top of stub.S to the addresses of
    another firmware version. Without it the 1.5.21 addresses are used.
    """
    slot = (addresses or {}).get("SLOT", SLOT)
    with tempfile.TemporaryDirectory() as tmp:
        obj = Path(tmp) / "stub.o"
        cmd = ["clang", "--target=armv5te-none-eabi", "-c", str(source), "-o", str(obj)]
        if memread:
            cmd.insert(-2, "-DMEMREAD")
        for name, value in (addresses or {}).items():
            cmd.insert(-2, f"-D{name}={value:#x}")
        subprocess.run(cmd, check=True)
        data = obj.read_bytes()
        syms = {}
        for line in subprocess.run(["nm", "-n", str(obj)], capture_output=True, text=True, check=True).stdout.splitlines():
            parts = line.split()
            if len(parts) == 3:
                syms[parts[2]] = int(parts[0], 16)
        # file offset of the .text section
        shoff, = struct.unpack_from("<I", data, 0x20)
        entsize, count, strndx = struct.unpack_from("<HHH", data, 0x2E)
        stroff = struct.unpack_from("<I", data, shoff + entsize * strndx + 0x10)[0]
        fileoff = None
        for i in range(count):
            off = shoff + entsize * i
            name, typ, _, _ = struct.unpack_from("<IIII", data, off)
            foff, _ = struct.unpack_from("<II", data, off + 0x10)
            if data[stroff + name:stroff + name + 16].split(b"\0")[0] == b".text" and typ != 8:
                fileoff = foff
        assert fileoff is not None, "no .text section"
        s1 = data[fileoff + slot:fileoff + syms["_stage1_end"]]
        s2 = data[fileoff + slot + 0x6C:fileoff + syms["_stage2_end"]]
        assert slot + len(s1) - 1 < slot + 0x60, "stage 1 reaches the flag byte"
        assert slot + 0x6C + len(s2) - 1 < slot + 0xF4, "stage 2 reaches the connection handle"
        return s1, s2


def main():
    here = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--memread", action="store_true", help="also build the memory-read variant of stage 2")
    args = parser.parse_args()
    s1, s2 = build(here / "stub.S", False)
    (here / "stub-stage1.bin").write_bytes(s1)
    (here / "stub-stage2.bin").write_bytes(s2)
    print(f"stage 1: {len(s1)} bytes, ends {STAGE1 + len(s1) - 1:#x}; "
          f"stage 2: {len(s2)} bytes, ends {STAGE2 + len(s2) - 1:#x}")
    if args.memread:
        _, m2 = build(here / "stub.S", True)
        (here / "stub-stage2-mem.bin").write_bytes(m2)
        print(f"stage 2 (memory read): {len(m2)} bytes, ends {STAGE2 + len(m2) - 1:#x}")


if __name__ == "__main__":
    main()
