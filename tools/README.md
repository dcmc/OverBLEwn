# tools

`install.py` is the one-shot installer. Run it from the repository root:

```
python3 tools/install.py
```

## One-shot installer

The installer creates `.venv/` in the repository root and installs the
packages from `tools/requirements.txt` there on the first run. The host
needs Python 3.10 or newer with `venv` support, Bluetooth, and network
access on that first run. Later runs reuse the environment. Every run
writes a timestamped log to `access/logs/`, which Git ignores.

Without `--image`, the tested kickstart release is used if it is in
`access/kickstart/`, `tools/` or the repository root. Otherwise the
script asks for its path. Options:

```
python3 tools/install.py --firmware 1.5.40
python3 tools/install.py --address AA:BB:CC:DD:EE:FF --firmware 1.5.40 --yes
python3 tools/install.py --image kickstart-bk7231n-tuya-2026-10-06.ota.ug.bin --dry-run
```

The script works through these steps:

1. `scan_candidates()` lists Tuya devices advertising the A201 or FD50
   interface. You pick a light and firmware version. FD50 devices are
   refused.
2. `install_stub.install_once()` sends the three writes that put the
   resident program in RAM and checks that it answers. If the overflow
   did not take, the script asks for a power cycle and retries.
3. `flash_test.test()` compares the light's program area with public
   dump checksums and runs the erase, write, read-back and erase test in
   the last sector of the staging area.
4. The script asks for typed `yes` unless `--yes` was passed.
5. `install_kickstart.install()` erases the staging area, writes the
   image, verifies it, writes the header sector last, and sends the reset
   through `Session.reset()`.

`Session` reconnects when the light ends a link, which it does about 30
seconds after each connection. When a new connection finds the resident
program gone, `Session.reinstall()` sends the three install writes again
and repeats the step in progress. A light can restart by itself during a
write; this is how the run continues. If the program cannot be put back
before the header sector is written, the installer asks for a power cycle
and starts over in the same process. After `on_header` has been called,
it never restarts the sequence or erases anything. `Session.reset()`
waits up to ten seconds for the link to drop and reports whether the
restart was confirmed.

## How the exploit works

`stub.S` is the resident program. `build_stub.py` assembles it into two
stages:

| File | Contents |
| --- | --- |
| `stub-stage1.bin` | stage 1: replaces the callback function pointer and handles the first commands |
| `stub-stage2.bin` | stage 2: flash read, erase, write, checksum and reset commands |
| `stub-stage2-mem.bin` | variant used by `read_pins.py`; its checksum command copies memory instead |

The images for 1.5.21 are in this directory; those for 1.5.40 are in
`stubs/1.5.40/`. `firmwares.py` checks each image against its profile in
`dev/profiles/` and supplies that firmware's addresses and staging area.

The chain:

1. `bk_ble.overflow_packet()` sends the 55-byte write that overflows the
   fragment buffer and changes the reassembly copy address to the GATT
   callback slot.
2. Stage 1 replaces the callback pointer. It parks the copy address in a
   spare part of the packet buffer, reads command words from writes, and
   passes normal requests to the stock handler. Stage 2 is loaded once
   with command 6.
3. Commands read, erase and write flash through the raw flash driver.
   Results come back inside normal device-info replies.
4. `install_kickstart.py` writes the kickstart into the staging area and
   verifies it. The boot loader installs it on the next start because
   the staging header differs from the application header.

Rebuilding the program images needs `clang` with the `armv5te-none-eabi`
target and `nm`:

```
python build_stub.py --memread                   # 1.5.21 images, in this directory
python build_stub.py --firmware 1.5.40           # images in stubs/1.5.40/
sha256sum stub-stage*.bin stubs/*/*.bin
```

SHA-256 of the 1.5.21 images:

| File | SHA-256 |
| --- | --- |
| `stub-stage1.bin` | `03a04c0eb7c08d6d9ae6b5dcdea3bbb5f357d10fcd440e87c299b02ec360a47a` |
| `stub-stage2.bin` | `1b07c45df2c9b419e07eaf418c83539b4fb31171a5ba302ba0d759f5b5b7da6c` |
| `stub-stage2-mem.bin` | `f197a497094b83c658dcfca9a81fda00ab2a6be46dd817b8ce844ef43b3128af` |

The full description of the bug and chain is in
[../docs/exploit.md](../docs/exploit.md).
