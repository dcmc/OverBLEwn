# OverBLEwn

OverBLEwn installs new firmware on a Tuya light over Bluetooth, with no
serial cable and no opening the case. It was written for lights on the
Beken BK7231N chip running Tuya firmware 1.5.21.

It uses a bug in the light's Bluetooth software. The light accepts
Bluetooth writes from any device in range, and the code that reassembles
those writes into packets copies more bytes than its buffer can hold. That
overflow gives control over a write pointer in the light's memory, and
from there over the light's flash. The description of the bug and of the
whole chain is in [docs/exploit.md](docs/exploit.md).

## Read this first

- **Use it on lights you own.** Replacing firmware on a device that is not
  yours is illegal in most places.
- **The change is permanent.** The new firmware replaces the original one.
  Restoring the original firmware needs a serial connection to the chip.
  Nothing in the light's own software will bring it back.
- **Read before you write.** The tools can read a light's firmware version
  and wiring first. Do that before you change anything, so you know what
  you are starting from.
- **The first step may need a power cycle.** The bug only works
  when two memory areas happen to sit side by side, and that is decided
  when the light starts. If the first step does not take, the light is
  left as it was. Power-cycle it and try again.

## What was tested

- Lights: two RGB flood lights on a CBU module, Tuya firmware 1.5.21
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

## Tuya T1 / BK7238 lights

The T1-U-HL module (FCC ID `2ANDL-T1-U-HL`) uses a BK7238. One such light
reported Tuya firmware `1.0.23` and advertised the `FD50` Bluetooth service.
It exposed the `FD50` write, notify and read characteristics, rather than
the `1910` service and `2B11`/`2B10` characteristics used by this installer.
`scan.py` labels these interfaces so an FD50 light is not mistaken for a
supported target.

The install chain also relies on BK7231N firmware RAM addresses, its BLE
packet handler and its flash partition layout. A BK7238 Kickstart image alone
does not make that chain work on T1. The [T1-U LibreTiny board definition](https://docs.libretiny.eu/boards/t1-u/)
uses `bk72xx: board: t1-u` for ESPHome and documents a different download
partition. [ESPHome Kickstart](https://github.com/libretiny-eu/esphome-kickstart/releases)
publishes a separate BK7238 Tuya image.

For initial wireless installation, [UnTuyaOS3](https://github.com/tuya-cloudcutter/UnTuyaOS3)
provides a T1-specific Wi-Fi AP workflow. Its [compatibility list](https://github.com/tuya-cloudcutter/UnTuyaOS3/wiki/Device-Compatibility)
includes `oem_t1_light` firmware `1.0.23` among versions expected to work.
The version match is a compatibility lead, not a verified install on this
particular light. Its wiring and ESPHome output pins still need to be
identified for the final configuration.

## What you need

- A Linux computer with Bluetooth and the `clang` assembler, if you want
  to rebuild the payload from source.
- Python 3 with the packages in `tools/requirements.txt`.
- The light, powered on and within Bluetooth range. It does not need to be
  in pairing mode, but both test lights were in that state when the chain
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

python scan.py                                     # 1. find the light and its address
python install_stub.py AA:BB:CC:DD:EE:FF           # 2. put the small program in the light's memory
python flash_test.py AA:BB:CC:DD:EE:FF             # 3. check that flash access works
python compare_flash.py AA:BB:CC:DD:EE:FF dump.bin  # 4. optional: confirm the firmware version
python read_config.py AA:BB:CC:DD:EE:FF ../lightdata # 5. read the light's wiring and firmware version
python install_kickstart.py AA:BB:CC:DD:EE:FF --image kickstart-bk7231n-tuya-2026-10-06.ota.ug.bin
python reboot.py AA:BB:CC:DD:EE:FF                   # 7. restart; the light installs the image
```

What each step does:

1. **Find the light.** `scan.py` lists nearby devices that advertise Tuya's
   Bluetooth service. The light shows up as `TY`.
2. **Install the program.** `install_stub.py` sends three Bluetooth
   writes. The program lives in the light's memory and disappears at the
   next power cycle.
3. **Test flash access.** `flash_test.py` erases, writes and reads back
   eight bytes in the last sector of the staging area, then erases it
   again. It must end with `OK`.
4. **Confirm the firmware.** `compare_flash.py` compares the light's
   program area with a public 2 MB flash dump of the same firmware, block
   by block. Every block must match.
5. **Read the configuration.** `read_config.py` reads the two settings
   stores of the light, about 35 minutes in total, and prints the firmware
   version, the wiring record and a matching ESPHome snippet. The files it
   writes contain the light's keys and Wi-Fi credentials. Keep them private
   and delete them when you are done.
6. **Write the kickstart.** `install_kickstart.py` erases the staging
   area, writes the image, and checks every block against what was sent.
   It writes the part of the image that the boot loader looks for last. It
   stops before restarting the light unless you pass `--reset`.
7. **Restart.** `reboot.py` restarts the light. On startup the boot loader
   installs the image from the staging area. Leave the light powered on
   while it does.

After the last step the light runs the kickstart and opens a Wi-Fi
network named `kickstart-bk7231n-tuya`. Connect to it, open
`http://192.168.4.1`, and follow the
[LibreTiny guide](https://docs.libretiny.eu/docs/flashing/esphome) to give
the light your Wi-Fi settings and upload an ESPHome build.

## Reading a light's wiring

The light's own settings name the pin behind each colour channel. The
snippet that `read_config.py` prints is a starting point for the ESPHome
configuration. For one of the test lights it was:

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
| `tools/stub.S` | the program that runs inside the light |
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

## License

MIT. See [LICENSE](LICENSE).
