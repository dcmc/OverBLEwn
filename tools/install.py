#!/usr/bin/env python3
"""One-shot interactive installer for OverBLEwn.

Finds nearby Tuya lights, asks which one to use and which firmware it runs,
checks the firmware and flash through the resident program, writes the
ESPHome kickstart image, verifies it and restarts the light. Whenever the
light starts again during the run and the resident program is lost, the
session puts the program back and repeats the step in progress. If the
program cannot be put back before the header sector is written, you are
asked to power-cycle the light and the run starts over in the same process.

The first run creates a private Python environment in `.venv/` at the root
of the repository and installs the packages from `tools/requirements.txt`
into it. Nothing needs to be installed on the host except Python 3.10 or
newer with its standard `venv` support, a working Bluetooth adapter with
BlueZ, and network access on that first run. Later runs reuse the
environment. Every run writes a timestamped log under `access/logs/`.

Examples:

  python3 tools/install.py
  python3 tools/install.py --firmware 1.5.40
  python3 tools/install.py --address AA:BB:CC:DD:EE:FF --firmware 1.5.40 --yes
  python3 tools/install.py --image kickstart-bk7231n-tuya-2026-10-06.ota.ug.bin --dry-run
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"
VENV_DIR = ROOT / ".venv"
REQUIREMENTS = TOOLS / "requirements.txt"
MARKER_NAME = ".overblewn-requirements.sha256"
LOCK_NAME = ".setup.lock"
MIN_PYTHON = (3, 10)
KICKSTART_NAME = "kickstart-bk7231n-tuya-2026-10-06.ota.ug.bin"
KICKSTART_NAMES = (KICKSTART_NAME, "ESPHome-" + KICKSTART_NAME)
WIFI_NAME = "kickstart-bk7231n-tuya"
LOG_DIR = ROOT / "access" / "logs"
ACTIVE_VENV = "OVERBLEWN_ACTIVE_VENV"
RUN_LOG = "OVERBLEWN_RUN_LOG"


class SetupError(RuntimeError):
    """The private Python environment could not be prepared."""


class ImageError(RuntimeError):
    """The kickstart image is missing or not the tested release."""


class Cancelled(Exception):
    """The user stopped at a prompt or the input ended."""


# --------------------------------------------------------------- private environment

def venv_python(venv_dir):
    """Path of the interpreter inside a virtual environment."""
    return Path(venv_dir) / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def _tail(text, lines=8):
    text = (text or "").strip().splitlines()
    return "\n".join(text[-lines:])


def _run_capture(command):
    return subprocess.run(command, capture_output=True, text=True)


def _requirements_digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def prepare_venv(venv_dir=None, requirements=None, emit=None, host_python=None):
    """Create or update the private environment and return its interpreter.

    The environment holds a marker with the hash of requirements.txt. When
    the marker matches and the interpreter exists, no subprocess is run. If
    the packages are already present in an existing environment, they are
    kept without contacting the network. Otherwise pip installs them, and
    the marker is written only after that succeeds.
    """
    venv_dir = Path(venv_dir or VENV_DIR)
    requirements = Path(requirements or REQUIREMENTS)
    emit = emit or (lambda message: print(message, flush=True))
    host_python = host_python or sys.executable
    venv_dir.mkdir(parents=True, exist_ok=True)
    marker = venv_dir / MARKER_NAME
    python = venv_python(venv_dir)
    digest = _requirements_digest(requirements)

    lock = open(venv_dir / LOCK_NAME, "w")
    try:
        try:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        except ImportError:
            pass

        if python.exists() and marker.exists():
            try:
                if marker.read_text().strip() == digest:
                    return python
            except OSError:
                pass

        created = False
        if not python.exists():
            emit(f"Creating a private Python environment in {venv_dir} ...")
            done = _run_capture([host_python, "-m", "venv", str(venv_dir)])
            if done.returncode != 0:
                raise SetupError(
                    "could not create a Python virtual environment. This needs Python "
                    f"{MIN_PYTHON[0]}.{MIN_PYTHON[1]} or newer with the standard venv module.\n"
                    + _tail(done.stderr or done.stdout))
            created = True

        pip = _run_capture([str(python), "-m", "pip", "--version"])
        if pip.returncode != 0:
            emit("Adding pip to the private environment ...")
            bootstrap = _run_capture([str(python), "-m", "ensurepip", "--upgrade"])
            if bootstrap.returncode != 0:
                raise SetupError(
                    "the private environment has no pip and ensurepip failed. Python's venv/ensurepip "
                    "support is missing on this host.\n" + _tail(bootstrap.stderr or bootstrap.stdout))
            pip = _run_capture([str(python), "-m", "pip", "--version"])
            if pip.returncode != 0:
                raise SetupError("pip is still not available in the private environment.\n"
                                 + _tail(pip.stderr or pip.stdout))

        # An environment that already has the packages (for example the
        # development .venv) needs no network access.
        already = None
        if not created:
            already = _run_capture([str(python), "-m", "pip", "install", "--no-index",
                                    "--disable-pip-version-check", "--no-input",
                                    "-r", str(requirements)])
        if already is not None and already.returncode == 0:
            emit(f"The private environment in {venv_dir} already has the required packages.")
        else:
            emit(f"Installing the tools' Python packages into {venv_dir} (first run only) ...")
            done = _run_capture([str(python), "-m", "pip", "install",
                                 "--disable-pip-version-check", "--no-input",
                                 "-r", str(requirements)])
            if done.returncode != 0:
                raise SetupError(
                    "could not install the Python packages. The first run needs network access to "
                    "download them; later runs reuse the private environment.\n"
                    + _tail(done.stderr or done.stdout))

        temporary = marker.with_name(marker.name + ".tmp")
        temporary.write_text(digest + "\n")
        temporary.replace(marker)
        emit(f"The private Python environment is ready: {python}")
        return python
    finally:
        try:
            lock.close()
        except OSError:
            pass


def bootstrap_environment(venv_dir=None, requirements=None, emit=None, host_python=None):
    """Make sure the private environment is ready and run inside it.

    Returns True when the current interpreter is the private one. Otherwise
    it restarts this script with the private interpreter and does not return.
    """
    emit = emit or (lambda message: print(message, flush=True))
    if sys.version_info < MIN_PYTHON:
        raise SetupError(f"Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]} or newer is required "
                         f"(this is Python {sys.version.split()[0]}).")
    venv_dir = (Path(venv_dir or VENV_DIR)).resolve()
    if os.environ.get(ACTIVE_VENV) == str(venv_dir):
        return True
    python = prepare_venv(venv_dir, requirements, emit, host_python)
    if Path(sys.prefix).resolve() == venv_dir:
        return True
    emit(f"Restarting the installer with the private interpreter ({python}) ...")
    env = os.environ.copy()
    env[ACTIVE_VENV] = str(venv_dir)
    try:
        os.execve(str(python), [str(python), str(Path(__file__).resolve()), *sys.argv[1:]], env)
    except OSError as exc:
        raise SetupError(f"could not start the private interpreter: {exc}") from exc


# ------------------------------------------------------------------------ run log

def open_run_log(log_dir=None):
    """Create a new private timestamped log file under access/logs/."""
    folder = Path(log_dir or LOG_DIR)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    base = f"{stamp}-install-one-shot"
    for number in range(1, 1000):
        name = base + ("" if number == 1 else f"-{number}") + ".txt"
        path = folder / name
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_APPEND, 0o600)
        except FileExistsError:
            continue
        os.close(fd)
        return path
    raise OSError(f"could not create a new log file in {folder}")


class RunLog:
    """Write everything printed to the terminal and to the run's log file."""

    def __init__(self, path, stream):
        self.path = Path(path)
        self.stream = stream
        self.file = open(self.path, "a", encoding="utf-8")

    def write(self, text):
        self.stream.write(text)
        self.stream.flush()
        self.file.write(text)
        self.file.flush()
        return len(text)

    def flush(self):
        self.stream.flush()
        self.file.flush()

    def isatty(self):
        try:
            return self.stream.isatty()
        except Exception:
            return False

    def close(self):
        self.file.close()


# --------------------------------------------------------------------- prompts

def ask(prompt, input_fn):
    """Print a prompt and read one line; EOF cancels the run."""
    print(prompt, end="", flush=True)
    try:
        answer = input_fn()
    except EOFError as exc:
        print()
        raise Cancelled() from exc
    return answer


def press_enter(message, input_fn):
    ask(message, input_fn)


def choose_index(prompt, count, input_fn, default=None):
    while True:
        suffix = f" [1-{count}]" + (f", Enter for {default + 1}" if default is not None else "")
        answer = ask(f"{prompt}{suffix}: ", input_fn).strip()
        if answer == "" and default is not None:
            return default
        if answer.isdigit() and 1 <= int(answer) <= count:
            return int(answer) - 1
        print(f"Please enter a number from 1 to {count}.")


# ------------------------------------------------------------------ lights

@dataclass(frozen=True)
class Candidate:
    address: str
    name: str | None
    rssi: int | None
    interface: str          # "A201" (supported) or "FD50" (unsupported)


def candidate_line(number, candidate):
    name = repr(candidate.name) if candidate.name is not None else "no name"
    signal = f"{candidate.rssi} dBm" if candidate.rssi is not None else "unknown"
    if candidate.interface == "A201":
        interface = "A201 (supported)"
    elif candidate.interface == "FD50":
        interface = "FD50 (unsupported interface)"
    else:
        interface = f"{candidate.interface} (unsupported interface)"
    return f"  {number}. {candidate.address}  name {name}  signal {signal}  {interface}"


async def scan_candidates(scan_fn=None, seconds=10.0):
    """Find Tuya devices on the A201 or FD50 interface, strongest signal first."""
    if scan_fn is None:
        from bk_ble import find_tuya_lights
        scan_fn = find_tuya_lights
    from bk_ble import tuya_interface
    devices = await scan_fn(seconds, include_services=True)
    candidates = []
    for address, entry in devices.items():
        if len(entry) >= 3:
            name, rssi, services = entry[0], entry[1], entry[2]
        else:
            name, rssi, services = entry[0], entry[1], ()
        interface = tuya_interface(services)
        if interface is None:
            continue
        candidates.append(Candidate(address, name, rssi, interface))
    candidates.sort(key=lambda c: (-(c.rssi if c.rssi is not None else -999), c.address.upper()))
    return candidates


def choose_device(candidates, input_fn):
    supported = [c for c in candidates if c.interface == "A201"]
    default = candidates.index(supported[0]) if len(supported) == 1 else None
    print("Tuya devices found:")
    for number, candidate in enumerate(candidates, 1):
        print(candidate_line(number, candidate))
    while True:
        index = choose_index("Choose a light by number", len(candidates), input_fn, default)
        chosen = candidates[index]
        if chosen.interface != "A201":
            print(f"{chosen.address} uses the {chosen.interface} interface, which these tools do not support. "
                  "Choose an A201 light.")
            continue
        return chosen


def choose_firmware(firmware_arg, input_fn):
    import firmwares
    versions = firmwares.versions()
    if firmware_arg is not None:
        try:
            return firmwares.load(firmware_arg)
        except ValueError as exc:
            print(f"error: {exc}")
            return None
    print("Which firmware does the light run? The tools cannot read the version before the first write,")
    print("and the firmware tells them which memory addresses to use.")
    for number, version in enumerate(versions, 1):
        status = firmwares.profile(version).get("status", "")
        label = "proven on lights" if status == "device-proven" else "beta, not yet run on a light"
        print(f"  {number}. {version} ({label})")
    while True:
        answer = ask("Firmware version: ", input_fn).strip().lower()
        if answer in versions:
            return firmwares.load(answer)
        if answer.isdigit() and 1 <= int(answer) <= len(versions):
            return firmwares.load(versions[int(answer) - 1])
        print("Enter one of: " + ", ".join(versions))


# ------------------------------------------------------------------------ image

def find_default_image():
    for folder in (ROOT / "access" / "kickstart", TOOLS, ROOT):
        for name in KICKSTART_NAMES:
            path = folder / name
            if path.is_file():
                return path
    return None


def resolve_image(image_arg, input_fn):
    """Return (path, RBL bytes); ask for a path if none was found."""
    import install_kickstart
    if image_arg is not None:
        path = Path(image_arg).expanduser()
        try:
            return path, install_kickstart.extract_rbl(path)
        except (OSError, ValueError) as exc:
            raise ImageError(f"{path}: {exc}") from exc
    default = find_default_image()
    if default is not None:
        try:
            image = install_kickstart.extract_rbl(default)
            print(f"Using the tested kickstart image found at {default}")
            return default, image
        except (OSError, ValueError) as exc:
            print(f"The kickstart file at {default} is not usable: {exc}")
    print(f"No kickstart image was found at the usual places; the tested release is {KICKSTART_NAME}.")
    print("It can be downloaded from https://github.com/libretiny-eu/esphome-kickstart/releases")
    while True:
        raw = ask("Path to the kickstart .ota.ug.bin file (blank to stop): ", input_fn).strip()
        if not raw:
            raise Cancelled()
        path = Path(raw).expanduser()
        try:
            return path, install_kickstart.extract_rbl(path)
        except (OSError, ValueError) as exc:
            print(f"That file is not usable: {exc}")


def print_image_plan(image):
    import install_kickstart
    data, sectors = install_kickstart.plan(image)
    print(f"image {len(image)} bytes (padded {len(data)}); {len(sectors)} sectors; "
          f"{sum(len(s) for s in sectors)} write commands; {(len(data) + install_kickstart.BLOCK - 1) // install_kickstart.BLOCK} checksum blocks")


# ------------------------------------------------------------------ Wi-Fi check

def probe_wifi_network(network=WIFI_NAME, seconds=30.0, interval=3.0):
    """Return True if nmcli sees the network, False if not seen in time, or
    None if nmcli is not available on this machine."""
    nmcli = shutil.which("nmcli")
    if not nmcli:
        return None
    deadline = time.monotonic() + seconds
    while True:
        try:
            done = subprocess.run([nmcli, "-t", "-f", "SSID,SIGNAL", "dev", "wifi", "list"],
                                  capture_output=True, text=True, timeout=25)
        except (OSError, subprocess.TimeoutExpired):
            return False
        if done.returncode == 0 and any(network.lower() in line.lower() for line in done.stdout.splitlines()):
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(interval, remaining))


def print_next_steps():
    print()
    print("Finished. On a phone or computer:")
    print(f"  1. Join the Wi-Fi network named {WIFI_NAME}")
    print("  2. Open http://192.168.4.1")
    print("  3. Give the light your Wi-Fi settings and upload an ESPHome build:")
    print("     https://docs.libretiny.eu/docs/flashing/esphome")
    print("Keep the light powered on while the boot loader installs the image.")


# ------------------------------------------------------------------ one-shot flow

async def orchestrate(image, image_label="", *, firmware_arg=None, address=None, yes=False,
                      input_fn=input, scan_fn=None, scan_seconds=10.0, wifi_probe=None):
    """Run the interactive one-shot install. `image` is the RBL bytes.

    Returns 0 on success, 1 on a flash/kickstart failure, 2 on setup or
    option error, 3 when the light does not run the named firmware, and
    130 when cancelled at a prompt.
    """
    import bk_ble
    import flash_test
    import install_kickstart
    import install_stub

    wanted = address.strip().upper() if address else None
    firmware = None
    confirmed = False
    header_started = False
    reset_dropped = False

    async def prompt_restart(reason):
        print(reason)
        press_enter("Power-cycle the light, wait for the slow blink, then press Enter to start again: ", input_fn)

    try:
        while True:
            while True:
                print(f"\nScanning for Tuya lights ({scan_seconds:g} seconds) ...")
                candidates = await scan_candidates(scan_fn, scan_seconds)
                if wanted:
                    match = next((c for c in candidates if c.address.upper() == wanted), None)
                    if match is None:
                        print(f"The light at {wanted} was not found.")
                    elif match.interface != "A201":
                        print(f"The device at {match.address} uses the {match.interface} interface, "
                              "which these tools do not support.")
                        return 2
                    else:
                        chosen = match
                        print(candidate_line(1, chosen))
                        break
                else:
                    if any(c.interface == "A201" for c in candidates):
                        chosen = choose_device(candidates, input_fn)
                        break
                    if candidates:
                        print("Devices found:")
                        for number, candidate in enumerate(candidates, 1):
                            print(candidate_line(number, candidate))
                    print("No supported Tuya light (A201 interface) was found.")
                press_enter("Put the light in pairing mode (slow blink); power-cycle it if it does not appear. "
                            "Press Enter to scan again: ", input_fn)

            description = chosen.address
            if chosen.name is not None or chosen.rssi is not None:
                description += f" ({chosen.name!r}" if chosen.name is not None else " ("
                if chosen.rssi is not None:
                    description += f", {chosen.rssi} dBm"
                description += ")"
            print(f"Chosen light: {description}, interface {chosen.interface}")
            if firmware is None:
                firmware = choose_firmware(firmware_arg, input_fn)
                if firmware is None:
                    return 2
                print(f"Firmware: {firmware.version}")
                if firmware.notice:
                    print(firmware.notice)
            wanted = chosen.address.upper()

            print(f"\nInstalling the resident program on {chosen.address} ...")
            status, detail = await install_stub.install_once(chosen.address, firmware)
            if status == install_stub.INACTIVE:
                await prompt_restart(
                    "The three install writes were acknowledged, but the resident program did not answer. "
                    "The overflow did not take on this start-up; nothing on the flash was changed.")
                continue
            if status == install_stub.UNAVAILABLE:
                await prompt_restart(f"The light could not be reached ({detail}). Nothing was changed.")
                continue
            print("The resident program is installed and answers.")

            session = bk_ble.Session(chosen.address, firmware)
            installed = False
            try:
                print(f"\nChecking firmware {firmware.version} and testing flash access ...")
                try:
                    code = await flash_test.test(session, firmware)
                except bk_ble.InstallFailed as exc:
                    await prompt_restart(f"The connection or resident program was lost: {exc}\n"
                                         "Nothing permanent has been changed.")
                    continue
                if code == 3:
                    print(f"The light does not run firmware {firmware.version}. Nothing was erased. "
                          "Check the firmware version and run again with the right --firmware.")
                    return 3
                if code != 0:
                    print("The flash test failed. Nothing permanent has been changed.")
                    return 1
                print("Flash test passed.")

                if not confirmed:
                    if yes:
                        print("Proceeding with the kickstart write (confirmation given with --yes).")
                    else:
                        print()
                        print("WARNING: Writing the kickstart replaces the light's firmware for good.")
                        print("Restoring the original firmware needs a serial connection to the chip.")
                        print("Keep the light powered on while the image is written and installed.")
                        answer = ask(f"Type 'yes' to write the kickstart to {chosen.address}: ", input_fn)
                        if answer.strip().lower() != "yes":
                            print("Nothing was changed.")
                            return 1
                        print("Confirmed by typing yes.")
                    confirmed = True
                print("\nWriting and verifying the kickstart ...")

                def mark_header():
                    nonlocal header_started
                    header_started = True
                    print("\nThe body is verified; writing the header sector (point of no return) ...")

                def note_reset(dropped):
                    nonlocal reset_dropped
                    reset_dropped = dropped

                try:
                    await install_kickstart.install(session, image, do_reset=True, on_header=mark_header,
                                                    on_reset=note_reset)
                except install_kickstart.FirmwareMismatch as exc:
                    print(f"\n{exc}")
                    return 3
                except bk_ble.InstallFailed as exc:
                    print(f"\nThe kickstart write did not finish: {exc}")
                    if header_started:
                        print("The header sector write had already begun, so the image may be in place.")
                        print("Do not erase or rewrite it. Leave the light powered on; if it does not restart, "
                              "power-cycle it once so the boot loader can install any complete image.")
                        return 1
                    await prompt_restart("Nothing installable is in the staging area: the header sector was "
                                         "not written.")
                    continue
                installed = True
                print("\nThe kickstart was written and verified.")
            finally:
                await session.close()
            if installed:
                break

        if reset_dropped:
            print("The light has been restarted. Its boot loader installs the kickstart image on this start.")
            if wifi_probe is None:
                wifi_probe = lambda: probe_wifi_network(WIFI_NAME)
            print(f"\nChecking whether the Wi-Fi network {WIFI_NAME} is visible ...")
            seen = wifi_probe()
            if seen is True:
                print(f"The network {WIFI_NAME} is visible.")
            elif seen is False:
                print(f"The network {WIFI_NAME} is not visible yet; it can take a minute after the restart.")
            else:
                print("Could not check for the network from this machine (nmcli is not available).")
        else:
            print("The image is in place and verified, but the restart could not be confirmed.")
            print("Power-cycle the light once (keep it powered on) so the boot loader installs the image.")
        print_next_steps()
        return 0
    except Cancelled:
        print("Cancelled; the run did not finish.")
        if header_started:
            print("The header sector write had begun; leave the light powered on and do not erase or rewrite it.")
        return 130
    except KeyboardInterrupt:
        print("\nCancelled; the run did not finish.")
        if header_started:
            print("The header sector write had begun; leave the light powered on and do not erase or rewrite it.")
        return 130


# --------------------------------------------------------------------------- CLI

def build_parser():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--address", help="Bluetooth address of the light; skips the light menu when it is advertising")
    parser.add_argument("--firmware", metavar="VERSION",
                        help="firmware the light runs (for example 1.5.40); asked for if omitted")
    parser.add_argument("--image", type=Path,
                        help="the kickstart .ota.ug.bin file; the tested release is used if found")
    parser.add_argument("--yes", action="store_true", help="do not ask for typed confirmation before writing")
    parser.add_argument("--dry-run", action="store_true",
                        help="check the image and print the plan only; do not scan or contact a light")
    return parser


def _main_logged(args):
    try:
        bootstrap_environment()
    except SetupError as exc:
        print(f"\nCould not prepare the Python environment:\n{exc}")
        return 2

    import firmwares
    import install_kickstart

    if args.firmware is not None:
        try:
            firmwares.load(args.firmware)
        except ValueError as exc:
            print(f"error: {exc}")
            return 2

    try:
        image_path, image = resolve_image(args.image, lambda: input())
    except ImageError as exc:
        print(f"error: {exc}")
        return 2
    except Cancelled:
        print("No image chosen; nothing was changed.")
        return 130
    except KeyboardInterrupt:
        print("\nCancelled; the run did not finish.")
        return 130

    print(f"Image: {image_path}")
    print_image_plan(image)

    if args.dry_run:
        print("Dry run only: nothing was sent to a light.")
        return 0

    try:
        return asyncio.run(orchestrate(image, str(image_path), firmware_arg=args.firmware,
                                       address=args.address, yes=args.yes, input_fn=input))
    except KeyboardInterrupt:
        print("\nCancelled; the run did not finish.")
        return 130


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)

    continuing = RUN_LOG in os.environ and Path(os.environ[RUN_LOG]).exists()
    if continuing:
        log_path = Path(os.environ[RUN_LOG])
    else:
        try:
            log_path = open_run_log()
        except OSError as exc:
            print(f"error: could not create a log file: {exc}", file=sys.stderr)
            return 2
        os.environ[RUN_LOG] = str(log_path)

    stream = sys.stdout
    log = RunLog(log_path, stream)
    try:
        with contextlib.redirect_stdout(log):
            if not continuing:
                print("OverBLEwn one-shot installer")
                print(f"Log: {log_path}")
                print(f"Started: {datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}")
                print(f"Command: {' '.join(sys.argv)}")
            else:
                print(f"Continuing in the private environment: {sys.executable}")
            code = _main_logged(args)
            print(f"Finished: {datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')} (exit {code})")
            print(f"Log saved to {log_path}")
        return code
    finally:
        log.close()


if __name__ == "__main__":
    raise SystemExit(main())
