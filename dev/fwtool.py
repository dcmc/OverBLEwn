"""Reading aids for BK7231N application images.

An image is the decrypted application as the processor sees it, starting
at address 0x10000. These helpers disassemble a range, list the callers
and callees of a function, and list where a constant appears in the code.
They are used to find, in other firmware versions, the routines that the
chain uses at fixed addresses in version 1.5.21.
"""

import struct
from bisect import bisect_right

from capstone import CS_ARCH_ARM, CS_MODE_THUMB, Cs

ROM = 0x10000


class Image:
    def __init__(self, code):
        self.code = bytes(code)
        self.end = ROM + len(self.code)
        self.md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
        self.calls = self._scan_calls()      # (call site, called function) for every direct call

    def u32(self, address):
        return struct.unpack_from("<I", self.code, address - ROM)[0]

    def u16(self, address):
        return struct.unpack_from("<H", self.code, address - ROM)[0]

    def disasm(self, address, count):
        """Up to `count` instructions from an even address."""
        start = (address & ~1) - ROM
        return list(self.md.disasm(self.code[start:start + 6 * count], address & ~1))[:count]

    def show(self, address, count):
        for ins in self.disasm(address, count):
            print(f"{ins.address:#09x}  {ins.bytes.hex():<8} {ins.mnemonic:<7} {ins.op_str}")

    def _scan_calls(self):
        """Every `bl` and `blx` in the image, as (site, target)."""
        found = []
        code = self.code
        for offset in range(0, len(code) - 3, 2):
            first = code[offset] | code[offset + 1] << 8
            if first & 0xF800 != 0xF000:
                continue
            second = code[offset + 2] | code[offset + 3] << 8
            if second & 0xC000 != 0xC000:             # bits 15-14 are 11 in both forms
                continue
            sign = (first >> 10) & 1
            i1, i2 = (second >> 13) & 1, (second >> 11) & 1
            offset25 = ((sign << 24) | ((1 - sign ^ i1) << 23) | ((1 - sign ^ i2) << 22)
                        | ((first & 0x3FF) << 12) | ((second & 0x7FF) << 1))
            if sign:
                offset25 -= 1 << 25
            here = ROM + offset
            destination = here + 4 + offset25
            if second & 0x1000:                      # blx: a register or a word-aligned address
                destination &= ~3
            found.append((here, destination & ~1))
        return found

    def callers(self, target):
        """Addresses of the direct calls that reach `target`."""
        target &= ~1
        return [site for site, destination in self.calls if destination == target]

    def function(self, address):
        """The start of the function that holds `address`.

        The start of a function is taken as the nearest address before it
        that some direct call targets. A function that is only reached
        through a pointer is therefore counted as part of the function
        before it; use `entry` for those.
        """
        if getattr(self, "_starts", None) is None:
            self._starts = sorted({target for _, target in self.calls})
        return self._starts[bisect_right(self._starts, address & ~1) - 1]

    def entry(self, address):
        """The first instruction of the function that holds `address`.

        Reading from an address that is only reached through a pointer,
        this is the nearest `push` that saves the return register before
        `address`, provided the code reads forward from it to `address`.
        """
        code = self.code
        top = (address & ~1) - ROM
        first = max(0, top - 0x800)
        for offset in range(top - 2, first, -2):
            half = code[offset] | code[offset + 1] << 8
            pushes = (half & 0xFE00 == 0xB400 and half & 0x100) or half in (0xB5F0, 0xE92D) \
                or half & 0xFFF0 == 0xE8D0
            if not pushes:
                continue
            ins = [x for x in self.disasm(ROM + offset, (address - ROM - offset) // 2) if x.address < address]
            if ins and ins[0].mnemonic == "push" and ins[-1].address + ins[-1].size == address:
                return ROM + offset
        raise LookupError(f"no function entry before {address:#x}")

    def starts(self):
        """Every address that a direct call targets, in order."""
        if getattr(self, "_starts", None) is None:
            self._starts = sorted({target for _, target in self.calls})
        return self._starts

    def limit(self, start):
        """Where the function that starts at `start` may run to: the start
        of the next function that a direct call targets.

        A function reached only through a pointer is counted as part of
        the function before it.
        """
        index = bisect_right(self.starts(), start & ~1)
        return self.starts()[index] if index < len(self.starts()) else self.end

    def callees(self, start):
        """Functions called directly from the function that starts at `start`.

        The function is taken to run from `start` to the next start known
        from the call targets, so a function reached only through a
        pointer still has its own callees.
        """
        start &= ~1
        index = bisect_right(self.starts(), start)
        end = self._starts[index] if index < len(self._starts) else self.end
        return sorted({target for site, target in self.calls if start <= site < end})

    def constants(self, value):
        """Addresses of the 4-byte words equal to `value`."""
        wanted = struct.pack("<I", value)
        found, pos = [], self.code.find(wanted)
        while pos >= 0:
            found.append(ROM + pos)
            pos = self.code.find(wanted, pos + 1)
        return found

    def reaches(self, start, goal, depth):
        """True when `goal` is reached from the function at `start` within `depth` calls."""
        seen, frontier = {start & ~1}, [start & ~1]
        for _ in range(depth):
            frontier = [callee for here in frontier for callee in self.callees(here) if callee not in seen]
            seen.update(frontier)
            if goal & ~1 in frontier:
                return True
        return False


def load(path):
    return Image(open(path, "rb").read())
