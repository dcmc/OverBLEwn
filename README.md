# OverBLEwn

<img src="docs/overblewn-logo-v2.png" alt="OverBLEwn" width="128">

OverBLEwn installs new firmware on a Tuya device over Bluetooth, with no
serial cable and no opening the case. It was written for devices on the
Beken BK7231N chip running Tuya firmware 1.5.21.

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

## What was tested

- Devices: two RGB flood lights on a CBU module, Tuya firmware 1.5.21
  (`oem_bk7231n_light_ty`, SDK 3.3.40).
- Image: the official ESPHome kickstart for BK7231N
  (`kickstart-bk7231n-tuya-2026-10-06.ota.ug.bin`, LibreTiny release
  v26.10.06).
- Host: Linux with BlueZ and a Bluetooth adapter.

Every fixed memory address in the tools belongs to the 1.5.21 firmware image. The same
bug is present in later builds that were examined, but the tools have not
been adapted to them. The [offline firmware-line test](docs/firmware-line-testing.md)
records the tested versions and the limits of the emulator result. The
[firmware matrix plan](docs/firmware-matrix-plan.md) tracks the work of
testing the full chain against public firmware images.


## What you need

- A Linux computer with Bluetooth and the `clang` assembler, if you want
  to rebuild the payload from source.
- Python 3 with the packages in `tools/requirements.txt`.
- The device, powered on and within Bluetooth range. It does not need to be
  in pairing mode, but both test devices were in that state when the chain
  was run on them.
- The kickstart image. Download it from the
  [esphome-kickstart releases](https://github.com/libretiny-eu/esphome-kickstart/releases)
  page. The tools check its SHA-256 and refuse any other file.

## Step by step

Run everything from the `tools` directory. The Bluetooth address comes
from the first step.

```
cd tools
pip install -r requirements.txt

python scan.py                                     # 1. find the device and its address
python install_stub.py AA:BB:CC:DD:EE:FF           # 2. put the small program in the device's memory
python flash_test.py AA:BB:CC:DD:EE:FF             # 3. check that flash access works
python compare_flash.py AA:BB:CC:DD:EE:FF dump.bin  # 4. optional: confirm the firmware version
python read_config.py AA:BB:CC:DD:EE:FF ../devicedata # 5. read the device's wiring and firmware version
python install_kickstart.py AA:BB:CC:DD:EE:FF --image kickstart-bk7231n-tuya-2026-10-06.ota.ug.bin
python reboot.py AA:BB:CC:DD:EE:FF                   # 7. restart; the device installs the image
```

What each step does:

1. **Find the device.** `scan.py` lists nearby devices that advertise Tuya's
   Bluetooth service. The device shows up as `TY`.
2. **Install the program.** `install_stub.py` sends three Bluetooth
   writes. The program lives in the device's memory and disappears at the
   next power cycle.
3. **Test flash access.** `flash_test.py` erases, writes and reads back
   eight bytes in the last sector of the staging area, then erases it
   again. It must end with `OK`.
4. **Confirm the firmware.** `compare_flash.py` compares the device's
   program area with a public 2 MB flash dump of the same firmware, block
   by block. Every block must match.
5. **Read the configuration.** `read_config.py` reads the two settings
   stores of the device, about 35 minutes in total, and prints the firmware
   version, the wiring record and a matching ESPHome snippet. The files it
   writes contain the device's keys and Wi-Fi credentials. Keep them private
   and delete them when you are done.
6. **Write the kickstart.** `install_kickstart.py` erases the staging
   area, writes the image, and checks every block against what was sent.
   It writes the part of the image that the boot loader looks for last. It
   stops before restarting the device unless you pass `--reset`.
7. **Restart.** `reboot.py` restarts the device. On startup the boot loader
   installs the image from the staging area. Leave the device powered on
   while it does.

After the last step the device runs the kickstart and opens a Wi-Fi
network named `kickstart-bk7231n-tuya`. Connect to it, open
`http://192.168.4.1`, and follow the
[LibreTiny guide](https://docs.libretiny.eu/docs/flashing/esphome) to give
the device your Wi-Fi settings and upload an ESPHome build.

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
| `tools/bk_ble.py` | shared code: the Bluetooth link, commands, and connections |
| `tools/*.py` | one script per step |
| `tools/README.md` | notes on each tool |
| `examples/` | ESPHome configuration examples |
| `dev/simulate_install.py` | an offline test of the image installer |
| `dev/test_firmware_line.py` | an offline test of the packet decoder in other firmware versions |
| `dev/emulator/` | the offline tests that run the real allocator, decoder and Bluetooth callback of a firmware image |
| `dev/locate.py` | finds, in another firmware version, the addresses the resident program uses |
| `dev/requirements.txt` | the packages the offline tests need |
| `AGENTS.md` | instructions for AI agents working in this repository |

## License

MIT. See [LICENSE](LICENSE).
