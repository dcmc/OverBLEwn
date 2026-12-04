# Tools

Every script takes the Bluetooth address of the light as its first
argument. Install the packages first:

```
pip install -r requirements.txt
```

`bleak` is needed for every tool. `bk7231tools` and `pycryptodome` are
needed by `read_config.py` only.

The light ends every Bluetooth connection about 30 seconds after making
it. The scripts that run longer open a new connection every 20 seconds and
repeat the step they were on. Every step is safe to repeat.

## Order of use

| Script | Purpose |
| --- | --- |
| `scan.py` | List nearby devices that advertise Tuya's Bluetooth service |
| `install_stub.py` | Put the resident program in the light's memory |
| `flash_test.py` | Erase, write and read back eight bytes in the staging area |
| `compare_flash.py` | Compare the light's flash with a reference file, block by block |
| `read_config.py` | Read the settings stores and print the wiring record and firmware version |
| `read_pins.py` | Read which pins the running firmware drives |
| `dump_flash.py` | Copy a flash range to a file |
| `install_kickstart.py` | Write the kickstart image, verify it, optionally restart |
| `reboot.py` | Restart the light |

`install_stub.py` comes first after every power cycle. The program it
installs lives in memory and is gone after the next power cycle.

## The resident program

`stub.S` is the program that runs inside the light. It is assembled at the
addresses it will occupy in the light, in two pieces that together are 212
bytes. `build_stub.py` assembles it and writes three images:

| File | Contents |
| --- | --- |
| `stub-stage1.bin` | stage 1: replaces the function pointer and handles the first commands |
| `stub-stage2.bin` | stage 2: the flash and reset commands |
| `stub-stage2-mem.bin` | a variant of stage 2 in which the checksum command copies memory instead; `read_pins.py` uses it and puts the standard one back afterwards |

Rebuilding needs `clang` with the `armv5te-none-eabi` target and `nm`. The
images in this directory came from this source. Rebuilding gives the same
bytes.

```
python build_stub.py --memread
sha256sum stub-stage*.bin
```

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
without contacting the light. The run stops before the restart unless you
pass `--reset`.

After the image is written it is in the staging area for good. The boot
loader installs it at the next start, whether or not the light was
restarted by the script.
