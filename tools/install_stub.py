#!/usr/bin/env python3
"""Install the resident stub on the light and check that it answers.

Three writes on one connection, a quarter of a second apart (the fragment
numbers must increase):

  W1    the overflow (55 bytes): points the decoder's copy address at the
         GATT callback slot (0x3F9284 in firmware 1.5.21)
  ARM   fragment 1 + stage 1 (92 bytes): the callback slot and the code
         that follows it
  LOAD  fragment 2 + command 6 + stage 2 (120 bytes)

From then on every write goes to the stub (see stub.S): a genuine request
is forwarded to the stock handler and answered, and a command frame is
executed.

The stub lives in RAM only. A power cycle removes it. This script changes
nothing on the flash.

The overflow reaches the copy address only if two memory blocks happen to
be neighbours, which is decided when the light first receives a Bluetooth
packet after power-up. If they are not, the writes are acknowledged and
nothing else happens. Power-cycle the light and run this again.

The other scripts send these three writes themselves when a new
connection finds the program gone, as it is after a power cycle or a
restart of the light, and go on with the step in progress.

The address of the callback slot and the program images belong to one
firmware. Name the firmware the light runs with --firmware. Once the stub
answers, the script reads sums of blocks of the program area and compares
them with public flash dumps of that firmware, which shows that the light
runs it.
"""

import argparse
import asyncio

from bleak import BleakClient

import firmwares
from bk_ble import FINGERPRINT_STEP, InstallFailed, Light, NOTIFY_UUID, Session, check_firmware


INSTALLED = "installed"         # the program answered after the three writes
INACTIVE = "inactive"           # the writes were carried out, but the program does not answer
UNAVAILABLE = "unavailable"     # the light could not be reached for the writes


async def install_once(address, firmware):
    """Connect once, send the three writes and ask the program to answer.
    Returns (status, detail) with status INSTALLED, INACTIVE or UNAVAILABLE.
    Only INSTALLED shows that the program is active on this start of the light."""
    try:
        async with BleakClient(address, timeout=15) as client:
            light = Light(client, firmware)
            await client.start_notify(NOTIFY_UUID, lambda _s, d: light.notifications.append(bytes(d)))
            try:
                await light.install()
            except Exception as exc:
                return UNAVAILABLE, f"{type(exc).__name__}: {str(exc)[:70]}"
            try:
                if await light.readmem(firmware.test_sector, 5) != b"\xff" * 20:
                    raise RuntimeError("a flash read did not come back through a reply")
                await light.reply()
            except Exception as exc:
                return INACTIVE, f"{type(exc).__name__}: {exc}"
            return INSTALLED, ""
    except Exception as exc:
        return UNAVAILABLE, f"{type(exc).__name__}: {str(exc)[:70]}"


async def run(address, firmware):
    status, detail = await install_once(address, firmware)
    if status == UNAVAILABLE:
        print(f"the install writes could not be sent ({detail})")
        print("The stub is not installed on this boot. Power-cycle the light and run this again.")
        return 2
    print("stub installed")
    if status == INACTIVE:
        print(f"the stub does not answer ({detail})")
        print("The stub is not active on this boot. Power-cycle the light and run this again.")
        return 1
    print("the stub answers: a flash read came back through a normal reply")
    session = Session(address, firmware)
    try:
        bad = await check_firmware(session)
    except InstallFailed as exc:
        print(f"FAILED: {exc}; {session.connections} connections, {session.writes} writes", flush=True)
        return 1
    finally:
        await session.close()
    checked = firmware.blocks_checked(FINGERPRINT_STEP)
    if bad:
        print(f"The light does not run firmware {firmware.version}: {len(bad)} of {checked} "
              "sampled blocks of the program area differ from public dumps of that firmware.")
        print("Nothing has been changed. Power-cycle the light and run this again with the right --firmware.")
        return 3
    print(f"the light runs firmware {firmware.version}: all {checked} sampled blocks of the "
          "program area match public dumps of that firmware")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("address", help="Bluetooth address of the light, e.g. AA:BB:CC:DD:EE:FF")
    firmwares.add_argument(parser)
    args = parser.parse_args()
    firmware = firmwares.load(args.firmware)
    if firmware.notice:
        print(firmware.notice, flush=True)
    return asyncio.run(run(args.address, firmware))


if __name__ == "__main__":
    raise SystemExit(main())
