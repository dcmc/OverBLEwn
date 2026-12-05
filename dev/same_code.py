"""Compare code between two BK7231N firmware images.

`same` follows the function at one address in each image and says whether
it is the same code: the same instructions, the same constants, the same
data that the constants point to, and, for as many levels as asked for, the
same functions called. An address that moved between the two builds is
followed, not compared as a number.

Nothing here runs anything. It shows that a routine found in a newer
image, which may not have been run on a light, is the same code as the
routine of 1.5.21, which has:

    python dev/same_code.py <1.5.21 app.bin> <other app.bin> [levels]

Each function's code is found by following its branches from its entry.
Constants it does not reach that way are not compared.
"""

import struct
import sys

import fwtool
import locate
from capstone import CS_ARCH_ARM, CS_MODE_THUMB, Cs
from capstone.arm import ARM_OP_IMM, ARM_OP_MEM
from capstone.arm_const import ARM_REG_PC

RAM = range(0x3F0000, 0x4B0000)              # where a build keeps its variables; they may move between builds
md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
md.detail = True


def instruction(image, address):
    """The instruction at `address`, or None where the bytes do not decode."""
    decoded = list(md.disasm(image.code[address - fwtool.ROM:address - fwtool.ROM + 4], address))
    return decoded[0] if decoded else None


def is_branch(mnemonic):
    """A conditional branch, a compare-and-branch, or `b` itself."""
    return mnemonic in ("b", "cbz", "cbnz") or \
        mnemonic.startswith("b") and mnemonic[1:3] in ("eq", "ne", "cs", "hs", "cc", "lo", "mi", "pl", "vs", "vc",
                                                     "hi", "ls", "ge", "lt", "gt", "le")


def ends_flow(ins):
    """True for an instruction after which the code of this function does
    not go on: a return, an indirect jump or a computed branch."""
    mnemonic, text = ins.mnemonic, ins.op_str
    if mnemonic == "pop":
        return "pc" in text
    if mnemonic.startswith("bx") or mnemonic in ("tbb", "tbh"):
        return True
    if mnemonic.startswith(("mov", "ldr", "add", "ldm")):
        return text.split(",")[0].strip() == "pc" or ("pc" in text.split("{")[-1] and "}" in text)
    return False


def literal_of(ins):
    """The constant address a `ldr rX, [pc, #imm]` instruction refers to."""
    return ((ins.address + 4) & ~3) + ins.operands[1].mem.disp


def loads_constant(ins):
    return ins.mnemonic.startswith("ldr") and len(ins.operands) == 2 and ins.operands[1].type == ARM_OP_MEM \
        and ins.operands[1].mem.base == ARM_REG_PC


class Function:
    """The instructions of one function.

    The code is found by following every branch from the entry. `code`
    holds the instructions in address order, `literals` the constants it
    loads, and `leaves` the branches that leave the function for another
    address.
    """

    def __init__(self, image, start):
        self.start = start & ~1
        self.limit = image.limit(self.start)
        self.ins, self.literals, self.leaves = {}, set(), []
        todo = {self.start}
        while todo:
            address = todo.pop()
            while self.start <= address < self.limit and address not in self.ins:
                ins = instruction(image, address)
                if ins is None:                 # bytes that do not decode: the end of what can be followed
                    break
                self.ins[address] = ins
                if loads_constant(ins):
                    self.literals.add(literal_of(ins))
                if is_branch(ins.mnemonic):
                    targets = [operand.imm for operand in ins.operands if operand.type == ARM_OP_IMM]
                    if targets:                   # `bx` with a register is a return or a tail call
                        target = targets[0]
                        if self.start <= target < self.limit:
                            todo.add(target)
                        else:
                            self.leaves.append((ins.mnemonic, target))
                    if ins.mnemonic == "b":
                        break
                if ends_flow(ins):
                    break
                address = ins.address + ins.size
        self.code = [self.ins[a] for a in sorted(self.ins)]


def is_function(image, address):
    """Whether code at `address` opens a function: the address is a call
    target, or the first instruction saves registers and the return address."""
    first = instruction(image, address)
    if first is None:
        return False
    if address in image.starts():
        return True
    half = image.u16(address)
    return half & 0xFE00 == 0xB400 and half & 0x100 or half == 0xB5F0 or half == 0xE92D or half & 0xFFF0 == 0xE8D0


def data_bytes(image, address, count=16):
    return image.code[address - fwtool.ROM:address - fwtool.ROM + count]


class Comparison:
    """The record of comparing the functions of two images."""

    def __init__(self, a, b, levels):
        self.a, self.b, self.levels = a, b, levels
        self.done = {}                         # (start in a, start in b) -> (levels it was compared with, verdict)
        self.functions = 0
        self.problems = []                     # (function pair, what)
        self.code_pointers = self.data_pointers = self.variables = 0
        self.unfollowed = 0                    # calls beyond the levels asked for

    def same(self, start_a, start_b):
        """Compare the function at `start_a` in image a with the one at
        `start_b` in image b, and as many levels of callees as `levels`."""
        return self.function(start_a, start_b, self.levels)

    def function(self, start_a, start_b, levels):
        """`levels` is how many more levels of callees are still compared."""
        start_a, start_b = start_a & ~1, start_b & ~1
        known = self.done.get((start_a, start_b))
        if known and known[0] >= levels:
            return known[1]                     # compared before, at least as deep
        self.done[(start_a, start_b)] = (levels, True)    # a function that calls itself is not followed again
        self.functions += 1
        verdict = self.body(start_a, start_b, levels)
        self.done[(start_a, start_b)] = (levels, verdict)
        return verdict

    def callee(self, target_a, target_b, levels):
        """A call or a function pointer: followed while any level is left."""
        if levels:
            return self.function(target_a, target_b, levels - 1)
        self.unfollowed += 1
        return True

    def body(self, start_a, start_b, levels):
        fa, fb = Function(self.a, start_a), Function(self.b, start_b)
        what = f"function {start_a:#x} and {start_b:#x}"
        if [x.address - fa.start for x in fa.code] != [x.address - fb.start for x in fb.code]:
            self.problems.append((what, "the instructions do not line up"))
            return False
        ok = True
        for xa, xb in zip(fa.code, fb.code):
            if xa.mnemonic != xb.mnemonic:
                self.problems.append((what, f"at +{xa.address - fa.start:#x}: {xa.mnemonic} {xa.op_str} "
                                            f"against {xb.mnemonic} {xb.op_str}"))
                ok = False
            elif loads_constant(xa):                # a call and a constant hold addresses that move between builds
                ok &= self.constant(data_bytes(self.a, literal_of(xa), 4), data_bytes(self.b, literal_of(xb), 4),
                                    levels, what)
            elif xa.mnemonic in ("bl", "blx") and xa.operands[0].type == ARM_OP_IMM:
                ok &= self.callee(xa.operands[0].imm, xb.operands[0].imm, levels)
            elif xa.bytes != xb.bytes:
                self.problems.append((what, f"at +{xa.address - fa.start:#x}: {xa.mnemonic} {xa.op_str} "
                                            f"against {xb.mnemonic} {xb.op_str}"))
                ok = False
        if len(fa.leaves) != len(fb.leaves):
            self.problems.append((what, "a different number of branches leave the function"))
            return False
        for (kind_a, target_a), (kind_b, target_b) in zip(fa.leaves, fb.leaves):
            if kind_a != kind_b:
                self.problems.append((what, "a branch leaves the function on a different condition"))
                ok = False
            else:
                ok &= self.callee(target_a, target_b, levels)
        return ok

    def constant(self, four_a, four_b, levels, what):
        """Compare a constant loaded by the code in both images. Returns
        True when they are the same, or point to the same thing."""
        va, vb = struct.unpack("<I", four_a)[0], struct.unpack("<I", four_b)[0]
        if va == vb:
            return True
        ka, kb = self.kind(self.a, va), self.kind(self.b, vb)
        if ka != kb:
            self.problems.append((what, f"constant {va:#x} against {vb:#x}"))
            return False
        if ka == "code":
            self.code_pointers += 1
            return self.callee(va, vb, levels)
        if ka == "data":
            self.data_pointers += 1
            return self.data(va, vb, levels, what)
        if ka == "variable":
            self.variables += 1                 # a variable that moved within the build's memory
            return True
        self.problems.append((what, f"constant {va:#x} against {vb:#x}"))
        return False

    @staticmethod
    def kind(image, value):
        """What a constant is: a function, data in the image, a variable, or a plain number.

        A function is stored as its address with the low bit set. So is
        nothing else that the code loads, except for a text that happens to
        start at an odd address; the first instruction tells the two apart."""
        if value & 1 and fwtool.ROM < value < image.end and is_function(image, value & ~1):
            return "code"
        if fwtool.ROM <= value < image.end:
            return "data"
        if value in RAM:
            return "variable"
        return "number"

    def data(self, va, vb, levels, what):
        """Compare the data at two addresses: as bytes, or, where they differ,
        as the four words they hold."""
        if data_bytes(self.a, va) == data_bytes(self.b, vb):
            return True
        ok = True
        for wa, wb in zip(struct.unpack("<4I", data_bytes(self.a, va)), struct.unpack("<4I", data_bytes(self.b, vb))):
            ok &= self.constant(struct.pack("<I", wa), struct.pack("<I", wb), levels, what)
        return ok


def same(a, start_a, b, start_b, levels=1):
    """Is the function at `start_a` in image `a` the same code as the one at
    `start_b` in image `b`, `levels` calls deep? Returns (verdict, record)."""
    record = Comparison(a, b, levels)
    return record.same(start_a, start_b), record


def main():
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    a, b = fwtool.load(sys.argv[1]), fwtool.load(sys.argv[2])
    levels = int(sys.argv[3]) if len(sys.argv) > 3 else 3
    pa, pb = locate.profile(a), locate.profile(b)
    pairs = [(name, pa[name], pb[name]) for name in ("flash_read", "flash_write", "flash_erase", "reboot", "stock_callback",
                                                     "gatt_callback", "decoder")]
    failures = 0
    for name, start_a, start_b in pairs:
        verdict, record = same(a, start_a, b, start_b, levels)
        failures += not verdict
        differing = sorted(start_a for (start_a, _start_b), (_levels, ok) in record.done.items() if not ok)
        print(f"{name:<15} {start_a:#x} and {start_b:#x}: {'same' if verdict else 'DIFFERENT'}  "
              f"{record.functions} functions compared, {record.unfollowed} calls not followed")
        for what, problem in record.problems[:8]:
            print(f"    {what}: {problem}")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
