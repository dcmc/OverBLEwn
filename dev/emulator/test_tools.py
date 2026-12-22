#!/usr/bin/env python3
"""Run the tools against a firmware image in the emulator.

The tools' own code, as shipped, is run against a device that exists only
in the emulator: the image's real Bluetooth access callback and packet
decoder, with the program images the tools ship for the firmware installed
in it. Two things stand in for hardware:

  - the flash, a 2 MB array in memory that the erase, write and read
    routines act on, as the driver would;
  - the reply the stock firmware sends to a request, which is built here
    from the memory the program stores its results in, in the form the
    tools expect.

What this covers is the tools' side of the chain on a firmware: the bytes
they send, with that firmware's addresses and images, and the logic that
reads the results back, reconnects, checks the firmware and writes the
staging area. It also runs the one-shot installer's scan, selection,
retry, reset and private-environment logic against scripted prompts and
the emulated light. It does not show how the real flash driver or the
Bluetooth stack of the device behave; `test_resident_stub.py` records what
can be shown of that.

With `--dump`, the program area of a public flash dump is placed in the
emulated flash, so that the reference sums of the firmware's profile are
compared with real bytes. Without it, the program area holds bytes with
the same sums.

  python dev/emulator/test_tools.py <app.bin> --profile 1.5.40 [--dump <dump.bin>]
"""

import argparse
import asyncio
import contextlib
import io
import random
import struct
import sys
import tempfile
from pathlib import Path

from bleak.exc import BleakError
from bleak.exc import BleakGATTProtocolError
from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "dev"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import bk_ble  # noqa: E402
import firmwares  # noqa: E402
import flash_test  # noqa: E402
import fwtool  # noqa: E402
import install  # noqa: E402
import install_kickstart  # noqa: E402
import install_stub  # noqa: E402
import locate  # noqa: E402
import reboot  # noqa: E402
import test_resident_stub as resident  # noqa: E402


class Device(resident.Light):
    """One firmware image in the emulator, with a flash and a note of each forwarded write."""

    def __init__(self, image, profile, firmware, flash):
        super().__init__(image, profile, firmware.stage("stage1"), firmware.stage("stage2"))
        self.flash = flash
        self.boot = (image, profile, firmware, flash)   # what a new start of the light is made from
        self.forwarded = 0                       # writes handed to the stock handler by the last write
        self.last_decoded = None

    def write(self, value, attribute=0x2B11):
        self.forwarded = 0
        return super().write(value, attribute)

    def serve(self):
        uc, kind = self.uc, self.pending
        self.pending = None
        if kind == "stock_callback":
            event = uc.reg_read(UC_ARM_REG_R0)
            data = self.get(event + 0x10)
            length = struct.unpack("<H", uc.mem_read(event + 0xC, 2))[0]
            decoded = self.decode(data, length)
            self.stock_calls.append((self.bytes(data, length), decoded))
            self.forwarded += 1
            self.last_decoded = decoded
            uc.reg_write(UC_ARM_REG_R0, 0)
        elif kind in ("flash_read", "flash_write", "flash_erase"):
            address, second, count = (uc.reg_read(r) for r in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2))
            self.flash_calls.append((kind, (address, second, count)))
            if kind == "flash_read":
                uc.mem_write(second, bytes(self.flash[address:address + count]))
            elif kind == "flash_write":
                self.flash[address:address + count] = bytes(uc.mem_read(second, count))
            else:                                             # erase(address, size): the size is the second argument
                self.flash[address:address + second] = b"\xff" * second
            uc.reg_write(UC_ARM_REG_R0, 0)
        elif kind == "reboot":
            self.resets.append(True)
            return False
        return True


class Client:
    """A Bluetooth link to the emulator: writes reach the device's access
    callback, and a request that the stock handler decodes completely is
    answered with six notifications. The link ends by itself after
    `end_after` writes, as a light ends it after about 30 seconds."""

    def __init__(self, device, link_state):
        self.device, self.link_state = device, link_state
        self.sent = 0
        self.connected = True
        self.callback = None

    is_connected = property(lambda self: self.connected)

    async def connect(self):
        pass                                  # the link to the emulator is up at once

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        self.connected = False

    async def start_notify(self, _uuid, callback):
        self.callback = callback

    async def write_gatt_char(self, _uuid, value, response=True):
        await asyncio.sleep(0)                   # let the event loop run, as a real write would
        self.sent += 1
        if not self.device.write(bytes(value)):        # the reset command: the light reboots without answering
            self.connected = False
            raise BleakError("the light is rebooting")
        if self.forwarded_request_answered():
            for notification in reply(self.device, value):
                self.callback(None, notification)
        if self.sent == self.link_state.get("restart_at"):
            CURRENT["device"] = Device(*self.device.boot)       # the light starts again: the program is gone, the flash is kept
            self.connected = False
            raise BleakError("the light ended the link")
        if self.link_state["att_error_at"] == self.sent and len(value) == 20 and value[2] == 0x30:
            raise BleakGATTProtocolError("ATT error")        # a request the light answers, but with an error
        if self.sent == self.link_state["end_after"]:
            self.connected = False
            raise BleakError("the light ended the link")

    def forwarded_request_answered(self):
        if self.device.forwarded and getattr(self.device, "last_decoded", None) == 0:
            self.device.forwarded = 0
            return True
        return False

    async def disconnect(self):
        self.connected = False


def reply(device, request):
    """The six notifications the stock firmware sends for a request, with the
    program's result bytes in the place the firmware copies them into."""
    seq = struct.unpack_from(">I", request, 4)[0]
    body = bytearray(b"\x0f" * 84)                       # the device-information reply, 84 bytes
    body[55:77] = device.bytes(device.profile["marker"], 22)
    raw = struct.pack(">IIHH", seq + 1, seq, 0, len(body)) + bytes(body)
    assembled = b"\x00" + raw + struct.pack(">H", bk_ble.crc16(raw))
    parts = [b"\x00" + bytes([len(assembled)]) + b"\x30" + assembled[:17]]
    rest = assembled[17:]
    number = 1
    while rest:
        parts.append(bytes([number]) + rest[:19])
        rest, number = rest[19:], number + 1
    return parts


LINK = {}
CURRENT = {}


def link(device, end_after, att_error_at=None, restart_at=None):
    """Make every client the tools open a link to the emulator. `att_error_at`
    is the number of a write on each link that the light answers with an
    ATT error after carrying it out. `restart_at` is the number of a write on
    each link at which the light starts again: the link ends and the program
    is gone with the light's memory, while the flash keeps what was written."""
    LINK.update(end_after=end_after, att_error_at=att_error_at, restart_at=restart_at)
    CURRENT["device"] = device
    for module in (bk_ble, install_stub, reboot):
        module.BleakClient = lambda _address, timeout=15: Client(CURRENT["device"], LINK)


def program_area(firmware, flash, dump=None):
    """Fill the program area of the emulated flash: from a public dump, or
    with bytes whose block sums are the firmware's reference sums."""
    reference = firmware.reference
    for index, want in enumerate(reference["sums"]):
        offset = reference["base"] + index * reference["block"]
        if dump is not None:
            flash[offset:offset + reference["block"]] = dump[offset:offset + reference["block"]]
        else:
            share, extra = divmod(want, reference["block"])
            flash[offset:offset + reference["block"]] = bytes([share + 1] * extra + [share] * (reference["block"] - extra))


def check(results, condition, label):
    results.append(bool(condition))
    print(("PASS " if condition else "FAIL ") + label)


class ScriptedInput:
    """Answer input prompts from a list; an unexpected prompt cancels the run."""

    def __init__(self, answers):
        self.answers = list(answers)

    def __call__(self):
        if not self.answers:
            raise EOFError("the test did not expect another prompt")
        return self.answers.pop(0)


async def captured(coro):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = await coro
    return code, out.getvalue()


async def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("image", type=Path)
    parser.add_argument("--profile", default="1.5.21", help="firmware version of the image (default 1.5.21)")
    parser.add_argument("--dump", type=Path, help="a public 2 MB flash dump of this firmware, for the program area")
    args = parser.parse_args()
    try:
        firmware = firmwares.load(args.profile)
    except ValueError as exc:
        parser.error(str(exc))
    image = args.image.read_bytes()
    profile = locate.profile(fwtool.Image(image))
    flash = bytearray(b"\xff" * 0x200000)
    program_area(firmware, flash, args.dump.read_bytes() if args.dump else None)
    device = Device(image, profile, firmware, flash)
    bk_ble.Light.pause = 0                        # no waiting between writes: the emulator answers at once
    staging = slice(firmware.staging_start, firmware.staging_start + firmware.staging_size)
    untouched = bytes(flash)
    results = []
    print(f"== install_stub.py against {args.profile}", flush=True)
    link(device, end_after=1000)
    check(results, await install_stub.run("emulated", firmware) == 0, "install_stub.py installs the program and the firmware check passes")
    check(results, device.get(device.profile["callback_slot"]) == device.profile["callback_slot"] + 5,
          "the program's entry sits in the callback slot")

    print("== flash_test.py", flush=True)
    link(device, end_after=40, att_error_at=7)    # the link ends in the middle of the run; one request gets an ATT error
    check(results, await flash_test.run("emulated", firmware) == 0, "flash_test.py erases, writes and reads back through the link ending")

    print("== a light that is not on the declared firmware", flush=True)
    saved = flash[firmware.reference["base"] + 26 * firmware.reference["block"]]
    flash[firmware.reference["base"] + 26 * firmware.reference["block"]] ^= 0xFF
    check(results, await flash_test.run("emulated", firmware) == 3, "flash_test.py stops before it erases anything")
    flash[firmware.reference["base"] + 26 * firmware.reference["block"]] = saved

    print("== install_kickstart.py", flush=True)
    link(device, end_after=40)                    # the link ends many times in the middle of the run
    rng = random.Random(7)
    staged = b"RBL\x00" + bytes(rng.getrandbits(8) for _ in range(0x2600 - 4))      # a small image: three sectors and a bit
    session = bk_ble.Session("emulated", firmware)
    try:
        await install_kickstart.install(session, staged, do_reset=False)
        outcome = 0
    except bk_ble.InstallFailed:
        outcome = 1
    await session.close()
    data, _ = install_kickstart.plan(staged)
    check(results, outcome == 0 and bytes(flash[staging.start:staging.start + len(data)]) == data,
          "the image is written to the staging area and verified, over a link that ends")
    check(results, bytes(flash[staging.start + len(data):staging.stop]) == b"\xff" * (firmware.staging_size - len(data)),
          "the rest of the staging area is still erased")
    outside = bytearray(flash)
    outside[staging] = untouched[staging]
    check(results, bytes(outside) == untouched, "nothing outside the staging area changed")

    print("== a light that starts again in the middle of the install", flush=True)
    flash[staging] = b"\xff" * firmware.staging_size
    link(device, end_after=1000, restart_at=37)   # the light starts again at the 37th write of every link
    session = bk_ble.Session("emulated", firmware)
    try:
        await install_kickstart.install(session, staged, do_reset=False)
        outcome = 0
    except bk_ble.InstallFailed:
        outcome = 1
    await session.close()
    link(device, end_after=40)
    check(results, outcome == 0 and bytes(flash[staging.start:staging.start + len(data)]) == data,
          "the image is written and verified although the light starts again during the run")
    check(results, session.reinstalls > 0, "the program was put back after each start")
    outside = bytearray(flash)
    outside[staging] = untouched[staging]
    check(results, bytes(outside) == untouched, "nothing outside the staging area changed")

    print("== a light that is not on the declared firmware, at the install step", flush=True)
    flash[firmware.reference["base"] + 26 * firmware.reference["block"]] ^= 0xFF
    before = bytes(flash)
    session = bk_ble.Session("emulated", firmware)
    try:
        await install_kickstart.install(session, staged, do_reset=False)
        outcome = 0
    except bk_ble.InstallFailed:
        outcome = 1
    await session.close()
    check(results, outcome == 1 and bytes(flash) == before, "install_kickstart.py erases nothing")
    flash[firmware.reference["base"] + 26 * firmware.reference["block"]] = saved

    A201 = ("0000a201-0000-1000-8000-00805f9b34fb",)
    FD50 = ("0000fd50-0000-1000-8000-00805f9b34fb",)

    async def one_light(_seconds, include_services=True):
        return {"emulated": ("TY", -55, A201)}

    print("== one-shot: scan, choose from the list, check firmware, write and reset", flush=True)
    flash[staging] = b"\xff" * firmware.staging_size
    before = bytes(flash)
    device.resets.clear()
    link(device, end_after=1000)
    scan_calls = {"n": 0}

    async def changing_scan(seconds, include_services=True):
        scan_calls["n"] += 1
        if scan_calls["n"] == 1:
            return {}
        return {
            "AA:BB:CC:DD:EE:FF": (None, -40, FD50),
            "F8:17:2D:28:A6:76": ("TY", -50, A201),
            "11:22:33:44:55:66": ("TY", -70, A201),
        }

    firmware_choice = str(firmwares.versions().index(args.profile) + 1)
    code, out = await captured(install.orchestrate(
        staged, "test-image.ota.ug.bin", firmware_arg=None, address=None, yes=False,
        input_fn=ScriptedInput(["", "1", "2", firmware_choice, "yes"]),
        scan_fn=changing_scan, scan_seconds=0.01, wifi_probe=lambda: True))
    outside = bytearray(flash)
    outside[staging] = before[staging]
    check(results, code == 0 and bytes(flash[staging.start:staging.start + len(data)]) == data
          and bytes(outside) == before and device.resets == [True],
          "the one-shot installer writes, verifies and resets after a scan retry")
    check(results, "No supported Tuya light" in out and "FD50" in out
          and "F8:17:2D:28:A6:76" in out and "interface A201" in out
          and "the kickstart was written and verified" in out.lower(),
          "it reports scanned lights, refuses the unsupported interface and uses the chosen light")

    print("== one-shot: the first overflow does not take; power-cycle and retry", flush=True)
    flash[staging] = b"\xff" * firmware.staging_size
    link(device, end_after=1000)
    device.resets.clear()
    real_once = install_stub.install_once
    once_calls = {"n": 0}

    async def inactive_once(address, fw):
        once_calls["n"] += 1
        if once_calls["n"] == 1:
            return install_stub.INACTIVE, "simulated inactive start"
        return await real_once(address, fw)

    install_stub.install_once = inactive_once
    try:
        code, out = await captured(install.orchestrate(
            staged, "test-image.ota.ug.bin", firmware_arg=args.profile, address="emulated", yes=True,
            input_fn=ScriptedInput([""]), scan_fn=one_light, scan_seconds=0.01, wifi_probe=lambda: True))
    finally:
        install_stub.install_once = real_once
    check(results, code == 0 and once_calls["n"] == 2 and "did not take on this start-up" in out
          and "press Enter to start again" in out,
          "the one-shot asks for a power cycle when the program does not answer, then carries on")

    print("== one-shot: the light starts again and again during the write", flush=True)
    flash[staging] = b"\xff" * firmware.staging_size
    before = bytes(flash)
    device.resets.clear()
    link(device, end_after=40, restart_at=37)
    code, out = await captured(install.orchestrate(
        staged, "test-image.ota.ug.bin", firmware_arg=args.profile, address="emulated", yes=True,
        input_fn=ScriptedInput([]), scan_fn=one_light, scan_seconds=0.01, wifi_probe=lambda: True))
    outside = bytearray(flash)
    outside[staging] = before[staging]
    check(results, code == 0 and bytes(flash[staging.start:staging.start + len(data)]) == data
          and bytes(outside) == before and CURRENT["device"].resets == [True],
          "the one-shot installs the image through repeated restarts and resets the light")
    check(results, "putting it back" in out, "the session put the resident program back during the one-shot run")

    print("== one-shot: wrong firmware stops before anything is erased", flush=True)
    flash[staging] = b"\xff" * firmware.staging_size
    saved = flash[firmware.reference["base"] + 26 * firmware.reference["block"]]
    flash[firmware.reference["base"] + 26 * firmware.reference["block"]] ^= 0xFF
    before = bytes(flash)
    link(device, end_after=1000)
    code, out = await captured(install.orchestrate(
        staged, "test-image.ota.ug.bin", firmware_arg=args.profile, address="emulated", yes=True,
        input_fn=ScriptedInput([]), scan_fn=one_light, scan_seconds=0.01, wifi_probe=lambda: True))
    still = bytes(flash)
    flash[firmware.reference["base"] + 26 * firmware.reference["block"]] = saved
    check(results, code == 3 and still == before and "does not run firmware" in out,
          "the one-shot stops with exit 3 and leaves the flash untouched on the wrong firmware")

    print("== one-shot: a failure before the header asks for a power cycle and starts over", flush=True)
    flash[staging] = b"\xff" * firmware.staging_size
    before = bytes(flash)
    link(device, end_after=1000)
    device.resets.clear()
    real_install = install_kickstart.install
    install_calls = {"n": 0}

    async def fail_before_header(session, image, do_reset, on_header=None, on_reset=None):
        install_calls["n"] += 1
        if install_calls["n"] == 1:
            raise bk_ble.InstallFailed("simulated failure before the header")
        return await real_install(session, image, do_reset, on_header=on_header, on_reset=on_reset)

    install_kickstart.install = fail_before_header
    try:
        code, out = await captured(install.orchestrate(
            staged, "test-image.ota.ug.bin", firmware_arg=args.profile, address="emulated", yes=True,
            input_fn=ScriptedInput([""]), scan_fn=one_light, scan_seconds=0.01, wifi_probe=lambda: True))
    finally:
        install_kickstart.install = real_install
    outside = bytearray(flash)
    outside[staging] = before[staging]
    check(results, code == 0 and install_calls["n"] == 2
          and "Nothing installable is in the staging area" in out
          and bytes(flash[staging.start:staging.start + len(data)]) == data
          and bytes(outside) == before,
          "the one-shot restarts the whole sequence after a failure before the header")

    print("== one-shot: a failure after the header has begun never retries or erases", flush=True)
    flash[staging] = b"\xff" * firmware.staging_size
    before = bytes(flash)
    link(device, end_after=1000)
    scan_calls = {"n": 0}
    wifi_calls = {"n": 0}

    async def counted_scan(seconds, include_services=True):
        scan_calls["n"] += 1
        return await one_light(seconds, include_services=include_services)

    async def fail_after_header(session, image, do_reset, on_header=None, on_reset=None):
        if on_header is not None:
            on_header()
        raise bk_ble.InstallFailed("simulated failure after the header began")

    install_kickstart.install = fail_after_header
    try:
        code, out = await captured(install.orchestrate(
            staged, "test-image.ota.ug.bin", firmware_arg=args.profile, address="emulated", yes=True,
            input_fn=ScriptedInput([]), scan_fn=counted_scan, scan_seconds=0.01,
            wifi_probe=lambda: wifi_calls.__setitem__("n", wifi_calls["n"] + 1)))
    finally:
        install_kickstart.install = real_install
    check(results, code == 1 and scan_calls["n"] == 1 and wifi_calls["n"] == 0
          and bytes(flash) == before and "Do not erase or rewrite" in out,
          "the one-shot stops after a failure past the header without rescanning or rewriting")

    print("== the private environment bootstrap", flush=True)
    with tempfile.TemporaryDirectory() as temp:
        temp = Path(temp)
        requirements = temp / "requirements.txt"
        requirements.write_text("# no packages needed for this check\n")
        venv_dir = temp / "venv"
        python = install.prepare_venv(venv_dir, requirements, emit=lambda _message: None)
        marker = (venv_dir / install.MARKER_NAME).read_text().strip()
        check(results, python.exists() and marker == install._requirements_digest(requirements)
              and python == install.venv_python(venv_dir),
              "the bootstrap creates a private venv and records the requirements hash")
        original_capture = install._run_capture

        def forbidden(_command):
            raise AssertionError("a ready environment must be reused without running a subprocess")

        install._run_capture = forbidden
        try:
            again = install.prepare_venv(venv_dir, requirements, emit=lambda _message: None)
        finally:
            install._run_capture = original_capture
        check(results, again == python, "a later run reuses the private environment without running pip")

    print("== reboot.py", flush=True)
    device.resets.clear()
    link(device, end_after=1000)
    check(results, await reboot.run("emulated", firmware) == 0 and device.resets == [True],
          "reboot.py sends the reset, the reboot routine is reached and the link drops")

    passed = sum(results)
    print()
    print(f"{passed}/{len(results)} checks passed ({args.profile})")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
