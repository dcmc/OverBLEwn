#!/usr/bin/env python3
"""Catalogue the public BK7231N flash dumps and test their packet decoders.

For every dump in access/flashdumps/ this script:

  1. finds the firmware containers in the dump (the boot loader and the
     application, and any image waiting in the staging area),
  2. decrypts the boot loader and the application and writes them to
     access/extracted/<dump name>/,
  3. reads the firmware family, version, firmware key, SDK version and
     build stamp from the application's strings,
  4. searches the application for the first 16 bytes of the routines
     that the OverBLEwn chain uses in firmware 1.5.21,
  5. runs the decoder test of test_firmware_line.py once per distinct
     application image.

Dumps that hold the same application are listed together, so each image
is tested once. The decrypted images stay in access/ and out of Git. The
results file holds names, hashes, version numbers and addresses only.
No light is contacted.

A matching entry signature only shows that a routine starts with the
same bytes as in 1.5.21. It does not show that the routine is unchanged.

  python dev/firmware_census.py                      # every dump
  python dev/firmware_census.py --match 1.5.21       # dumps whose name contains this
  python dev/firmware_census.py --skip-decoder       # no emulator run
"""

import argparse
import hashlib
import io
import json
import re
import sys
import traceback
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import importlib

bk7231 = importlib.import_module("bk7231tools.__main__")
from bk7231tools.analysis import flash, rbl  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DUMPS = ROOT / "access" / "flashdumps"
EXTRACTED = ROOT / "access" / "extracted"
RESULTS = ROOT / "dev" / "results" / "census.json"
LAYOUTS = (flash.FLASH_LAYOUTS["ota_1"], flash.FLASH_LAYOUTS["ota_big"])
MAGIC = rbl.Header.MAGIC
decrypt_code = vars(bk7231)["__decrypt_code_partition"]

ROM = 0x10000                     # the application's address in the processor's memory

# The first 16 bytes of routines in the 1.5.21 application image. Each is
# unique in that image.
SIGNATURES = {
    "decoder": ("0xC2568", "f7b50192002900d181e0002800d17ee0"),
    "allocator": ("0xB41F8", "f7b5002801d100205ce00029fbd00429"),
    "gatt_callback": ("0xB7618", "f0b51478a9b0071c0e1c5568002c02d0"),
    "gadget": ("0x2F8A6", "08b503690068984708bde8239b00c358"),
    "stock_callback": ("0x82EE5", "b58fb0002800d123e1051c04ac201c00"),
    "flash_read": ("0x9BD64", "70b5061c0d1c141c18f0cefc0368002b"),
    "flash_erase": ("0x9BDA8", "38b5051c0c1c18f0adfc8368002b03d0"),
    "flash_write": ("0x9BD86", "70b5061c0d1c141c18f0bdfc4368002b"),
    "reset": ("0x44A89", "b5fdf7f5f908bd08b596f0e1ff08bd08"),
}


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def blob_hash(data):
    """The name Git gives a file's contents; the FlashDumps listing uses it."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def find_all(data, needle, limit=4):
    hits, pos = [], data.find(needle)
    while pos >= 0 and len(hits) < limit:
        hits.append(pos)
        pos = data.find(needle, pos + 1)
    return hits


def containers(data):
    """Every firmware container in the dump that parses and whose payload
    checksum holds: (flash offset, layout, container)."""
    found = []
    pos = data.find(MAGIC)
    while pos >= 0:
        for layout in LAYOUTS:
            stream = io.BytesIO(data)
            stream.seek(pos)
            try:
                container = rbl.Container.from_bytestream(stream, layout)
            except (ValueError, StopIteration):      # not a header, or another layout
                continue
            if container.payload is not None:        # None: payload checksum failed
                found.append((pos, layout, container))
                break
        pos = data.find(MAGIC, pos + 1)
    return found


def identify(code):
    """Family, version, keys and SDK of an application, from its strings.

    Every Tuya application image holds its own name as a string, followed
    by its version number as the next string. That pair is the family and
    the version. The SDK version and the build stamp come from a banner
    that only newer builds carry.
    """
    info = {"app": None, "version": None}
    app = re.search(rb"apps/([A-Za-z0-9_]+)/src/", code)
    if app:
        info["app"] = app.group(1).decode()
        version = re.search(re.escape(app.group(1)) + rb"\x00(\d+\.\d+\.\d+)\x00", code)
        info["version"] = version.group(1).decode() if version else None
    if info["app"] is None:
        # Older builds keep the name and version as a pair of strings, without the path string.
        pair = re.search(rb"\x00([a-z][a-z0-9_]{5,39})\x00(\d+\.\d+\.\d+)\x00", code)
        if pair:
            info["app"], info["version"] = pair.group(1).decode(), pair.group(2).decode()
    info["keys"] = sorted({key.decode() for key in re.findall(rb"\x00(key[a-z0-9]{13})\x00", code)})
    banner = re.search(rb"TuyaOS V:([\d.]+) BS:([\d.]+)_PT:([\d.]+)_", code)
    info["sdk"], info["bootloader"], info["protocol"] = (
        [part.decode() for part in banner.groups()] if banner else (None, None, None))
    build = re.search(rb"BUILD AT:(\d{4}_\d\d_\d\d_\d\d_\d\d_\d\d)", code)
    info["build"] = build.group(1).decode() if build else None
    return info


def signature_hits(code):
    hits = {}
    for name, (address, hex_bytes) in SIGNATURES.items():
        found = find_all(code, bytes.fromhex(hex_bytes))
        hits[name] = [ROM + offset for offset in found] if found else None
    return hits


def decoder_test(code):
    """test_firmware_line.py on one application image."""
    sys.path.insert(0, str(ROOT / "dev"))
    import test_firmware_line as line
    from unicorn import UcError
    result = {"decoder": None, "overflow": None}
    try:
        decoder = line.find_decoder(code)
        result["decoder"] = hex(decoder)
        result["overflow"] = [line.run_case(code, decoder, count) for count in (20, 21, 64)]
    except ValueError as exc:
        result["note"] = str(exc)
    except UcError as exc:
        result["note"] = f"emulator fault: {exc}"
    return result


def catalogue(name, run_decoder):
    """The results row of one dump."""
    path = DUMPS / name
    row = {"name": name, "status": "ok", "containers": []}
    try:
        data = path.read_bytes()
        row["bytes"], row["blob"] = len(data), blob_hash(data)
        if len(data) < 0x12A000:
            row["status"] = "too small for a BK7231N dump"
            return row
        app_code = None
        for offset, layout, container in containers(data):
            header = container.header
            entry = {"name": header.name, "offset": offset, "algorithm": int(header.algo),
                     "version": header.version, "payload_sha256": sha256(container.payload)}
            partition = next((p for p in layout.partitions if p.name == header.name), None)
            if header.name in ("bootloader", "app") and header.algo == rbl.OTAAlgorithm.NONE:
                code = bytes(decrypt_code(partition, container.payload))
                folder = EXTRACTED / Path(name).stem
                folder.mkdir(mode=0o700, parents=True, exist_ok=True)
                target = folder / f"{header.name}.bin"
                target.write_bytes(code)
                target.chmod(0o600)
                entry["sha256"] = sha256(code)
                if header.name == "app":
                    app_code = code
            row["containers"].append(entry)
        if app_code is None:
            row["status"] = ("no application container in the dump" if not any(c["name"] == "app" for c in row["containers"])
                             else "application container present but not decrypted")
        else:
            row["application"] = dict(identify(app_code), sha256=sha256(app_code),
                                      signatures=signature_hits(app_code))
            if run_decoder:
                row["application"]["decoder"] = decoder_test(app_code)
    except Exception as exc:                          # keep one bad file from stopping the census
        row["status"] = f"error: {type(exc).__name__}: {exc}"
        row["traceback"] = traceback.format_exc()
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--match", help="catalogue only dumps whose name contains this text")
    parser.add_argument("--skip-decoder", action="store_true", help="do not run the decoder test")
    parser.add_argument("--output", type=Path, default=RESULTS, help="results file (default: dev/results/census.json)")
    args = parser.parse_args()
    names = sorted(p.name for p in DUMPS.iterdir() if p.name.endswith(".bin") and (not args.match or args.match in p.name))
    print(f"{len(names)} dumps", flush=True)
    with ProcessPoolExecutor() as pool:
        rows = [row for row in pool.map(catalogue, names, [not args.skip_decoder] * len(names), chunksize=4)]
    rows.sort(key=lambda row: row["name"])
    # One record per distinct application image; the dumps that hold it are counted, not listed.
    images = {}
    for row in rows:
        if row["status"] == "ok":
            app = row["application"]
            image = images.setdefault(app["sha256"], dict(app, dumps=0, bootloaders=set()))
            image["dumps"] += 1
            image["bootloaders"].update(c["sha256"] for c in row["containers"] if c["name"] == "bootloader")
    slim = []
    for row in rows:
        slim.append({key: row[key] for key in ("name", "bytes", "blob", "status")}
                    | ({"image": row["application"]["sha256"]} if "application" in row else {}))
    for image in images.values():
        image["bootloaders"] = sorted(image["bootloaders"])
    report = {"images": sorted(images.values(), key=lambda image: (image["app"] or "~", image["version"] or "", image["sha256"])),
              "dumps": slim}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=1) + "\n")
    # The full record of every dump, with its containers, stays with the dumps it describes.
    if args.output == RESULTS:
        detail = EXTRACTED / "census-detail.json"
        detail.write_text(json.dumps(rows, indent=1) + "\n")
        detail.chmod(0o600)
    counts = {}
    for row in rows:
        counts[row["status"].split(":")[0]] = counts.get(row["status"].split(":")[0], 0) + 1
    print(f"{len(rows)} dumps: {counts}; {len(images)} distinct application images", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
