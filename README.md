# OverBLEwn

<img src="docs/overblewn-logo-v2.png" alt="OverBLEwn" width="128">

OverBLEwn installs new firmware on a Tuya device over Bluetooth, with no
serial cable and no opening the case. It was written for devices on the
Beken BK7231N chip running Tuya firmware 1.5.21. Firmware 1.5.40 is
supported as well: the whole chain has been run on a device on 1.5.40.

It uses a bug in the device's Bluetooth software. The device accepts
Bluetooth writes from any other device in range, and the code that reassembles
those writes into packets copies more bytes than its buffer can hold. That
overflow gives control over a write pointer in the device's memory, and
from there over the device's flash. The description of the bug and of the
whole chain is in [docs/exploit.md](docs/exploit.md).

## Quick Note

- **The first step may need a power cycle.** The bug only works
  when two memory areas happen to sit side by side, and that is decided
  when the device starts. If the first step does not take, the device is
  left as it was. Power-cycle it and try again.
- **The scripts put the program back if it is lost.** The program lives
  in the device's memory and is gone when the device starts again, whether
  by a power cycle or by itself. A script that finds it gone on its next
  connection sends the three writes of `install_stub.py` again and goes
  on, provided the overflow takes on the new start. Otherwise it stops.

## What was tested

- Devices: two RGB flood lights on a CBU module, Tuya firmware 1.5.21
  (`oem_bk7231n_light_ty`, SDK 3.3.40). One of them was later flashed with
  1.5.40, from a public dump, and the chain was run on it again.
- Image: the official ESPHome kickstart for BK7231N
  (`kickstart-bk7231n-tuya-2026-10-06.ota.ug.bin`, LibreTiny release
  v26.10.06).
- Host: Linux with BlueZ and a Bluetooth adapter.

The memory addresses the tools use belong to one firmware version. They
are 1.5.21's by default and 1.5.40's with `--firmware 1.5.40`. The same
bug is present in 1.5.32 and 1.6.0 as well, but the tools do not accept
those versions. The [offline firmware-line test](docs/firmware-line-testing.md)
records the tested versions and the limits of the emulator result. The
[firmware matrix plan](docs/firmware-matrix-plan.md) tracks the work of
testing the full chain against public firmware images.


## What you need

- A Linux computer with Bluetooth. The `clang` assembler is needed only
  if you want to rebuild the payload from source.
- Python 3.10 or newer with its standard `venv` support. The one-shot
  installer creates a private environment in `.venv/` and installs the
  packages in `tools/requirements.txt` there by itself, so no pip
  packages need to be installed on the host. The first run needs network
  access to download them; later runs reuse the environment. If you run
  the individual scripts instead, install the packages in
  `tools/requirements.txt` into a Python environment yourself.
- The device, powered on, within Bluetooth range and in pairing mode (it
  blinks slowly). Every run of the tools on a device has been made in that
  state.
- The kickstart image. Download it from the
  [esphome-kickstart releases](https://github.com/libretiny-eu/esphome-kickstart/releases)
  page. The tools check its SHA-256 and refuse any other file. The
  one-shot installer looks for the tested release in `access/kickstart/`,
  `tools/` and the repository root, and asks for a path if it is missing.

## One-shot install

From the repository root, one command finds nearby Tuya lights, asks
which one to use and which firmware it runs, checks the light, writes
and verifies the kickstart image, restarts the light and reports whether
the kickstart Wi-Fi network appeared:

```
python3 tools/install.py
```

The installer sets up its own `.venv/` on the first run, so nothing needs
to be installed on the host besides Python and Bluetooth. It lists each
Tuya light it hears with its Bluetooth address, name, signal and
interface, refuses the unsupported FD50 interface, and waits for a
power cycle and rescan if no supported light is present. It asks for a
typed `yes` before the permanent write unless `--yes` is given.

If the light starts again during the run and loses the resident program,
the installer puts the program back and carries on. If that fails before
the header sector is written, it explains that nothing installable is in
the staging area, asks you to power-cycle the light and starts the
sequence over in the same run. Once the header write has begun it never
erases or rewrites the staging area; it stops and tells you to keep the
light powered on.

Every run writes a timestamped log under `access/logs/` (ignored by Git),
including the environment setup and every retry. Useful options:

```
python3 tools/install.py --firmware 1.5.40
python3 tools/install.py --address AA:BB:CC:DD:EE:FF --firmware 1.5.40 --yes
python3 tools/install.py --image kickstart-bk7231n-tuya-2026-10-06.ota.ug.bin --dry-run
python3 tools/install.py --help
```

`--dry-run` checks the image and prints its write plan without scanning
or contacting a light.

## Manual step by step

The one-shot command above runs these steps for you. To run them one at
a time, for example to inspect a step, run everything from the `tools`
directory. The Bluetooth address comes from the first step.

```
cd tools
pip install -r requirements.txt

python scan.py                                     # 1. find the device and its address
python install_stub.py AA:BB:CC:DD:EE:FF           # 2. put the small program in the device's memory
python flash_test.py AA:BB:CC:DD:EE:FF             # 3. check that flash access works
python compare_flash.py AA:BB:CC:DD:EE:FF          # 4. optional: confirm the firmware version
python read_config.py AA:BB:CC:DD:EE:FF ../devicedata # 5. read the device's wiring and firmware version
python install_kickstart.py AA:BB:CC:DD:EE:FF --image kickstart-bk7231n-tuya-2026-10-06.ota.ug.bin
python reboot.py AA:BB:CC:DD:EE:FF                   # 7. restart; the device installs the image
```

These commands are for a device on firmware 1.5.21. For 1.5.40, add
`--firmware 1.5.40` to each command and read
[Firmware 1.5.40](#firmware-1540) below.

What each step does:

1. **Find the device.** `scan.py` lists nearby devices that advertise Tuya's
   Bluetooth service. The device shows up as `TY`.
2. **Install the program.** `install_stub.py` sends three Bluetooth
   writes. The program lives in the device's memory and disappears at the
   next power cycle. The script then reads sums of blocks of the
   device's program area through the program and compares them with public
   flash dumps of the firmware. If they differ, the device runs another
   firmware and nothing has been changed.
3. **Test flash access.** `flash_test.py` erases, writes and reads back
   eight bytes in the last sector of the staging area, then erases it
   again. It must end with `OK`. It makes the same comparison of the
   firmware first and stops if the device is not on the firmware named.
4. **Confirm the firmware.** `compare_flash.py` compares the device's
   whole program area with public 2 MB flash dumps of the same firmware,
   block by block, or with the blocks of a file that you name. Every block
   must match.
5. **Read the configuration.** `read_config.py` reads the two settings
   stores of the device, about 35 minutes in total, and prints the firmware
   version, the wiring record and a matching ESPHome snippet. The files it
   writes contain the device's keys and Wi-Fi credentials. Keep them private
   and delete them when you are done.
6. **Write the kickstart.** `install_kickstart.py` checks the firmware
   the same way, then erases the staging area, writes the image, and
   checks every block against what was sent. It writes the part of the
   image that the boot loader looks for last. It stops before restarting
   the device unless you pass `--reset`.
7. **Restart.** `reboot.py` restarts the device. On startup the boot loader
   installs the image from the staging area. Leave the device powered on
   while it does.

After the last step the device runs the kickstart and opens a Wi-Fi
network named `kickstart-bk7231n-tuya`. Connect to it, open
`http://192.168.4.1`, and follow the
[LibreTiny guide](https://docs.libretiny.eu/docs/flashing/esphome) to give
the device your Wi-Fi settings and upload an ESPHome build.

## Firmware 1.5.40

The tools accept firmware 1.5.40. Add `--firmware 1.5.40` to every
command. The whole chain was run on one device on 1.5.40, on 2026-12-04:
the program ran, the firmware check matched all 631 blocks of the program
area, the flash test passed, and the kickstart was written, verified and
installed by the boot loader at a restart.

What was shown offline, before that:

- Against a public image of 1.5.40, the overflow, the program and the
  tools' own steps pass in the emulator: 34 checks on the program and 9
  on the tools.
- The flash and reboot routines of 1.5.40 are the same code as in 1.5.21,
  where they ran on two devices.
- The public dumps of 1.5.40 carry the same boot loader as 1.5.21, so a
  staged image is installed in the same way.

On the device the first write needed one power cycle, as on 1.5.21. On
the next start the program ran at the memory address it uses in 1.5.40,
which is not the one it uses in 1.5.21, and the flash driver erased,
wrote and read back in the staging area.

```
python install_stub.py AA:BB:CC:DD:EE:FF --firmware 1.5.40   # 2. install; then the firmware check
python flash_test.py AA:BB:CC:DD:EE:FF --firmware 1.5.40      # 3. the step that shows the chain works
python compare_flash.py AA:BB:CC:DD:EE:FF --firmware 1.5.40   # 4. optional: every block of the program area
```

- **Name the firmware the device really runs.** The tools cannot read the
  firmware version before the first write, because that write uses an
  address that differs between firmwares. With the wrong one, the device
  may misbehave until it is power-cycled. That first write changes
  nothing on the flash.
- **The first write may need a power cycle**, as with 1.5.21.
- **Stop when the firmware check fails.** It compares 25 blocks of the
  device's program area with public dumps of 1.5.40.
- **`flash_test.py` is the real test.** It ends with `OK` only if the
  program runs on the device and the flash driver erases, writes and
  reads back in the staging area. Nothing it does stays on the flash.
- **The other steps are the same as for 1.5.21**, each with
  `--firmware 1.5.40`.

Keep the output of these steps. It is the record of how the chain behaves
on a device that runs 1.5.40.

## Reading a device's wiring

The device's own settings name the pin behind each colour channel. The
snippet that `read_config.py` prints is a starting point for the ESPHome
configuration. For one of the test devices it was:

```yaml
output:
  - platform: libretiny_pwm
    id: out_red
    pin: P26
    frequency: 2000 Hz
  - platform: libretiny_pwm
    id: out_green
    pin: P6
    frequency: 2000 Hz
  - platform: libretiny_pwm
    id: out_blue
    pin: P24
    frequency: 2000 Hz

light:
  - platform: rgb
    name: Light
    red: out_red
    green: out_green
    blue: out_blue
```

A complete example is in `examples/`. How the settings are stored is
described in [docs/flash-layout.md](docs/flash-layout.md).

## Repository layout

| Path | Contents |
| --- | --- |
| `docs/exploit.md` | how the exploit works, what it affects, and how to fix it |
| `docs/flash-layout.md` | the flash map, the settings stores, and the pin registers |
| `docs/firmware-line-testing.md` | decoder test results for later firmware versions |
| `docs/firmware-matrix-plan.md` | the plan for testing the chain against public firmware images |
| `tools/stub.S` | the program that runs inside the device |
| `tools/build_stub.py` | assembles `stub.S` into the images the tools send |
| `tools/stubs/` | the images built for firmware 1.5.40 |
| `tools/firmwares.py` | loads what the tools need for a firmware version: its addresses, images and reference sums |
| `tools/bk_ble.py` | shared code: the Bluetooth link, commands, and connections |
| `tools/*.py` | one script per step |
| `tools/README.md` | notes on each tool |
| `examples/` | ESPHome configuration examples |
| `dev/simulate_install.py` | an offline test of the image installer |
| `dev/test_firmware_line.py` | an offline test of the packet decoder in other firmware versions |
| `dev/emulator/` | the offline tests that run the real allocator, decoder and Bluetooth callback of a firmware image |
| `dev/profiles/` | one file per firmware version: its addresses, image checksums and reference sums, written by the emulator check |
| `dev/locate.py` | finds, in another firmware version, the addresses the resident program uses |
| `dev/same_code.py` | compares the code of two firmware images |
| `dev/requirements.txt` | the packages the offline tests need |
| `AGENTS.md` | instructions for AI agents working in this repository |

## License

MIT. See [LICENSE](LICENSE).
