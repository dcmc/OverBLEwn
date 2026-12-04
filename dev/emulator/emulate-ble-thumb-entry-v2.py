#!/usr/bin/env python3
"""Offline validation of the odd-pointer (Thumb) entry path for the v2 chain.

emulate-ble-ota-v2.py places the GATT value at a 4-aligned address, so the
gadget's `blx r3` entered it in ARM mode and the ARM payloads passed 25/25.
The live mbuf path is different: os_mbuf_adj() only advances the mbuf data
pointer by the 3-byte ATT prefix (opcode + handle), so the value pointer is
always (4-aligned + 3) == odd, and `blx` enters Thumb mode at value-1,
where the handle's high byte (0x00) and the first value byte form the
entry halfword.

This harness runs the real reference GATT access callback (0xB7618), the
real gadget, and each payload under that layout:

    mbuf data (4-aligned):  12 03 00 | <value bytes ...>
                                       ^ event->data (= odd)

Entry: blx [value-1] (Thumb) -> halfword 0xE000 ("b .+4") -> value+3.
No device is contacted.
"""

import argparse
import importlib.util
import struct
from pathlib import Path

from unicorn import UcError, UC_HOOK_CODE
from unicorn.arm_const import (
    UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2,
    UC_ARM_REG_SP,
)

# The sibling module has dashes in its name; load it by path.
_spec = importlib.util.spec_from_file_location(
    "ota_v2", Path(__file__).resolve().parent / "emulate-ble-ota-v2.py")
v2 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(v2)

GATT_CB = 0xB7618          # GATT access callback registered for the service
CALLBACK_SLOT = v2.CALLBACK_SLOT
STOCK_CB = v2.STOCK_CB
GADGET = v2.GADGET
MARKER = v2.MARKER
STOP = v2.STOP
VALUE = v2.VALUE
NODE = 0x483000           # synthetic mbuf: data ptr @0, len @6, next @12
CTXT = 0x483100           # synthetic access ctxt: op @0, mbuf @4
GATT_STACK = 0x48E000

PROBE_BX_LR = bytes.fromhex("e000007047")
PROBE_PUSH_POP = bytes.fromhex("e0000010b410bc7047")
# The zero-cb bytes shipped before 2026-12-03 (hand-typed hex): the
# "movs r7, #0" was encoded as 27 00 == movs r7, r4, so the probe stored
# the slot's own address instead of zero.  Kept here to prove the fix.
PROBE_ZERO_CB_SHIPPED = bytes.fromhex(
    "e00000f0b53f24240292342402843427002760f0bd")
PROBE_ZERO_CB_FIXED = None   # taken from ota-v2-zerocb.bin (assembler-built)


class OddEntryChain(v2.Chain):
    """Chain whose GATT writes arrive through the real 0xB7618 callback
    with the live odd value pointer."""

    def __init__(self, image):
        super().__init__(image)
        self.visited = set()
        self.fault = None
        self.entry_pc = None

        def track(uc, address, size, user):
            self.visited.add(address)

        self.uc.hook_add(UC_HOOK_CODE, track)

    def arm(self):
        """Install the adjacent receive pair and the gadget (the live
        W1+W2 result) without replaying the decoder."""
        self.state, _fragment, self.asm = self.allocate_pair()
        self.word(CALLBACK_SLOT, GADGET)

    def slot(self):
        return struct.unpack("<I", self.uc.mem_read(CALLBACK_SLOT, 4))[0]

    def gatt_write(self, value, conn_handle=1, attr_handle=0x2B11):
        """Deliver an ATT Write Request carrying `value` to the real GATT
        access callback, as NimBLE does: (conn, handle, ctxt{op=1, mbuf}).
        Returns the callback's return value, or None on a fault."""
        uc = self.uc
        data = b"\x12\x03\x00" + value
        span = 0x400 + len(data)
        uc.mem_write(VALUE, b"\x00" * span)
        uc.mem_write(VALUE, data)
        try:
            uc.ctl_remove_cache(VALUE, VALUE + span)
        except Exception:
            pass
        value_ptr = VALUE + 3
        self.entry_pc = value_ptr - 1
        uc.mem_write(NODE, struct.pack("<IHHII", value_ptr, 0, len(value), 0, 0))
        uc.mem_write(CTXT, b"\x01\x00\x00\x00" + struct.pack("<I", NODE))
        uc.reg_write(UC_ARM_REG_R0, conn_handle)
        uc.reg_write(UC_ARM_REG_R1, attr_handle)
        uc.reg_write(UC_ARM_REG_R2, CTXT)
        uc.reg_write(UC_ARM_REG_SP, GATT_STACK)
        uc.reg_write(UC_ARM_REG_LR, STOP | 1)
        self.visited.clear()
        self.fault = None
        pc = GATT_CB | 1
        for _ in range(16):
            self.pending = None
            try:
                uc.emu_start(pc, STOP, count=200000)
            except UcError as exc:
                self.fault = f"{exc} at pc={uc.reg_read(UC_ARM_REG_PC):#x}"
                return None
            kind = self.pending[0] if self.pending else None
            if kind is None:
                break  # reached the caller's return address cleanly
            lr = uc.reg_read(UC_ARM_REG_LR)
            if kind == "flash":
                address = self.pending[1]
                args = (uc.reg_read(UC_ARM_REG_R0), uc.reg_read(UC_ARM_REG_R1),
                        uc.reg_read(UC_ARM_REG_R2))
                self.flash_calls.append((address, args))
                if address == v2.FL_READ:
                    uc.mem_write(args[1], bytes(range(0xA0, 0xA0 + args[2])))
                uc.reg_write(UC_ARM_REG_R0, 0)
            elif kind == "stock":
                evx = uc.reg_read(UC_ARM_REG_R0)
                datap = struct.unpack("<I", uc.mem_read(evx + 16, 4))[0]
                length = struct.unpack("<H", uc.mem_read(evx + 12, 2))[0]
                self.stock_events.append((evx, datap, length))
            elif kind == "reset":
                self.reset_calls.append(self.slot())
            pc = lr
        return uc.reg_read(UC_ARM_REG_R0)


def check(condition, label, results):
    results.append(bool(condition))
    print(("PASS " if condition else "FAIL ") + label)
    return bool(condition)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("--payload-dir", type=Path,
                        default=Path(__file__).resolve().parent / "payloads")
    args = parser.parse_args()
    pdir = args.payload_dir
    image = args.image.read_bytes()
    results = []
    slot_after = lambda c: c.slot()  # noqa: E731

    # ---- 1. the entry mechanism ---------------------------------------------
    zero_cb = (pdir / "ota-v2-zerocb.bin").read_bytes()
    if len(zero_cb) != 21:
        raise SystemExit(f"ota-v2-zerocb.bin is {len(zero_cb)}B, expected 21B")
    chain = OddEntryChain(image)
    chain.arm()
    rc = chain.gatt_write(PROBE_BX_LR)
    check(rc == 0 and chain.fault is None,
          f"bx-lr returns cleanly through the real GATT callback "
          f"(rc={rc}, fault={chain.fault})", results)
    check(chain.entry_pc in chain.visited and chain.entry_pc + 4 in chain.visited,
          "execution enters at value-1 (0xE000) and branches to value+3", results)
    check(slot_after(chain) == GADGET, "bx-lr leaves the callback slot untouched", results)

    rc = chain.gatt_write(PROBE_PUSH_POP)
    check(rc == 0 and chain.fault is None, "push-pop returns cleanly", results)
    check(slot_after(chain) == GADGET, "push-pop leaves the callback slot untouched", results)

    chain.gatt_write(PROBE_ZERO_CB_SHIPPED)
    check(slot_after(chain) == CALLBACK_SLOT and chain.fault is None,
          "SHIPPED zero-cb bytes store the slot ADDRESS (0x3F9284), not 0 "
          "-> probe is wrong as shipped", results)

    chain.word(CALLBACK_SLOT, GADGET)
    chain.gatt_write(zero_cb)
    check(chain.fault is None and slot_after(chain) == 0,
          "FIXED zero-cb bytes store 0 into the callback slot", results)

    # ---- 2. Thumb armprobe through the odd entry ----------------------------
    chain = OddEntryChain(image)
    chain.arm()
    armprobe = (pdir / "ota-v2-tharmprobe-full.bin").read_bytes()
    packet = v2.info_packet(1001)
    rc = chain.gatt_write(armprobe + packet)
    check(rc == 0 and chain.fault is None,
          f"Thumb armprobe returns cleanly (rc={rc}, fault={chain.fault})", results)
    check(len(chain.stock_events) == 1, "Thumb armprobe reaches the stock callback once",
          results)
    if chain.stock_events:
        _ev, data, length = chain.stock_events[0]
        check(length == 20 and data == VALUE + 3 + len(armprobe),
              "forwarded event points at the appended 20-byte packet", results)
        check(chain.run_decoder(chain.state, data, length) == 0,
              "forwarded packet decodes completely through the real decoder", results)
    cursor = struct.unpack("<I", chain.uc.mem_read(chain.state + 0x14, 4))[0]
    check(cursor == chain.asm + 0x7F0, "cursor fixed to the safe staging spot", results)
    check(bytes(chain.uc.mem_read(MARKER, 4)) == b"THMB",
          "Thumb armprobe writes the THMB marker", results)
    check(slot_after(chain) == STOCK_CB, "Thumb armprobe restores the stock callback",
          results)
    check(tuple(chain.guards(chain.state - 28, chain.state)) == (b"\x55", b"\x55"),
          "allocator guards intact after the Thumb armprobe", results)

    # ---- 3. Thumb marker-only payload ----------------------------------------
    chain = OddEntryChain(image)
    chain.arm()
    marker = (pdir / "ota-v2-thumb-marker-full.bin").read_bytes()
    rc = chain.gatt_write(marker)
    check(rc == 0 and chain.fault is None,
          f"Thumb marker payload returns cleanly (rc={rc}, fault={chain.fault})", results)
    check(bytes(chain.uc.mem_read(MARKER, 4)) == b"MARK",
          "Thumb marker payload writes MARK", results)
    check(slot_after(chain) == STOCK_CB,
          "Thumb marker payload restores the stock callback", results)
    check(len(chain.stock_events) == 0, "marker payload does not forward", results)

    # ---- 4. Thumb flash-operation payloads (silent, gadget stays) ----------
    chain = OddEntryChain(image)
    chain.arm()
    full = lambda name: (pdir / f"ota-v2-{name}-full.bin").read_bytes()  # noqa: E731
    writepl, erasepl, readpl, finishpl, armprobe = (
        full("thumb-write"), full("thumb-erase"), full("thumb-read"),
        full("thumb-finish"), full("thumb-armprobe"))

    data_chunk = bytes(range(60))
    value = writepl + struct.pack("<IH", 0x12A000 + 0x1000, len(data_chunk)) + data_chunk
    rc = chain.gatt_write(value)
    want = (v2.FL_WRITE, (0x12B000, VALUE + 3 + len(writepl) + 6, len(data_chunk)))
    check(rc == 0 and chain.fault is None and chain.flash_calls[-1] == want,
          f"Thumb write payload calls flash_write with the right args "
          f"(got {chain.flash_calls[-1] if chain.flash_calls else None})", results)
    check(struct.unpack("<I", chain.uc.mem_read(MARKER + 4, 4))[0] == 0,
          "write result recorded in the marker", results)
    check(chain.slot() == GADGET, "callback still armed after a silent write", results)

    rc = chain.gatt_write(erasepl + struct.pack("<I", 0x12A000))
    got = chain.flash_calls[-1]
    check(rc == 0 and got[0] == v2.FL_ERASE and got[1][:2] == (0x12A000, 0x1000),
          f"Thumb erase payload calls flash_erase(addr, 4096) (got {got})", results)

    rc = chain.gatt_write(readpl + struct.pack("<IH", 0x12A000, 8))
    check(rc == 0 and chain.flash_calls[-1] == (v2.FL_READ, (0x12A000, MARKER + 8, 8)),
          "Thumb read payload calls flash_read into the marker area", results)
    check(bytes(chain.uc.mem_read(MARKER + 8, 8)) == bytes(range(0xA0, 0xA8)),
          "read-back bytes land inside the reply marker", results)

    before = len(chain.stock_events)
    rc = chain.gatt_write(armprobe + v2.info_packet(1002))
    check(rc == 0 and len(chain.stock_events) == before + 1,
          "verify forward after the silent payloads reaches the stock callback", results)
    check(bytes(chain.uc.mem_read(MARKER, 4)) == b"THMB", "marker tag re-written", results)
    check(chain.slot() == GADGET,
          "install-chain armprobe leaves the gadget installed (unlike tharmprobe)", results)

    rc = chain.gatt_write(finishpl)
    check(chain.fault is None and chain.slot() == STOCK_CB,
          "Thumb finish restores the stock callback", results)
    check(chain.reset_calls == [STOCK_CB], "Thumb finish calls the stock reset", results)

    # ---- 5. ARM payloads at the odd entry (expected to fail) ---------------
    chain = OddEntryChain(image)
    chain.arm()
    arm = (pdir / "ota-v2-armprobe.bin").read_bytes()
    rc = chain.gatt_write(arm + v2.info_packet(1001))
    check(rc is None or chain.fault is not None,
          f"ARM payload at the odd entry faults (rc={rc}, fault={chain.fault}) "
          f"- the ARM 25/25 result does not transfer to the live layout", results)

    print()
    passed = sum(results)
    print(f"{passed}/{len(results)} checks passed")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
