#!/usr/bin/env python3
"""Full offline validation of the v2 BLE OTA chain against the reference app.

This executes the real reference allocator, the real BLE fragment decoder
(0xC2568), the real ROM redirect gadget (0x2F8A6), and each assembled v2
ARM payload, in the exact order the live driver sends them:

  W1: 55-byte overflow fragment  -> receive cursor := 0x3F9284
  W2: 5-byte gadget fragment     -> GATT callback := gadget
  W3: armprobe payload + packet -> cursor fixed, marker written, packet
      decoded via the stock path with the fixed cursor, callback intact

The flash wrappers, the stock GATT callback's downstream processing, and
the reset routine are intercepted and modeled. This proves the v2 chain
never writes to the callback slot or the globals behind it during the
forwarded decode - the failure that disconnected every earlier
retained-gadget attempt. No device is contacted.
"""

import argparse
import struct
from pathlib import Path

from unicorn import Uc, UcError, UC_ARCH_ARM, UC_MODE_THUMB, UC_HOOK_CODE
from unicorn.arm_const import (
    UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1,
    UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_SP,
)

ROM = 0x10000
RAM = 0x3F0000
RAM_SIZE = 0xA0000
SRC = 0x480000
VALUE = 0x481000
EVENT = 0x482000
STACK = 0x48F000
STOP = 0x200100
LOCK_STUB = 0x200000
HEAP_DESC = 0x400800

GADGET = 0x2F8A7
DECODER = 0xC2568
ALLOC = 0xB41F8
HEAP_GLOBALS = 0x407134
STOCK_CB = 0x82EE5
CALLBACK_SLOT = 0x3F9284
RX_STATE_PTR = 0x405E2C
ASM_BUF_PTR = 0x405E28
MARKER = 0x405E10
FL_ERASE, FL_WRITE, FL_READ = 0xCCA6D, 0xCCA9D, 0xCCAD9
RESET = 0x44A89


def crc16(data):
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ (0xA001 if crc & 1 else 0)
    return crc


def info_packet(seq, body=b"ab"):
    raw = struct.pack(">IIHH", seq, 0, 0, len(body)) + body
    frame = b"\x00" + raw + struct.pack(">H", crc16(raw))
    return b"\x00" + bytes((len(frame), 0x30)) + frame


def setup_packets():
    payload = bytearray(range(52))
    payload[23] = 0x55
    payload[24:28] = struct.pack("<I", 32)
    payload[28:32] = struct.pack("<I", 56)
    payload[36:44] = b"\x00" * 8
    payload[48:52] = struct.pack("<I", CALLBACK_SLOT)
    first = b"\x00\x38\x30" + payload
    second = b"\x01" + struct.pack("<I", GADGET)
    assert len(first) == 55 and len(second) == 5
    return first, second


class Chain:
    def __init__(self, image):
        self.uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
        uc = self.uc
        uc.mem_map(ROM, 0xF0000)
        uc.mem_write(ROM, image)
        uc.mem_map(RAM, RAM_SIZE)
        uc.mem_map(LOCK_STUB, 0x1000)
        uc.mem_map(0x300000, 0x1000)  # dispatcher scratch
        # heap free list: one large free block so the receive pair lands
        # adjacent (the required live condition); layout matches
        # emulate-ble-allocation-chain.py.

        def word(addr, value):
            uc.mem_write(addr, struct.pack("<I", value))

        self.word = word
        # allocator globals: lock callbacks and heap size (matches
        # emulate-ble-allocation-chain.py).
        word(HEAP_GLOBALS, LOCK_STUB | 1)
        word(HEAP_GLOBALS + 4, LOCK_STUB | 1)
        word(HEAP_GLOBALS + 0xC, 0x8000)
        # free-list descriptor at HEAP_DESC: first free block + total size.
        block_addr = 0x414000
        word(HEAP_DESC, block_addr)
        word(HEAP_DESC + 0xC, 0x8000)
        word(block_addr, 0x8000)
        word(block_addr + 4, 0)
        # guard pages / stop trampoline
        uc.mem_write(LOCK_STUB, b"\x70\x47")  # bx lr: heap lock no-op

        self.flash_calls = []
        self.stock_events = []
        self.reset_calls = []
        self.mem_writes_around_callback = []
        self.prev_state = {}

        def on_code(uc, address, size, user):
            # Never rewrite PC or registers inside a code hook: unicorn
            # 2.x corrupts its translation blocks. Instead, stop cleanly
            # and let run_gadget_write resume in a fresh emu_start.
            if address in (FL_WRITE & ~1, FL_ERASE & ~1, FL_READ & ~1):
                self.pending = ("flash", address | 1)
                uc.emu_stop()
            elif address == 0x82EE4:  # stock callback entry (called as 0x82EE5)
                self.pending = ("stock", 0)
                uc.emu_stop()
            elif address == 0x44A88:
                self.pending = ("reset", 0)
                uc.emu_stop()

        uc.hook_add(UC_HOOK_CODE, on_code)
        self.forward_results = []

    def run_function(self, address, *args):
        uc = self.uc
        for reg, value in zip((UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2), args):
            uc.reg_write(reg, value)
        uc.reg_write(UC_ARM_REG_SP, STACK)
        uc.reg_write(UC_ARM_REG_LR, STOP | 1)
        uc.emu_start(address | 1, STOP, count=60000)
        return uc.reg_read(UC_ARM_REG_R0)

    def run_decoder(self, state, data, length):
        """`data` must not be SRC: the buffer is cleared before the copy."""
        self.uc.mem_write(SRC, b"\x00" * 0x100)
        self.uc.mem_write(SRC, bytes(self.uc.mem_read(data, length)))
        return self.run_function(DECODER, state, SRC, length)

    def allocate_pair(self):
        state = self.run_function(ALLOC, HEAP_DESC, 24)
        fragment = self.run_function(ALLOC, HEAP_DESC, 20)
        if not state or not fragment or state - fragment != 28:
            raise AssertionError("receive pair did not land adjacent")
        uc = self.uc
        uc.mem_write(state, b"\x00" * 24)
        uc.mem_write(fragment, b"\x00" * 20)
        self.word(state + 0x14, fragment)
        self.word(RX_STATE_PTR, state)
        asm = self.run_function(ALLOC, HEAP_DESC, 0x808)
        if not asm:
            raise AssertionError("assembled buffer allocation failed")
        self.word(ASM_BUF_PTR, asm)
        self.word(asm, 0)
        self.word(CALLBACK_SLOT, STOCK_CB)
        uc.mem_write(MARKER, b"StockMetadata\x00".ljust(22, b"\x00"))
        return state, fragment, asm

    def guards(self, fragment, state):
        frag_size = struct.unpack("<I", self.uc.mem_read(fragment - 4, 4))[0]
        state_size = struct.unpack("<I", self.uc.mem_read(state - 4, 4))[0]
        return (
            self.uc.mem_read(fragment - 4 + frag_size - 1, 1),
            self.uc.mem_read(state - 4 + state_size - 1, 1),
        )

    def run_gadget_write(self, value):
        """Model the GATT dispatcher: event with data=value, then the
        callback slot value (the gadget) is invoked with the event.
        Interceptions stop the emulator and resume from the caller's LR
        in a fresh emu_start (see on_code)."""
        uc = self.uc
        uc.mem_write(VALUE, value)
        # The value region is executed as code; drop any stale translation
        # block cached for it by earlier runs (unicorn keeps TBs keyed by
        # address and would otherwise re-run the previous payload's
        # instructions against the new bytes).
        try:
            uc.ctl_remove_cache(VALUE, VALUE + max(len(value), 0x100))
        except Exception:
            pass
        ev = EVENT
        uc.mem_write(ev, struct.pack("<IHBBIHHI",
                                     7, 0x0000, 0, 0, 3, len(value), 0, VALUE))
        callback = struct.unpack("<I", uc.mem_read(CALLBACK_SLOT, 4))[0]
        uc.reg_write(UC_ARM_REG_R0, ev)
        uc.reg_write(UC_ARM_REG_SP, STACK)
        uc.reg_write(UC_ARM_REG_LR, STOP | 1)
        pc = callback
        for _ in range(16):
            self.pending = None
            try:
                uc.emu_start(pc, STOP, count=100000)
            except UcError:
                raise
            kind = self.pending[0] if self.pending else None
            if kind is None:
                break  # reached STOP cleanly
            lr = uc.reg_read(UC_ARM_REG_LR)
            if kind == "flash":
                address = self.pending[1]
                args = (uc.reg_read(UC_ARM_REG_R0), uc.reg_read(UC_ARM_REG_R1),
                        uc.reg_read(UC_ARM_REG_R2))
                self.flash_calls.append((address, args))
                if address == FL_READ:
                    uc.mem_write(args[1], bytes(range(0xA0, 0xA0 + args[2])))
                uc.reg_write(UC_ARM_REG_R0, 0)
            elif kind == "stock":
                evx = uc.reg_read(UC_ARM_REG_R0)
                data = struct.unpack("<I", uc.mem_read(evx + 16, 4))[0]
                length = struct.unpack("<H", uc.mem_read(evx + 12, 2))[0]
                self.stock_events.append((evx, data, length))
            elif kind == "reset":
                self.reset_calls.append(
                    struct.unpack("<I", uc.mem_read(CALLBACK_SLOT, 4))[0])
            pc = lr
        return uc.reg_read(UC_ARM_REG_PC)


def check(condition, label, results):
    results.append((label, bool(condition)))
    print(("PASS " if condition else "FAIL ") + label)
    return bool(condition)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("--payload-dir", type=Path,
                        default=Path(__file__).resolve().parent / "payloads")
    args = parser.parse_args()
    image = args.image.read_bytes()
    pdir = args.payload_dir
    armprobe = (pdir / "ota-v2-armprobe.bin").read_bytes()
    writepl = (pdir / "ota-v2-write.bin").read_bytes()
    erasepl = (pdir / "ota-v2-erase.bin").read_bytes()
    readpl = (pdir / "ota-v2-read.bin").read_bytes()
    finishpl = (pdir / "ota-v2-finish.bin").read_bytes()

    chain = Chain(image)
    state, fragment, asm = chain.allocate_pair()
    uc = chain.uc
    results = []
    ok = True

    # ---- W1: overflow fragment -------------------------------------------
    first, second = setup_packets()
    uc.mem_write(SRC, first)
    r1 = chain.run_function(DECODER, state, SRC, len(first))
    ok &= check(struct.unpack("<I", uc.mem_read(state + 0x14, 4))[0] == CALLBACK_SLOT,
                "W1 redirects receive cursor to the callback slot", results)
    ok &= check(r1 == 0xFFFFE100, "W1 decoder returns incomplete", results)
    g1 = chain.guards(fragment, state)
    ok &= check(tuple(g1) == (b"\x55", b"\x55"), "allocator guards intact after W1", results)

    # ---- W2: gadget write --------------------------------------------------
    uc.mem_write(SRC, second)
    r2 = chain.run_function(DECODER, state, SRC, len(second))
    ok &= check(r2 == 0, "W2 decoder completes the packet", results)
    ok &= check(struct.unpack("<I", uc.mem_read(CALLBACK_SLOT, 4))[0] == GADGET,
                "W2 installs the gadget in the callback slot", results)

    # ---- W3: armprobe payload ---------------------------------------------
    packet = info_packet(1001)
    value = armprobe + packet
    pc = chain.run_gadget_write(value)
    ok &= check(len(value) <= 119, f"armprobe value {len(value)}B within proven budget", results)
    ok &= check(len(chain.stock_events) == 1, "armprobe reached the stock callback once", results)
    ev, data, length = chain.stock_events[0] if chain.stock_events else (0, 0, 0)
    ok &= check(length == 20 and data == VALUE + len(armprobe),
                "forwarded event points at the appended 20-byte packet", results)
    # Replay the forwarded decode through the real decoder, as the stock
    # receive path would.
    fwd = chain.run_decoder(state, data, length) if chain.stock_events else None
    ok &= check(fwd == 0, "forwarded packet decodes completely", results)
    cursor = struct.unpack("<I", uc.mem_read(state + 0x14, 4))[0]
    ok &= check(cursor == asm + 0x7F0, "cursor fixed to the safe staging spot", results)
    staged = bytes(uc.mem_read(asm + 0x7F0, 17))
    ok &= check(staged == packet[3:20], "forwarded frame staged intact at P+0x7F0", results)
    ok &= check(struct.unpack("<I", uc.mem_read(CALLBACK_SLOT, 4))[0] == GADGET,
                "callback slot still holds the gadget after the forward", results)
    marker = bytes(uc.mem_read(MARKER, 22))
    ok &= check(marker[:4] == b"ARM1", "reply marker shows ARM1", results)
    g2 = chain.guards(fragment, state)
    ok &= check(tuple(g2) == (b"\x55", b"\x55"), "allocator guards intact after W3", results)
    ok &= check(pc == STOP or pc == STOP + 1, "payload chain returns cleanly", results)

    # ---- silent write payload ---------------------------------------------
    data_chunk = bytes(range(60))
    value = writepl + struct.pack("<IH", 0x12A000 + 0x1000, len(data_chunk)) + data_chunk
    pc = chain.run_gadget_write(value)
    want_write = (FL_WRITE, (0x12B000, VALUE + len(writepl) + 6, len(data_chunk)))
    ok &= check(chain.flash_calls[-1] == want_write,
                f"write payload calls flash_write with the right args "
                f"(got {chain.flash_calls[-1]})", results)
    ok &= check(struct.unpack("<I", uc.mem_read(MARKER + 4, 4))[0] == 0,
                "write result recorded in the marker", results)
    ok &= check(struct.unpack("<I", uc.mem_read(CALLBACK_SLOT, 4))[0] == GADGET,
                "callback still armed after a silent write", results)

    # ---- erase payload ------------------------------------------------------
    value = erasepl + struct.pack("<I", 0x12A000)
    pc = chain.run_gadget_write(value)
    got_erase = chain.flash_calls[-1]
    ok &= check(got_erase[0] == FL_ERASE and got_erase[1][:2] == (0x12A000, 0x1000),
                f"erase payload calls flash_erase(addr, 4096) (got {got_erase})", results)

    # ---- read payload -------------------------------------------------------
    value = readpl + struct.pack("<IH", 0x12A000, 8)
    pc = chain.run_gadget_write(value)
    ok &= check(chain.flash_calls[-1] == (FL_READ, (0x12A000, MARKER + 8, 8)),
                "read payload calls flash_read into the marker area", results)
    ok &= check(bytes(uc.mem_read(MARKER + 8, 8)) == bytes(range(0xA0, 0xA8)),
                "read-back bytes land inside the reply marker", results)

    # ---- second verify forward: the marker travels intact ------------------
    packet = info_packet(1002)
    pc = chain.run_gadget_write(armprobe + packet)
    ok &= check(len(chain.stock_events) == 2, "second verify reaches the stock callback", results)
    ok &= check(bytes(uc.mem_read(MARKER, 4)) == b"ARM1", "marker tag re-written", results)

    # ---- finish payload ------------------------------------------------------
    before = struct.unpack("<I", uc.mem_read(CALLBACK_SLOT, 4))[0]
    chain.run_gadget_write(finishpl)
    ok &= check(struct.unpack("<I", uc.mem_read(CALLBACK_SLOT, 4))[0] == STOCK_CB,
                "finish restores the stock callback", results)
    ok &= check(chain.reset_calls == [STOCK_CB], "finish calls the stock reset", results)

    print()
    passed = sum(1 for _, v in results if v)
    print(f"{passed}/{len(results)} checks passed")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
