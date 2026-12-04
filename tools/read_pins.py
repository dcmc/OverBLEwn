#!/usr/bin/env python3
"""Read the light's live pin settings through the resident stub.

The stock firmware sets each pin of the BK7231N with one configuration
word.  This script reads those words and the PWM controllers, which shows
which pins the running software drives and how:

  pin config    0x00802800 + 4 x pin   bits: 0 input level, 1 output level,
                                        2 input enable, 3 output enable,
                                        4 pull-up, 5 pull enable,
                                        6 peripheral function enable
  function      0x00802880              two bits per pin (pins 0..15) naming
  select        0x008028B8              the peripheral (pins 16..31);
                                        1 is the PWM second function
  PWM           0x00802B00 + 0x40 x group, three groups of two channels;
                                        PWM0..5 are pins 6, 7, 8, 9, 24, 26

The read uses the memory-read variant of stage 2 (build_stub.py --memread).
The standard stage 2 is put back afterwards.

Reads only.  Needs the resident stub on the current boot (install_stub.py).
"""

import argparse
import asyncio
import struct
from pathlib import Path

import firmwares
from bk_ble import InstallFailed, Session

MEMREAD = 5                      # command 5 in the memory-read variant
GPIO = 0x00802800
PWM = 0x00802B00


async def memread(light, address, count):
    await light.command(MEMREAD, address, count)
    return (await light.reply())[:count]


async def block(session, base, start, length):
    out = b""
    for off in range(start, start + length, 20):
        out += await session.run(lambda l, o=off: memread(l, base + o, 20))
    return out[:length]


def describe(config, select, pwm):
    words = struct.unpack("<32I", config)
    func = struct.unpack_from("<I", select, 0)[0]              # 0x00802880: pins 0..15
    func2 = struct.unpack_from("<I", select, 0x38)[0]          # 0x008028B8: pins 16..31
    print(f"{'pin':>3} {'word':>10}  settings")
    for pin, w in enumerate(words):
        if w == 0 and pin not in (6, 7, 8, 9, 24, 26):
            continue
        f = (func >> (2 * pin)) & 3 if pin < 16 else (func2 >> (2 * (pin - 16))) & 3
        bits = []
        if w & 0x08:
            bits.append("output" + (" high" if w & 2 else " low"))
        if w & 0x04:
            bits.append("input" + (" high" if w & 1 else " low"))
        if w & 0x20:
            bits.append("pull-" + ("up" if w & 0x10 else "down"))
        if w & 0x40:
            bits.append("peripheral function %d" % f)
        if w == 0x08:
            bits.append("high impedance")
        if not bits:
            bits.append("off")
        print(f"{pin:>3} {w:#010x}  {', '.join(bits)}")
    print("\nPWM controllers (control word, then T1 high time, T2, T3, T4 period for each channel)")
    for group in range(3):
        g = struct.unpack_from("<9I", pwm, group * 0x40)
        ctrl = g[0]
        print(f"  group {group}: control {ctrl:#010x}")
        for ch in (2 * group, 2 * group + 1):
            x = ch % 2
            pin = 6 + ch if ch < 4 else 24 + 2 * (ch - 4)
            t = g[1 + 4 * x:5 + 4 * x]
            print(f"    channel {ch}, pin {pin}: {'enabled' if ctrl & (1 << (8 * x + 3)) else 'off'}, "
                  f"T1..T4 {t}, prescaler {(ctrl >> 16) & 0xFF}")


async def run(address, firmware, stage2_mem):
    session = Session(address, firmware)
    try:
        if stage2_mem is None:
            stage2_mem = firmware.stage("stage2_memread")
        await session.run(lambda l: l.reload(stage2_mem))
        config = await block(session, GPIO, 0, 0x80)              # pins 0..31
        select = await block(session, GPIO, 0x80, 0x40)           # function select words
        pwm = await block(session, PWM, 0, 0xC0)                  # three groups
    except InstallFailed as exc:
        print(f"FAILED: {exc}", flush=True)
        return 1
    finally:
        try:
            await session.run(lambda l: l.reload())               # put the standard stage 2 back
        except Exception:
            pass
        await session.close()
    describe(config, select, pwm)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("address", help="Bluetooth address of the light")
    parser.add_argument("--stage2", type=Path, help="memory-read stage 2 image (default: the one built for --firmware)")
    firmwares.add_argument(parser)
    args = parser.parse_args()
    return asyncio.run(run(args.address, firmwares.load(args.firmware),
                           args.stage2.read_bytes() if args.stage2 else None))


if __name__ == "__main__":
    raise SystemExit(main())
