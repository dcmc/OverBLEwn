#!/usr/bin/env python3
"""Write docs/firmware-matrix.md from the census results.

The page is generated, so that it always agrees with dev/results/census.json.
Change the census, not the page.

  python dev/firmware_census.py          # first: refresh the results
  python dev/firmware_matrix.py         # then: refresh this page
"""

import json
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "dev" / "results" / "census.json"
PROFILES = ROOT / "dev" / "profiles"
MATRIX = ROOT / "docs" / "firmware-matrix.md"
LIGHT_KEY = "key8u54q9dtru5jw"


def version_key(image):
    try:
        return tuple(int(part) for part in image["version"].split("."))
    except (AttributeError, ValueError):
        return (0,)


def decoder_cell(image):
    decoder = image["decoder"]
    if decoder["overflow"] == [0, 1, 44]:
        return f"overflow reproduced, decoder at `{decoder['decoder']}`"
    if decoder["decoder"]:
        return f"decoder entry found at `{decoder['decoder']}`, no overflow reproduced"
    return "no decoder with the known entry bytes"


def chain_cell(version):
    """The result of the resident-program check, from its record in dev/profiles/."""
    path = PROFILES / f"{version}.json"
    if not path.exists():
        return "not emulated"
    record = json.loads(path.read_text())
    shown = {"device-proven": {"1.5.21": "run on two lights", "1.5.40": "run on one light"},
             "beta": "offered by the tools as a beta; not run on a light"}
    where = shown.get(record["status"], "not run on a light")
    if isinstance(where, dict):
        where = where.get(version, "run on a light")
    return f"{record['emulator_checks']} checks passed; {where}"


def main():
    report = json.loads(RESULTS.read_text())
    images, dumps = report["images"], report["dumps"]
    status = Counter(row["status"] for row in dumps)
    named = sum(image["app"] is not None for image in images)
    versioned = sum(image["version"] is not None for image in images)
    overflow = sum(image["decoder"]["overflow"] == [0, 1, 44] for image in images)
    entry_found = sum(image["decoder"]["decoder"] is not None for image in images)
    light = [image for image in images if LIGHT_KEY in image["keys"]]
    lines = [
        "# Firmware matrix",
        "",
        "This page is generated from `dev/results/census.json` by",
        "`dev/firmware_matrix.py`. It describes the public dumps of the",
        "[BK7231N folder of openshwprojects/FlashDumps](https://github.com/openshwprojects/FlashDumps/tree/main/IoT/BK7231N)",
        "as catalogued by `dev/firmware_census.py`. No light was contacted.",
        "",
        "## Totals",
        "",
        "| | Count |",
        "| --- | --- |",
        f"| Dumps in the folder | {len(dumps)} |",
        f"| Dumps decrypted | {status['ok']} |",
        f"| Distinct application images | {len(images)} |",
        f"| Dumps with a boot loader but no application container | {status['no application container in the dump']} |",
        f"| Files too small to be a dump (boot ROM and eFuse companions) | {status['too small for a BK7231N dump']} |",
        f"| Images that reproduce the decoder overflow | {overflow} |",
        f"| Images with no decoder that has the known entry bytes | {len(images) - entry_found} |",
        f"| Images with a family name in a form the census recognises | {named} of {len(images)} |",
        f"| Images with a version string in a form the census recognises | {versioned} of {len(images)} |",
        "",
        "## How to read the decoder column",
        "",
        "The decoder test runs the real packet decoder of an image in an",
        "emulator and counts the bytes it changes after a 20-byte buffer. The",
        "three numbers are for a 20-byte, a 21-byte and a 64-byte payload.",
        "The 1.5.21 result is 0, 1 and 44.",
        "",
        "\"No decoder with the known entry bytes\" is not a negative result.",
        "It means the first 16 bytes of the decoder differ in that build, or",
        "that the routine is elsewhere. Those images have not been tested.",
        "",
        "A reproduced overflow is not a reproduced installation. The rest of",
        "the chain is checked separately: the resident program that the tools",
        "install is run in an emulator against a firmware image's own code",
        "(`dev/emulator/test_resident_stub.py`). Its result is in the last",
        "column of the table below and in `dev/profiles/`. In that check the",
        "flash routines and the reboot routine are stopped at their entry and",
        "modelled, not run. The same check compares their code with the code",
        "of 1.5.21, where they ran on lights, and finds it the same.",
        "",
        "## The light line",
        "",
        f"Images whose application carries the firmware key `{LIGHT_KEY}`.",
        "",
        "| Version | Application | Image SHA-256 prefix | Dumps | SDK | Decoder | Resident program |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for image in sorted(light, key=version_key):
        lines.append(
            f"| {image['version'] or '-'} | {image['app'] or '-'} | `{image['sha256'][:12]}` | "
            f"{image['dumps']} | {image['sdk'] or '-'} | {decoder_cell(image)} | "
            f"{chain_cell(image['version'])} |")
    light_overflow = sum(image["decoder"]["overflow"] == [0, 1, 44] for image in light)
    lines += [
        "",
        f"{len(light)} images carry the key. {light_overflow} of them reproduce the",
        "decoder overflow. The dumps counted under one image all hold the same",
        "application bytes, whatever their file names say.",
        "",
        "## What this census does not cover",
        "",
        "- The Tuya OTA images for versions 1.5.29 and 1.6.3. They have no public",
        "  dump and are not in this count.",
        "- The 38 dumps with no application container. One, a 1.5.40 dump,",
        "  was examined: it holds the application bytes of the other 1.5.40",
        "  dumps, but no header in front of the staging area for them. The",
        "  reason for the others was not established.",
        "- The Tuya firmware versions before 1.5.21. They are out of scope, so",
        "  their images are catalogued and decoder-tested but nothing more.",
        "- Whether the resident program works on a light for any version other",
        "  than 1.5.21 and 1.5.40. For 1.5.32 and 1.6.0 it is emulated only.",
        "- Whether the memory at the callback slot runs code on the chip for",
        "  1.5.40 and 1.6.0, where the slot is at a different address than in",
        "  1.5.21.",
        "",
    ]
    MATRIX.write_text("\n".join(lines))


if __name__ == "__main__":
    main()
