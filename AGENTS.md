# Notes for AI agents

This file is for AI agents working in this repository. It says what is
here, what must not be done, and how to check a change.

OverBLEwn installs new firmware on a Tuya light over Bluetooth. It does
this through a weakness in the light's software, using a small program
that runs inside the light. How it works is in
[docs/exploit.md](docs/exploit.md).

## Before anything else

- **Most of `tools/` talks to a real light.** Every script there except
  `build_stub.py` works over Bluetooth. The install tools replace the
  light's firmware for good: restoring the original firmware needs a
  serial connection to the chip.
- **Work offline unless the user asks for a live run.** Run a script in
  `tools/` against a light only when the user asks for it, and only
  against a light they have named.
- **Only firmware 1.5.21 has been run on lights.** The tools carry the
  addresses of that firmware alone. Versions 1.5.32, 1.5.40 and 1.6.0
  pass in the emulator only. Do not add a version to the install tools
  on the strength of the emulator. That takes a run on a light and the
  owner's decision.
- **`install_kickstart.py` is the point of no return.** Once it has
  written the image's first sector, the boot loader installs the image
  the next time the light starts.

## Private material stays out of Git

`access/` holds everything that must not be committed. Git already
ignores it, and so does it ignore `.venv/` and `development old/`.

| Path in `access/` | Contents |
| --- | --- |
| `flashdumps/` | public flash dumps, under their original file names |
| `extracted/` | the decrypted application and boot loader of each dump, in one folder per dump |
| `ota/` | Tuya OTA images that have no public dump |
| `kickstart/` | the ESPHome kickstart file the installer checks |
| `backups/` | copies made before risky operations |

- Public dumps can hold the Wi-Fi credentials and device keys of their
  previous owners. Never commit anything from `access/`, and never
  quote what a dump's settings contain.
- Files that `read_config.py` or `dump_flash.py` write hold the keys
  and Wi-Fi credentials of the light they were read from. Keep them
  private and out of Git.
- No decrypted firmware image is committed. Tests take the path of an
  image in `access/extracted/`.

## Setting up

The offline tests need Python 3.12 with the packages in
`dev/requirements.txt`. That file includes the tools' own packages, so
one environment serves both. No Bluetooth adapter is needed for anything
in `dev/`. For example:

```
uv venv .venv --python 3.12
uv pip install --python .venv -r dev/requirements.txt
```

Any other way of making the same environment works as well.

## What is where

| Path | Contents |
| --- | --- |
| `tools/` | the programs that talk to a light, and `stub.S`, the program that runs inside it. `tools/README.md` describes each script |
| `docs/` | how the exploit works, the flash layout, and the plan and results of testing other firmware versions |
| `dev/` | offline tests and the tools that support them; nothing here contacts a light |
| `examples/` | ESPHome configuration examples |

The record of what has and has not been shown for each firmware version
is in [docs/firmware-matrix-plan.md](docs/firmware-matrix-plan.md).

## Offline tests

Run these from the repository root, with the path of a decrypted
application image. The results below are for the 1.5.21 image.

| Command | Result when all is well |
| --- | --- |
| `python dev/emulator/emulate-ble-thumb-entry-v2.py <app.bin>` | 31 of 31 checks pass |
| `python dev/emulator/emulate-ble-ota-v2.py <app.bin>` | 25 of 25 checks pass |
| `python dev/emulator/test_resident_stub.py <app.bin>` | 25 of 25 checks pass |
| `python dev/emulator/emulate-ble-heap-placement.py <app.bin>` | every comparison passes |
| `python dev/emulator/emulate-ble-allocation-chain.py <app.bin>` | one line per free-list layout, four in all |
| `python dev/test_firmware_line.py <app.bin>` | 0, 1 and 44 bytes changed |
| `python dev/simulate_install.py`, run from `tools/` | 2 of 2 simulations pass |

`dev/emulator/README.md` explains what each test runs and what it
leaves out.

## Checks that a change must pass

- **After any change in `dev/emulator/`:** the 31-check test still
  passes on the 1.5.21 image.
- **After any change to `tools/stub.S` or `tools/build_stub.py`:**
  rebuilding gives the three SHA-256 values listed in `tools/README.md`.
  Rebuild with `python build_stub.py --memread` from `tools/`. It needs
  `clang` with the ARMv5 target and `nm`.
- **After finding addresses in another firmware:** an address that
  `dev/locate.py` finds is a candidate until
  `test_resident_stub.py --profile <version>` passes with it. On the
  1.5.21 image the search finds the addresses known from the lights.

## Files that are generated

Edit the script that makes these files, not the files.

| File | Made by |
| --- | --- |
| `docs/firmware-matrix.md` | `python dev/firmware_matrix.py` |
| `dev/results/census.json` | `python dev/firmware_census.py`, with the dumps in `access/flashdumps/` |
| `dev/profiles/<version>.json` | `test_resident_stub.py --record dev/profiles/<version>.json` |

The census also writes the decrypted images to `access/extracted/`.
No script downloads the dumps; they were placed in `access/flashdumps/`
by hand from the public FlashDumps collection.

## Git practice

- `master` is the default branch. `firmware-matrix` is kept at the same
  commit as `master`. To commit a change to both, commit on `master`,
  move `firmware-matrix` to the same commit, and push both.
- Make small commits, each with a message that says what changed and
  why. Commit with the identity already configured in the repository.
- Do not rewrite history or force a push unless the user asks for it.

## Scope

Firmware versions before 1.5.21 are out of scope. They are catalogued
and given the decoder test, and nothing more.
