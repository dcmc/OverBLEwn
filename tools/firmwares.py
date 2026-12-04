"""The firmware versions the tools can work on.

Every firmware version has a profile, `dev/profiles/<version>.json`. It is
written by `dev/emulator/test_resident_stub.py` and holds what the tools need
to work on a device that runs that firmware:

  - the addresses in the device's memory that the exploit and the resident
    program use, which differ from one firmware to the next;
  - the checksums of the program images, with which the tools check the
    images they load;
  - the place and size of the staging area;
  - the sums of the blocks of the program area of public flash dumps of
    that firmware, by which a device is recognised;
  - what has been shown for the firmware. `device-proven` means the whole
    chain was run on a device. `beta` means it passed in the emulator and
    has not been run on a device.

The program images for 1.5.21 are in this folder. Those for any other
version are in `stubs/<version>/`, built by `build_stub.py --firmware`.

This module needs nothing but the standard library, so that `build_stub.py`
can use it without the Bluetooth packages.
"""

import hashlib
import json
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
PROFILES = TOOLS.parent / "dev" / "profiles"
DEFAULT = "1.5.21"
FILES = {"stage1": "stub-stage1.bin", "stage2": "stub-stage2.bin", "stage2_memread": "stub-stage2-mem.bin"}


class Firmware:
    """One firmware version: its addresses, its program images and what is known about it."""

    def __init__(self, version):
        if version not in versions():
            raise ValueError(f"{version} is not a firmware the tools support; choose from {', '.join(versions())}")
        self.version = version
        self.profile = profile(version)
        self.status = self.profile["status"]
        self.target = int(self.profile["addresses"]["callback_slot"], 16)       # the callback slot
        self.staging_start = int(self.profile["flash"]["staging_start"], 16)
        self.staging_size = int(self.profile["flash"]["staging_size"], 16)
        self.test_sector = self.staging_start + self.staging_size - 0x1000
        folder = TOOLS if version == DEFAULT else TOOLS / "stubs" / version
        self.images = {name: (folder / file).read_bytes() for name, file in FILES.items()}
        for name, expected in self.profile["stub_sha256"].items():
            if hashlib.sha256(self.images[name]).hexdigest() != expected:
                raise ValueError(f"{FILES[name]} in {folder} does not match the image recorded for {version}")
        self.reference = self.profile["program"]

    @property
    def beta(self):
        """True for a firmware that has not been run on a device."""
        return self.status != "device-proven"

    @property
    def notice(self):
        """A warning for a firmware that has not been run on a device."""
        if not self.beta:
            return ""
        return (f"Firmware {self.version} is a beta. The chain passes in the emulator against this "
                "firmware and has not been run on a device. Run flash_test.py before anything else is "
                "written, and expect that the device may need a power cycle to recover from a failed attempt.")

    def stage(self, name):
        """The bytes of one program image: 'stage1', 'stage2' or 'stage2_memread'."""
        return self.images[name]

    def blocks_checked(self, step):
        """How many blocks of the program area the firmware check reads, when
        it reads every `step`-th block."""
        return len(range(0, len(self.reference["sums"]), step))


def versions():
    """The firmware versions the tools support, the proven one first.

    This list is a decision, not a test result. A firmware is added here only
    after the emulator checks pass for it and the owner agrees to offer it.
    """
    return ("1.5.21", "1.5.40")


def profile(version):
    """The profile of a firmware as the test wrote it, whether the tools
    offer that firmware or not."""
    path = PROFILES / f"{version}.json"
    if not path.exists():
        raise ValueError(f"there is no profile for firmware {version}")
    return json.loads(path.read_text())


def defines(version):
    """The names at the top of stub.S with the addresses they have in a firmware."""
    addresses = profile(version)["addresses"]
    return {
        "SLOT": int(addresses["callback_slot"], 16),
        "STATEPTR": int(addresses["state_variable"], 16),
        "PPTR": int(addresses["packet_variable"], 16),
        "STOCK": int(addresses["stock_callback"], 16) | 1,
        "RESET": int(addresses["reboot"], 16) | 1,
        "MARK": int(addresses["marker"], 16),
        "READ": int(addresses["flash_read"], 16) | 1,
    }


def load(version):
    """The Firmware object of a version the tools support."""
    return Firmware(version)


def add_argument(parser):
    """Add `--firmware` to a tool's argument parser."""
    parser.add_argument("--firmware", default=DEFAULT, choices=versions(), metavar="VERSION",
                        help=f"firmware the device runs (default {DEFAULT}; choices: {', '.join(versions())})")
