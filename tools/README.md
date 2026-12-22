# Tools

`install.py` is the one-shot interactive installer. From the repository
root:

```
python3 tools/install.py
```

It finds nearby Tuya lights, asks which one to use and which firmware it
runs, checks the firmware and flash, writes and verifies the kickstart,
restarts the light and checks for the kickstart Wi-Fi network. It also
creates a private `.venv/` at the repository root and installs
`requirements.txt` there by itself on the first run, so no pip packages
need to be installed on the host. The host needs Python 3.10 or newer
with `venv` support, Bluetooth, and network access on that first run.
Later runs reuse the environment. Every run writes a private timestamped
log under `access/logs/` (ignored by Git).

Useful options:

```
python3 tools/install.py --firmware 1.5.40
python3 tools/install.py --address AA:BB:CC:DD:EE:FF --firmware 1.5.40 --yes
python3 tools/install.py --image kickstart-bk7231n-tuya-2026-10-06.ota.ug.bin --dry-run
```

`--dry-run` checks the image and prints the write plan without scanning
or contacting a light. Without `--image`, the tested release is used if
it is found in `access/kickstart/`, `tools/` or the repository root;
otherwise the script asks for its path.

The one-shot installer asks for a typed `yes` before the permanent write
unless `--yes` is given. If the light starts again during the write and
loses the resident program, the session puts the program back and
continues the step. If the program cannot be put back before the header
sector is written, the script explains that nothing installable is in
the staging area, asks for a power cycle and starts the sequence over in
the same run. Once the header write has begun it never rescans, erases
or rewrites; it stops and says the image may be in place and to leave
the light powered on.

The other scripts are the individual steps. Each takes the Bluetooth
address of the light as its first argument and the firmware the light
runs as `--firmware VERSION`. The default is 1.5.21, which has been run
on two lights. 1.5.40 has been run on one. Install the packages first if
you run these scripts directly:

```
pip install -r requirements.txt
```

The tools cannot read a light's firmware version before the first write,
because that write uses an address that differs between firmwares. Name
the firmware the light really runs. Once the program is installed, the
tools read sums of blocks of the light's program area and compare them
with public flash dumps of that firmware; `install_stub.py`,
`flash_test.py` and `install_kickstart.py` stop when they differ.

`bleak` is needed for every tool. `bk7231tools` and `pycryptodome` are
needed by `read_config.py` only.

The light ends every Bluetooth connection about 30 seconds after making
it. The scripts that run longer open a new connection every 20 seconds and
repeat the step they were on. Every step is safe to repeat.

If a new connection finds that the program is gone, as it is after a power
cycle or when the light starts again by itself, the script sends the three
writes of `install_stub.py` again and goes on with its step. That works
only when the overflow takes on that start of the light; otherwise the
script stops, and the light needs a power cycle.

Put the light in pairing mode first, so that it blinks slowly. Every run
of the tools on a light has been made in that state.

## Order of use

| Script | Purpose |
| --- | --- |
| `install.py` | One-shot interactive installer: scan, choose a light and firmware, test, write the kickstart, reset |
| `scan.py` | List nearby devices that advertise Tuya's Bluetooth service |
| `install_stub.py` | Put the resident program in the light's memory, then check that the light runs the firmware named |
| `flash_test.py` | Check the firmware, then erase, write and read back eight bytes in the staging area |
| `compare_flash.py` | Compare the light's program area with public dumps of its firmware, or with a reference file, block by block |
| `read_config.py` | Read the settings stores and print the wiring record and firmware version |
| `read_pins.py` | Read which pins the running firmware drives |
| `dump_flash.py` | Copy a flash range to a file |
| `install_kickstart.py` | Write the kickstart image, verify it, optionally restart |
| `reboot.py` | Restart the light |

`install_stub.py` comes first after every power cycle. The program it
installs lives in memory and is gone after the next power cycle.

`flash_test.py` is the step that shows the chain works on a light. Run it
before anything that stays on the flash.

## The resident program

`stub.S` is the program that runs inside the light. It is assembled at the
addresses it will occupy in the light, which differ from one firmware to
the next. It has two pieces that together are 212 bytes. `build_stub.py`
assembles it and writes three images:

| File | Contents |
| --- | --- |
| `stub-stage1.bin` | stage 1: replaces the function pointer and handles the first commands |
| `stub-stage2.bin` | stage 2: the flash and reset commands |
| `stub-stage2-mem.bin` | a variant of stage 2 in which the checksum command copies memory instead; `read_pins.py` uses it and puts the standard one back afterwards |

The three images for firmware 1.5.40 are in `stubs/1.5.40/`, under the
same names. The tools load the images of the firmware named with
`--firmware` and check them against the checksums in that firmware's
profile in `dev/profiles/`.

Rebuilding needs `clang` with the `armv5te-none-eabi` target and `nm`. The
images came from this source. Rebuilding gives the same bytes.

```
python build_stub.py --memread                   # the images of 1.5.21, in this directory
python build_stub.py --firmware 1.5.40           # the images of another firmware, in stubs/<version>/
sha256sum stub-stage*.bin stubs/*/*.bin
```

A tool refuses to run when an image does not match the checksum recorded
for its firmware, which was made when the image passed the emulator check.

SHA-256 of the images in this directory:

| File | SHA-256 |
| --- | --- |
| `stub-stage1.bin` | `03a04c0eb7c08d6d9ae6b5dcdea3bbb5f357d10fcd440e87c299b02ec360a47a` |
| `stub-stage2.bin` | `1b07c45df2c9b419e07eaf418c83539b4fb31171a5ba302ba0d759f5b5b7da6c` |
| `stub-stage2-mem.bin` | `f197a497094b83c658dcfca9a81fda00ab2a6be46dd817b8ce844ef43b3128af` |

## Reading a light's settings

`read_config.py` writes two files to the directory you give it. They hold
the light's device keys and Wi-Fi credentials. They are created with owner
access only. Delete them when you are done and do not commit them.

`read_config.py` takes about 35 minutes. It resumes if interrupted: run it
again with the same arguments.

`dump_flash.py` reads any flash range. 20 bytes come back per request,
about 55 bytes a second.

## Writing the kickstart

`install_kickstart.py` accepts only the release file it was tested with
and checks its SHA-256. `--dry-run` checks the image and prints the plan
without contacting the light. Before it erases anything it checks that
the light runs the firmware named. For a firmware that is a beta it then
asks for a typed `yes`, unless `--yes` is given. The run stops before the
restart unless you pass `--reset`.

After the image is written it is in the staging area for good. The boot
loader installs it at the next start, whether or not the light was
restarted by the script.

When the script sends the restart, the light restarts at once and stops
answering. The session sends the reset once and waits up to ten seconds
for the link to drop, then reports whether the restart was confirmed.
Nothing is wrong if the link drops: the light has already left the stock
firmware behind and its boot loader installs the staged image on that
start.
