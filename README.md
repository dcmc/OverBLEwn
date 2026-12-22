# OverBLEwn

<img src="docs/overblewn-logo-v2.png" alt="OverBLEwn" width="128">

OverBLEwn installs an ESPHome kickstart image on Tuya BK7231N lights over
Bluetooth. It needs no serial cable and the light does not have to be
opened. Firmware 1.5.21 and 1.5.40 are supported.

## One-shot installer

Requirements:

- Linux with BlueZ and a working Bluetooth adapter.
- Python 3.10 or newer with the standard `venv` module.
- Network access on the first run. The installer creates `.venv/` in this
  directory and installs the packages from `tools/requirements.txt` there.
  No pip packages need to be installed on the host.
- The tested kickstart image,
  `kickstart-bk7231n-tuya-2026-10-06.ota.ug.bin`, from the
  [esphome-kickstart releases](https://github.com/libretiny-eu/esphome-kickstart/releases).
  Put it in the repository root, in `tools/`, or in `access/kickstart/`,
  or pass `--image`. The installer checks the SHA-256 and rejects any
  other file.
- The light powered on, in Bluetooth range, and in pairing mode (slow
  blink).

Run from the repository root:

```
python3 tools/install.py
```

The installer scans for Tuya lights and lists each one with its Bluetooth
address, name, signal strength and interface. Choose a light and the
firmware it runs. Only the A201 interface is supported; FD50 devices are
listed but cannot be chosen.

It then installs a small resident program in the light's RAM, compares
the light's firmware with checksums from public dumps of the version you
chose, and runs an erase, write and read-back test in the staging area.
Nothing from that test is left on the light. Before erasing the staging
area it asks you to type `yes`. It writes the kickstart image, verifies
every block, writes the header sector last, and restarts the light.
`--yes` skips the typed confirmation.

If the light restarts while the script is writing, the script puts the
resident program back and continues. If that fails before the header
sector is written, it asks you to power-cycle the light and starts the
scan again in the same run. After the header write has begun it does not
erase or rewrite the image. Leave the light powered on.

Options:

```
python3 tools/install.py --firmware 1.5.40
python3 tools/install.py --address AA:BB:CC:DD:EE:FF --firmware 1.5.40 --yes
python3 tools/install.py --image kickstart-bk7231n-tuya-2026-10-06.ota.ug.bin --dry-run
python3 tools/install.py --help
```

`--dry-run` checks the image and prints the write plan without scanning
or contacting a light.

Each run writes a timestamped log to `access/logs/`. That directory is
ignored by Git.

After the restart the light opens a Wi-Fi network named
`kickstart-bk7231n-tuya`. Join it, open `http://192.168.4.1`, and follow
the [LibreTiny guide](https://docs.libretiny.eu/docs/flashing/esphome) to
give the light your Wi-Fi settings and upload an ESPHome build. The
installer checks for the network with `nmcli` if it is available.

## How the exploit works

The light runs a Tuya Bluetooth Low Energy service that accepts writes
from any device in range without pairing or authentication. A write
declares a packet length, and the code that reassembles fragments into
packets copies the declared bytes into a 20-byte buffer without checking
the length.

A 55-byte write overflows that buffer and changes fields in the 24-byte
state object next to it. One of those fields is the address where the
reassembly code copies the next fragment. After the overflow, every
Bluetooth write places chosen bytes at a chosen address.

The GATT callback calls a function pointer in static RAM at `0x3F9284`
on firmware 1.5.21. The overflow points the copy address there, and
further writes put a resident program there that handles flash commands
and forwards normal packets to the original handler. Each firmware
version uses its own address and program images.

The firmware's own flash functions refuse to write the staging area. The
lower-level flash driver does not check the address, so the resident
program calls it directly to erase, write and read the staging area
(`0x12A000`, size `0xA6000`). It writes the kickstart image there and
reads it back through the same driver to verify it.

At every start-up the boot loader compares the first 96 bytes of the
staging area with the application area. If they differ, it checks the
staged image and copies it over the application. Writing a valid image to
the staging area and restarting the light is enough to install it. The
original firmware is overwritten.

The resident program lives in RAM and is gone after a power cycle. It
also only works when two memory blocks happen to sit next to each other
at start-up. When they do not, the first writes have no effect; the light
is unchanged and can be power-cycled to try again.

The full chain, addresses for 1.5.40, and mitigation notes are in
[docs/exploit.md](docs/exploit.md).
