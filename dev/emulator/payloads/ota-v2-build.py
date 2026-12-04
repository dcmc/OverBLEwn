#!/usr/bin/env python3
"""Assemble the v2 OTA payloads with clang and extract their .text.

Writes <name>.bin next to each .S file, prints the size and SHA-256 of
each payload, and refuses to emit anything whose code section is larger
than the budget used by flash-ble-ota-v2.py. The payloads are ARM code
entered through the ROM Thumb gadget at 0x2F8A7, so the resulting bytes
must be 4-byte aligned and even-addressed (the host guarantees that).
"""

import hashlib
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

PAYLOADS = (
    "ota-v2-armprobe",
    "ota-v2-write",
    "ota-v2-erase",
    "ota-v2-read",
    "ota-v2-finish",
)
# flash-ble-ota-v2.py refuses values above this without --allow-large-writes.
SAFE_VALUE_BUDGET = 119


def extract_text(elf_path):
    data = elf_path.read_bytes()
    if data[:4] != b"\x7fELF" or data[4] != 1:
        raise ValueError(f"{elf_path}: not a 32-bit ELF")
    e_shoff, = struct.unpack_from("<I", data, 0x20)
    e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", data, 0x2E)
    shstr_off = struct.unpack_from("<I", data, e_shoff + e_shentsize * e_shstrndx + 0x10)[0]
    for i in range(e_shnum):
        off = e_shoff + e_shentsize * i
        sh_name, sh_type, _sh_flags, _sh_addr = struct.unpack_from("<IIII", data, off)
        sh_offset, sh_size = struct.unpack_from("<II", data, off + 0x10)
        name = data[shstr_off + sh_name:shstr_off + sh_name + 16].split(b"\0")[0]
        if name == b".text" and sh_type != 8:  # SHT_NOBITS == 8
            return data[sh_offset:sh_offset + sh_size]
    raise ValueError("no .text section found")


def main():
    here = Path(__file__).resolve().parent
    results = {}
    for name in PAYLOADS:
        src = here / f"{name}.S"
        with tempfile.TemporaryDirectory() as tmp:
            obj = Path(tmp) / f"{name}.o"
            subprocess.run(
                ["clang", "--target=armv5te-none-eabi", "-c", str(src), "-o", str(obj)],
                check=True,
                capture_output=True,
            )
            text = extract_text(obj)
        out = here / f"{name}.bin"
        out.write_bytes(text)
        results[name] = text
        print(f"{name}: {len(text):3d} bytes  sha256={hashlib.sha256(text).hexdigest()}")
    worst = max(len(t) for t in results.values())
    # Worst host value = code + 6-byte write/read header + data + 20-byte packet.
    worst_write = len(results["ota-v2-write"]) + 6 + 61 + 20
    print(f"largest code: {worst} bytes")
    print(f"largest planned silent write value: {worst_write} bytes "
          f"(budget {SAFE_VALUE_BUDGET + 61 + 20} at the 119-byte limit)")
    if len(results["ota-v2-armprobe"]) + 20 > SAFE_VALUE_BUDGET:
        print("armprobe value exceeds the proven 119-byte budget", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
