# Offline chain emulator

These scripts run parts of a BK7231N firmware image in Unicorn to check
the OverBLEwn chain before anything is sent to a light. They need a
decrypted application image (see `docs/firmware-matrix-plan.md` for where
images come from) and the packages in `dev/requirements.txt`.

Run them from the repository root:

```
python dev/emulator/emulate-ble-ota-v2.py <app.bin>              # 25 checks
python dev/emulator/emulate-ble-thumb-entry-v2.py <app.bin>      # 31 checks
python dev/emulator/emulate-ble-heap-placement.py <app.bin>
python dev/emulator/emulate-ble-allocation-chain.py <app.bin>
python dev/emulator/test_resident_stub.py <app.bin> --profile 1.5.40   # 34 checks
python dev/emulator/test_tools.py <app.bin> --profile 1.5.40           # 22 checks
```

All of them pass on the 1.5.21 application image. The last two also pass
on 1.5.40. The 31-check run is the gate for every change to this folder.

## What is tested

The four older scripts are written for the 1.5.21 image. Their
addresses are constants at the top of `emulate-ble-ota-v2.py`. The last
two take any image whose firmware has a profile in `dev/profiles/`, and
find its addresses with `dev/locate.py`.

| Script | What it runs |
| --- | --- |
| `emulate-ble-ota-v2.py` | The real memory allocator, packet decoder and code gadget, driven by assembled payloads that are entered in ARM mode. 25 checks pass. |
| `emulate-ble-thumb-entry-v2.py` | The same chain with the write value placed where the Bluetooth stack puts it, which makes every payload enter in Thumb mode. 31 checks pass. |
| `emulate-ble-heap-placement.py`, `model-ble-heap-placement.py` | The real allocator against a written-down model of its rules, on five invented free lists. |
| `emulate-ble-allocation-chain.py` | The real allocator and decoder in one memory image, on four invented free lists. Only a layout with the two receive blocks side by side redirects the callback. |
| `test_resident_stub.py` | The resident program the tools install (`tools/stub.S`), in the images the tools ship, sent through an image's real Bluetooth access callback and decoder. It also compares the record the firmware keeps after the callback slot with that of 1.5.21, the code of the flash and reboot routines with that of 1.5.21, and runs the image's own allocator and decoder on the tools' first write. 34 checks. |
| `test_tools.py` | The tools' own code, as shipped, against an image: `install_stub.py`, `flash_test.py`, `install_kickstart.py`, `reboot.py` and the one-shot `install.py` flow, with a flash held in memory for the driver and a link that ends every forty writes, or on which the light starts again and loses the program. It drives scripted device/firmware choices, scan retries, failed overflows, wrong firmware, failures before and after the header, and creates a temporary private environment for the bootstrap check. 22 checks. |

The two chain scripts stop the emulator at the flash routines, the stock
Bluetooth handler and the reset routine, and model those calls instead of
running them. `test_resident_stub.py` does the same, and also stops at
the stock callback: it runs the image's decoder in the callback's place.

## What is not tested

- The payloads in `payloads/` belong to an earlier design that entered
  code through a gadget in the firmware. The tools in `tools/` use the
  resident program in `tools/stub.S` instead. That program is checked by
  `test_resident_stub.py`: against 1.5.21 and 1.5.40 with the stage images
  the tools ship, and against 1.5.32 and 1.6.0 with stage images assembled
  for the addresses found in each (`dev/locate.py`). It has run on lights
  for 1.5.21 and 1.5.40.
- The flash routines and the reboot routine are not run. The checks stop
  at their entry and model them, which shows that the program calls the
  addresses that were found, not what the routines do. For 1.5.32, 1.5.40
  and 1.6.0, `dev/same_code.py` shows that they are the same code as in
  1.5.21, where they ran on lights.
- The free lists are invented. Whether a light's two receive blocks sit
  side by side is decided when the light starts.
- Nothing here shows whether memory runs code on the chip, or how the
  flash driver and the boot loader behave.

## Payloads

`payloads/` holds the assembled payloads the two chain scripts send, with
their assembly sources. Two scripts rebuild them with `clang` and `nm`:

```
python dev/emulator/payloads/ota-v2-build.py         # ARM payloads
python dev/emulator/payloads/ota-v2-thumb-build.py   # Thumb payloads
```

Rebuilding gives the same bytes as the `.bin` files in this folder.
