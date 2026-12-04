#!/usr/bin/env python3
"""Read the light's own configuration: firmware version, wiring and pins.

Tuya light firmware keeps its settings in flash in three places.  This
script reads the two that hold the product's configuration, then decodes
them:

  1. the key-value store at 0x1EE000 (64 KiB).  It holds the firmware
     version record and, on some lights, the wiring record named
     user_param_key.  It also holds the light's Wi-Fi credentials and
     device keys.
  2. the user-file store at 0x1D1000 (40 KiB).  On other lights the
     wiring record is here, as plain text in the data pages.

The wiring record gives the colour mode (cmod), the driver type (dmod),
the pin and active level of each colour channel, and the PWM frequency.

The script prints the firmware version, the wiring record and a matching
ESPHome YAML snippet.  It never prints keys or credentials, but the files
it writes contain them: keep the output directory private and delete it
when you are done.

Reading takes about 35 minutes at 55 bytes a second.  Both reads resume if
interrupted, so run the script again to continue.

Needs the resident stub on the current boot (install_stub.py), and the
bk7231tools and pycryptodome packages to decode the key-value store.
"""

import argparse
import asyncio
import os
import re
from pathlib import Path

import firmwares
from bk_ble import InstallFailed, Session

KV_START, KV_SIZE = 0x1EE000, 0x10000          # key-value store
UF_START, UF_SIZE = 0x1D1000, 0xA000           # user-file store (index page and data pages)

CHANNELS = (("r", "red", "r_pin"), ("g", "green", "g_pin"), ("b", "blue", "b_pin"),
            ("c", "cold_white", "c_pin"), ("w", "warm_white", "w_pin"))
LIGHT_TYPES = {"rgb": "rgb", "cw": "cwww", "rgbcw": "rgbww", "rgbc": "rgbw", "c": "monochromatic"}
VERSION_FIELDS = ("swv", "bv", "lpv", "dev_swv", "pv")   # public version fields of gw_di


async def dump(session, start, size, path):
    from dump_flash import dump as dump_range
    await dump_range(session, start, size, path)


def parse_tuya_record(text):
    """Fields of the firmware's settings record: {name:value,...} with or
    without quotes around names and values."""
    body = text.strip().lstrip("{").rstrip("}").strip("{}")
    fields = {}
    for m in re.finditer(r'([A-Za-z_0-9]+)\s*:\s*("[^"]*"|[^,}]+)', body):
        fields[m.group(1)] = m.group(2).strip().strip('"')
    return fields


def wiring_from_user_files(data):
    """The wiring record in the user-file store, if there is one."""
    for m in re.finditer(rb"\{[^{}]{40,2000}\}", data):
        record = m.group()
        if b"Jsonver" in record and any(k in record for k in (b"r_pin", b"g_pin", b"b_pin", b"c_pin", b"w_pin")):
            return parse_tuya_record(record.decode(errors="replace"))
    return None


def kv_store(path):
    """The decoded key-value store, or None if the decoder is missing."""
    try:
        from Crypto.Cipher import AES
        from bk7231tools.analysis.kvstorage import KEY_MASTER, KVStorage
    except ImportError:
        return None
    data = path.read_bytes()
    found = KVStorage.find_storage(data)
    if found is None:
        return None
    pos, _ = found
    aes = AES.new(key=KEY_MASTER, mode=AES.MODE_ECB)
    # the store is a key block followed by 4 KiB data blocks; read the
    # longest run of them that is valid, since erased blocks end the run
    for size in range(0x10000, 0x8000, -0x1000):
        try:
            return KVStorage.unpack(data[pos:pos + size], aes=aes)
        except ValueError:
            continue
    return None


def esphome_snippet(wiring):
    wiring = {k: str(v) for k, v in wiring.items()}     # numbers arrive as digits or text
    cmod = wiring.get("cmod", "rgb")
    frequency = wiring.get("pwmhz", "1000")
    present = [(short, name, wiring[key]) for short, name, key in CHANNELS
               if key in wiring and wiring[key].isdigit() and int(wiring[key]) < 32]
    lines = ["output:"]
    for short, name, pin in present:
        extra = ""
        if wiring.get(f"{short}_lv") == "0":
            extra = "\n    inverted: true"
        lines += ["  - platform: libretiny_pwm", f"    id: out_{name}",
                  f"    pin: P{pin}", f"    frequency: {frequency} Hz{extra}"]
    platform = LIGHT_TYPES.get(cmod, "rgb")
    key_name = {"rgbw": {"cold_white": "white"}, "monochromatic": {"cold_white": "output"}}.get(platform, {})
    lines += ["", "light:", "  - platform: " + platform, "    name: Light"]
    for short, name, pin in present:
        lines.append(f"    {key_name.get(name, name)}: out_{name}")
    return "\n".join(lines)


async def run(args):
    outdir = Path(args.outdir)
    os.makedirs(outdir, mode=0o700, exist_ok=True)
    kv_path = outdir / "key-value-store-0x1EE000.bin"
    uf_path = outdir / "user-files-0x1D1000.bin"
    for p in (kv_path, uf_path):
        if not p.exists():
            os.close(os.open(p, os.O_WRONLY | os.O_CREAT, 0o600))
    session = Session(args.address, firmwares.load(args.firmware))
    try:
        await session.run(lambda l: l.reload())
        await dump(session, KV_START, KV_SIZE, kv_path)
        await dump(session, UF_START, UF_SIZE, uf_path)
    except InstallFailed as exc:
        print(f"FAILED: {exc}; run again to resume", flush=True)
        return 1
    finally:
        await session.close()

    print("\n== firmware")
    store = kv_store(kv_path)
    wiring = None
    if store is None:
        print("key-value store not decoded (bk7231tools or pycryptodome missing, or no store found)")
    else:
        names = sorted(store.indexes)
        if "gw_di" in names:
            info = store.read_value_parsed(store.indexes["gw_di"])
            print("version record:", {k: info[k] for k in VERSION_FIELDS if isinstance(info, dict) and k in info})
        print("records in the key-value store:", ", ".join(names))
        if "user_param_key" in names:
            wiring = store.read_value_parsed(store.indexes["user_param_key"])

    if wiring is None:
        wiring = wiring_from_user_files(uf_path.read_bytes())
        where = "the user-file store"
    else:
        where = "the key-value store"
    if wiring is None:
        print("\nno wiring record found in either store")
        return 1

    print(f"\n== wiring record (from {where})")
    wiring = {k: str(v) for k, v in wiring.items()}
    for key in sorted(wiring):
        if key != "crc":
            print(f"  {key:12} {wiring[key]}")
    if wiring.get("dmod", "0") != "0":
        print("\nThis light does not use direct PWM (dmod %s): it has a driver chip." % wiring["dmod"])
        print("The pin fields do not apply. See the Tuya Pinout Config page of the LibreTiny docs.")
    print("\n== ESPHome output for this light\n")
    print(esphome_snippet(wiring))
    print("\nThe dump files hold this light's keys and Wi-Fi credentials. Delete them when done.")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("address", help="Bluetooth address of the light")
    parser.add_argument("outdir", help="directory for the two dump files (created private)")
    firmwares.add_argument(parser)
    args = parser.parse_args()
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
