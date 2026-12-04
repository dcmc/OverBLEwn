#!/usr/bin/env python3
"""Build a flash image with Tuya firmware for one light.

The image carries two kinds of material:

  - the program of a firmware version, taken from a public flash dump;
  - the settings of one light, taken from the reads that were made of
    that light's settings stores before it was converted.

A public dump holds the Wi-Fi credentials and device keys of the device
it was read from, so only its boot loader and its program are used.
Everything else in the image is the light's own material or erased flash.

    python dev/build_tuya_image.py --dump <public dump of the firmware>
        --settings <directory of one light's reads> --name <the light>

Two files are written to access/images/, which Git ignores. They are
created with owner access only and hold the light's keys and Wi-Fi
credentials:

  <name>-tuya-<version>-from-0x11000.bin   from the program to the end
                                           of the flash
  <name>-tuya-<version>-full-2MiB.bin      the same behind the boot
                                           loader of the public dump

Write the first at 0x11000 when the flasher can choose a start address.
It leaves the first 0x11000 bytes of the light alone, which hold the
light's own boot loader, and the header of that boot loader at 0x10F9A.
The second is for a flasher that writes a whole-flash image from
address 0.

The script prints what it put where. It never prints the value of a
setting.

## Where each part of the image comes from

| Flash range | Contents | Source |
| --- | --- | --- |
| `0x000000`-`0x011000` | the boot loader and its header | the public dump; in the full image only |
| `0x011000`-`0x12A000` | the program, its stored form to about `0x10D000`, then erased flash and the sector with its header | the public dump |
| `0x12A000`-`0x1D0000` | the staging area | erased |
| `0x1D0000`-`0x1D1000` | the RF data, with the Bluetooth and Wi-Fi address of the light at `0x1D0024` | the light's read at `0x1D0000` |
| `0x1D1000`-`0x1EA000` | the user-file store, with the wiring record | the light's read at `0x1D1000`, whole sectors; the rest erased |
| `0x1EA000`-`0x1ED000` | sectors the firmware writes at run time | erased |
| `0x1ED000`-`0x1EE000` | protected copies of the records `gw_bi` and `gw_wsm` | rebuilt from the light's key-value store |
| `0x1EE000`-`0x1FE000` | the key block and 15 data blocks of the key-value store | the light's reads at `0x1EE000` and `0x1F6000` |
| `0x1FE000`-`0x200000` | the last data blocks | erased |

## The reads

The reads are the files of `--settings`. Each file's name ends in the
address the read started at, as in `tlv-0x1D0000.bin` or
`storage-0x1EE000.bin`; `dump_flash.py` takes the start address and the
output file as arguments, so name what it writes that way. Four reads
are needed, starting at `0x1D0000`, `0x1D1000`, `0x1EE000` and
`0x1F6000`. Only whole 4 KiB
sectors are copied: the key-value store is written and checked a sector at
a time, so a sector that a read covers in part is left erased. Where two
reads overlap, they must agree.

On the two public devices that were checked, the protected block held
exactly `gw_bi` and `gw_wsm`, byte for byte the same as those records in
the store. The script confirms that on the dump it is given, then builds
the light's block from the light's own two records and the key of its key
block.

Needs bk7231tools and pycryptodome, which dev/requirements.txt installs.
"""

import argparse
import hashlib
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))          # the tools' shared code

import firmwares  # noqa: E402

SECTOR = 0x1000
FLASH_SIZE = 0x200000                      # a public dump is 2 MiB
BOOT_LOADER = 0x11000                     # the program starts here
PROGRAM = 0x11000, 0x12A000               # the program partition
TAGGED = 0x1D0000                         # RF data, one sector
PROTECTED = 0x1ED000                      # protected records, one sector
STORE = 0x1EE000, 0x1FE000                # key block and 15 data blocks
READS = ((0x1D0000, "RF data"), (0x1D1000, "user files"),
         (0x1EE000, "first part of the key-value store"), (0x1F6000, "second part of the key-value store"))
PROTECTED_RECORDS = ("gw_bi", "gw_wsm")


class BuildFailed(Exception):
    pass


def reads_in(directory):
    """The light's reads of its settings: {start address: (file name, bytes)}.
    A read that starts elsewhere, such as one of the program, is not used."""
    reads, others = {}, []
    for path in sorted(directory.glob("*-0x*.bin")):
        address = path.name.rsplit("-0x", 1)[1].split(".")[0]
        try:
            start = int(address, 16)
        except ValueError:
            continue
        if start in (expected for expected, _ in READS):
            reads[start] = (path.name, path.read_bytes())
        else:
            others.append(path.name)
    missing = [f"{start:#x} ({what})" for start, what in READS if start not in reads]
    if missing:
        raise BuildFailed(f"no read starts at {', '.join(missing)} in {directory}")
    return reads, others


def whole_sectors(reads):
    """The 4 KiB sectors of the light's reads that were read whole, by address.
    A read that stops inside a sector leaves that sector out."""
    sectors, left_out = {}, []
    for start, (name, data) in sorted(reads.items()):
        for index in range(len(data) // SECTOR):
            address = start + index * SECTOR
            block = data[index * SECTOR:(index + 1) * SECTOR]
            if address in sectors and sectors[address][1] != block:
                raise BuildFailed(f"{name} and {sectors[address][0]} disagree at {address:#x}")
            sectors[address] = (name, block)
        if len(data) % SECTOR:
            left_out.append(f"{name}: its last {len(data) % SECTOR:#x} bytes are part of a sector that was not read whole")
    return {address: block for address, (name, block) in sectors.items()}, left_out


def decoders():
    try:
        from Crypto.Cipher import AES
        from bk7231tools.analysis.kvstorage import KEY_MASTER, KVStorage, ProtectedBlock
    except ImportError:
        raise BuildFailed("bk7231tools or pycryptodome is missing; see dev/requirements.txt")
    return AES.new(key=KEY_MASTER, mode=AES.MODE_ECB), KVStorage, ProtectedBlock


def decode_store(data, aes, KVStorage):
    """The key block and the data blocks that follow it, as far as they decode.
    The store is read by its key block; erased or missing blocks end it."""
    for size in range(0x10000, 0x8000, -0x1000):
        try:
            return KVStorage.unpack(data[:size], aes=aes)
        except ValueError:
            continue
    raise BuildFailed("the key-value store does not decode")


def records_equal(block, store, ProtectedBlock):
    """Whether each protected record is byte for byte the record of the same name in the store."""
    return [d.value for d in block.data] == [store.read_value(store.indexes[d.key]) for d in block.data]


def protected_block(store, aes, ProtectedBlock):
    """A protected block with the store's `gw_bi` and `gw_wsm` records.
    The block is a 32-byte head, then each record's length, name and
    value; the rest of the sector is erased flash."""
    entries = [ProtectedBlock.Data(key=name, value=store.read_value(store.indexes[name]))
               for name in PROTECTED_RECORDS]
    used = 32 + sum(36 + len(entry.value) for entry in entries)
    try:
        block = ProtectedBlock(key=store.key_block.key, data=entries, block_padding=b"\xff" * (SECTOR - used))
        raw = bytes(block.pack(aes=aes))
        read_back = ProtectedBlock.unpack(raw, aes=aes)
    except Exception as exc:
        raise BuildFailed(f"the protected block cannot be written: {exc}")
    if len(raw) != SECTOR or not records_equal(read_back, store, ProtectedBlock):
        raise BuildFailed("the rebuilt protected block does not read back as its records")
    return raw, [len(entry.value) for entry in entries]


def containers_of(flash):
    """The decrypted boot loader and application of a flash image, through the
    code of the census. A container counts only when its payload checksum holds."""
    import firmware_census as census
    found = {"bootloader": None, "app": None}
    for _offset, layout, container in census.containers(flash):
        partition = next(p for p in layout.partitions if p.name == container.header.name)
        found[container.header.name] = bytes(census.decrypt_code(partition, container.payload))
    return found["bootloader"], found["app"]


def erased(data, start, end):
    return data[start:end] == b"\xff" * (end - start)


def build(dump, reads):
    """The image from the program on, and the same behind the dump's boot loader."""
    sectors, left_out = whole_sectors(reads)
    aes, KVStorage, ProtectedBlock = decoders()

    # the light's store, from its key block on
    try:
        store_bytes = b"".join(sectors[address] for address in range(STORE[0], STORE[1], SECTOR))
    except KeyError as exc:
        raise BuildFailed(f"the key-value store was not read whole: sector {exc.args[0]:#x} is missing")
    if TAGGED not in sectors:
        raise BuildFailed(f"the RF data at {TAGGED:#x} was not read whole")
    store = decode_store(store_bytes, aes, KVStorage)
    for name in PROTECTED_RECORDS:
        if name not in store.indexes:
            raise BuildFailed(f"the light's store has no record {name}")

    # the program, from the public dump, whole: its stored form runs to about 0x10D000,
    # and the boot loader checks a checksum over all of it
    image = bytearray(b"\xff" * FLASH_SIZE)
    image[PROGRAM[0]:PROGRAM[1]] = dump[PROGRAM[0]:PROGRAM[1]]

    # the light's own material
    for address, block in sectors.items():
        image[address:address + SECTOR] = block
    raw, sizes = protected_block(store, aes, ProtectedBlock)
    image[PROTECTED:PROTECTED + SECTOR] = raw

    full = bytearray(image)
    full[:BOOT_LOADER] = dump[:BOOT_LOADER]
    return image, full, store, left_out, sizes


def verify(full, firmware, aes, KVStorage, ProtectedBlock):
    """Check the finished image as the boot loader, the census and the decoder read it."""
    loader, application = containers_of(full)
    if loader is None or hashlib.sha256(loader).hexdigest() != firmware.profile["flash"]["boot_loader"]:
        raise BuildFailed("the image's boot loader is not the one recorded for this firmware")
    if application is None or hashlib.sha256(application).hexdigest() != firmware.profile["application_sha256"]:
        raise BuildFailed("the image's program is not the firmware's application, whole and with a valid checksum")
    if not erased(full, firmware.staging_start, firmware.staging_start + firmware.staging_size):
        raise BuildFailed("the staging area is not erased")
    store = decode_store(bytes(full[STORE[0]:STORE[1]]), aes, KVStorage)
    block = ProtectedBlock.unpack(bytes(full[PROTECTED:PROTECTED + SECTOR]), aes=aes)
    if not records_equal(block, store, ProtectedBlock):
        raise BuildFailed("the protected block in the image does not match the store in the image")
    return store, [
        "the program and the boot loader pass the census extraction and match the firmware's profile",
        f"the staging area and its test sector {firmware.test_sector:#x} are erased",
        "the key-value store decodes from the image, and its protected block holds the same two records",
    ]


def run(args):
    firmware = firmwares.load(args.firmware)
    dump = args.dump.read_bytes()
    if len(dump) != FLASH_SIZE:
        raise BuildFailed(f"{args.dump} is {len(dump)} bytes, not a 2 MiB flash dump")
    loader, application = containers_of(dump)
    profile = firmware.profile
    if loader is None or application is None or hashlib.sha256(loader).hexdigest() != profile["flash"]["boot_loader"] \
            or hashlib.sha256(application).hexdigest() != profile["application_sha256"]:
        raise BuildFailed(f"{args.dump.name} does not hold the boot loader and the program recorded for firmware {firmware.version}")

    reads, others = reads_in(args.settings)
    image, full, store, left_out, sizes = build(dump, reads)
    aes, KVStorage, ProtectedBlock = decoders()
    _, notes = verify(full, firmware, aes, KVStorage, ProtectedBlock)
    for name in others:
        print(f"not used: {name}, a read from somewhere other than the settings")

    # the dump's own protected block holds the same two records as its store
    try:
        theirs = ProtectedBlock.unpack(dump[PROTECTED:PROTECTED + SECTOR], aes=aes)
        same = sorted(d.key for d in theirs.data) == sorted(PROTECTED_RECORDS) and records_equal(theirs, decode_store(dump[STORE[0]:], aes, KVStorage), ProtectedBlock)
    except ValueError:
        same = False

    print(f"program: firmware {firmware.version} from {args.dump.name}; its boot loader and program match the firmware's profile")
    for start, what in READS:
        name, data = reads[start]
        count = len(data) // SECTOR
        print(f"settings: {what}, read at {start:#x} ({name}): {count} whole sectors, to {start + count * SECTOR:#x}")
    for note in left_out:
        print(f"   left erased: {note}")
    print(f"key-value store: {len(store.indexes)} records: {', '.join(sorted(store.indexes))}")
    print(f"protected block: rebuilt from the records {', '.join(f'{n} ({s} bytes)' for n, s in zip(PROTECTED_RECORDS, sizes))}")
    print(f"the dump's own protected block holds the same two records as its store: {'yes' if same else 'no'}")
    for note in notes:
        print(f"check: {note}")

    os.makedirs(args.out, mode=0o700, exist_ok=True)
    stem = f"{args.name}-tuya-{firmware.version}"
    outputs = ((f"{stem}-from-0x{PROGRAM[0]:x}.bin", image[PROGRAM[0]:]), (f"{stem}-full-2MiB.bin", full))
    for name, data in outputs:
        path = args.out / name
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        try:
            shown = path.relative_to(ROOT)
        except ValueError:                      # written outside the repository
            shown = path
        print(f"written: {shown}  {len(data):,} bytes  sha256 {hashlib.sha256(data).hexdigest()}")
    print("\nThe images hold the light's keys and Wi-Fi credentials. Keep them private.")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("dump", type=Path, help="a public flash dump of the firmware")
    parser.add_argument("--settings", type=Path, required=True, help="directory of the reads of one light's settings stores")
    parser.add_argument("--name", required=True, help="the light, for the file names")
    parser.add_argument("--firmware", default="1.5.40", choices=firmwares.versions(), metavar="VERSION",
                        help="the firmware of the dump, which the tools offer (default 1.5.40)")
    parser.add_argument("--out", type=Path, default=ROOT / "access" / "images", help="where to write (default: access/images)")
    args = parser.parse_args()
    if any(ch in args.name for ch in "/\\") or args.name in (".", ".."):
        parser.error("--name is used in file names: no slashes")
    try:
        return run(args)
    except BuildFailed as exc:
        print(f"FAILED: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
