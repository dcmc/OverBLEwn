"""Shared code for the OverBLEwn tools.

This module holds everything the individual scripts have in common:

  - the identifiers of the light's Bluetooth service,
  - the command set of the resident stub (see stub.S),
  - the packet that arms the overflow,
  - Light: commands and requests over one connection, and the three
    writes that put the program in place,
  - Session: connections that are re-made when the light ends them, and
    the program put back when a new connection finds it gone.

The stub lives in the light's RAM only. A power cycle removes it and
returns the light to its stock software.
"""

import asyncio
import struct
import time
from pathlib import Path

from bleak import BleakClient
from bleak.exc import BleakError, BleakGATTProtocolError

# Tuya's Bluetooth Low Energy service on the light
WRITE_UUID = "00002b11-0000-1000-8000-00805f9b34fb"      # commands and requests go here
NOTIFY_UUID = "00002b10-0000-1000-8000-00805f9b34fb"     # replies arrive here

# The addresses of firmware 1.5.21. A device on another firmware is handled
# through its Firmware object, which holds that firmware's addresses.
TARGET = 0x3F9284                 # the GATT callback slot in static RAM
TOTAL = 0x300                     # a declared packet length that never completes

OTA_START = 0x12A000              # download partition of the BK7231N Tuya layout
OTA_SIZE = 0xA6000
TEST_SECTOR = OTA_START + OTA_SIZE - 0x1000                # 0x1CF000, used by the flash test

FINGERPRINT_STEP = 26             # the firmware check reads every 26th block of the program area

# Command words of the resident stub
CMD_READ, CMD_RESET, CMD_ERASE, CMD_WRITE, CMD_CHECKSUM, CMD_LOAD = range(1, 7)

BLOCK = 0x600                     # bytes per checksum command (the stub always sums 1536)
MAX_DATA = 224                    # bytes of data per write command

HERE = Path(__file__).resolve().parent
STAGE1 = HERE / "stub-stage1.bin"            # the three images of firmware 1.5.21
STAGE2 = HERE / "stub-stage2.bin"            # standard stage 2: command 5 sums flash
STAGE2_MEMREAD = HERE / "stub-stage2-mem.bin"  # variant: command 5 copies memory


class InstallFailed(RuntimeError):
    pass


def crc16(data):
    """CRC-16 as Tuya's Bluetooth protocol uses it (reflected, poly 0xA001)."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ (0xA001 if crc & 1 else 0)
    return crc


def read_varint(data, pos):
    value = 0
    shift = 0
    while pos < len(data) and shift <= 28:
        byte = data[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        if byte & 0x80 == 0:
            return value, pos
        shift += 7
    raise ValueError("incomplete varint")


def info_packet(seq):
    """A well-formed device-info request with the given sequence number."""
    raw = struct.pack(">IIHH", seq, 0, 0, 2) + b"ab"
    frame = b"\x00" + raw + struct.pack(">H", crc16(raw))
    return b"\x00" + bytes((len(frame), 0x30)) + frame


def overflow_packet(target=TARGET):
    """The 55-byte write that overflows the fragment buffer.

    The 52 bytes after the three-byte header land from the start of the
    20-byte fragment buffer up to the state object's copy address.  They
    restore the buffer's guard byte (offset 23) and the state object's
    size field (24), set a large packet length (28) and a zero byte
    count (36), and point the copy address (48) at the callback slot,
    which sits at a different address in each firmware.
    """
    payload = bytearray(range(52))
    payload[23] = 0x55
    payload[24:28] = struct.pack("<I", 32)
    payload[28:32] = struct.pack("<I", TOTAL)
    payload[36:44] = b"\x00" * 8
    payload[48:52] = struct.pack("<I", target)
    return b"\x00\x38\x30" + bytes(payload)


def command(cmd, address=0, count=0, data=b""):
    """A command frame for the stub.  The stub reads the command word,
    address and count at fixed offsets of the write's value, so the frame
    starts with five zero bytes to place them correctly."""
    return b"\x00" * 5 + struct.pack("<III", cmd, address, count) + data


def marker_bytes(parts, expected_ack):
    """The 20 bytes that the light copies from RAM into each device-info
    reply.  The stub stores command results in them."""
    assert len(parts) == 6, "expected six notification fragments"
    assembled = bytearray()
    total = None
    for index, part in enumerate(parts):
        seq, pos = read_varint(part, 0)
        assert seq == index, "bad fragment order"
        if index == 0:
            total, pos = read_varint(part, pos)
            assert part[pos] >> 4 == 3, "bad frame type"
            pos += 1
        assembled += part[pos:]
    assert total == len(assembled) and assembled[0] == 0, "bad assembled frame"
    raw = bytes(assembled[1:])
    _, ack, command_id, body_len = struct.unpack_from(">IIHH", raw)
    assert len(raw) == body_len + 14 and command_id == 0 and ack == expected_ack, "unexpected reply"
    assert struct.unpack_from(">H", raw, body_len + 12)[0] == crc16(raw[:body_len + 12]), "bad CRC"
    body = raw[12:12 + body_len]
    assert len(body) >= 75, "reply too short for 20 marker bytes"
    return body[55:75]


async def check_firmware(session, step=FINGERPRINT_STEP):
    """Compare sums of blocks of the program area with the reference sums of
    the session's firmware, which were taken from public flash dumps of it.
    Returns the offsets of the blocks that differ.

    The sums come back through the resident program, so this also shows that
    the program works on the light. Each block is one step for the session,
    so a link that ends repeats one block, not the whole check. With `step`
    1 every block is compared.
    """
    reference = session.firmware.reference
    bad = []
    for index in range(0, len(reference["sums"]), step):
        address = reference["base"] + index * reference["block"]
        got = await session.run(lambda l, a=address: l.result(CMD_CHECKSUM, a))
        if got != reference["sums"][index]:
            bad.append(address)
    return bad


class Light:
    """Commands and requests over one connection to a light that runs the
    resident stub."""

    pause = 0.04                   # seconds between a command and the next write

    def __init__(self, client, firmware):
        self.client = client
        self.firmware = firmware
        self.notifications = []
        self.seq = 3000
        self.writes = 0
        self.retries = 0
        self.retry_log = []           # "command" or "request" per repeated write

    async def write(self, value):
        self.writes += 1
        await self.client.write_gatt_char(WRITE_UUID, value, response=True)

    async def install(self):
        """The three writes that put the program in place, a quarter of a
        second apart (the fragment numbers must increase): the overflow, which
        points the decoder's copy address at the callback slot; stage 1,
        which lands in the slot; and stage 2, with command 6."""
        await self.write(overflow_packet(self.firmware.target))
        await asyncio.sleep(0.25)
        await self.write(b"\x01" + self.firmware.stage("stage1"))
        await asyncio.sleep(0.25)
        await self.write(b"\x02" + b"\x00" * 4 + struct.pack("<I", CMD_LOAD) + self.firmware.stage("stage2"))
        await asyncio.sleep(0.25)

    async def command(self, cmd, address=0, count=0, data=b""):
        """Send a command frame.  Every command is safe to repeat (an erase,
        the same bytes written again, a read), so a write the light answers
        with an ATT error is sent again."""
        for attempt in range(4):
            try:
                await self.write(command(cmd, address, count, data))
                break
            except BleakGATTProtocolError:
                if attempt == 3:
                    raise
                self.retries += 1
                self.retry_log.append("command")
                await asyncio.sleep(1.0)
        await asyncio.sleep(self.pause)

    async def fragments(self, before, wait):
        """Wait up to `wait` seconds for the six notifications of a reply."""
        loop = asyncio.get_event_loop()
        deadline = loop.time() + wait
        while loop.time() < deadline and len(self.notifications) < before + 6:
            await asyncio.sleep(0.03)
        return self.notifications[before:before + 6]

    async def reply(self):
        """Send a device-info request and return its 20 marker bytes.  If the
        light answers the write with an ATT error it may still have run the
        request: a reply that arrives anyway is used, otherwise the same
        request is sent again (its number is checked in the reply)."""
        self.seq += 1
        for attempt in range(4):
            before = len(self.notifications)
            try:
                await self.write(info_packet(self.seq))
            except BleakGATTProtocolError:
                if attempt == 3:
                    raise
                self.retries += 1
                self.retry_log.append("request")
                parts = await self.fragments(before, 1.0)
                if len(parts) == 6:
                    return marker_bytes(parts, self.seq)
                del self.notifications[before:]
                continue
            return marker_bytes(await self.fragments(before, 4.0), self.seq)

    async def reload(self, stage2=None):
        """Load stage 2 (the firmware's standard image unless one is given)
        again: a fragment-0 restart, then stage 2 as fragment 1 with
        command 6."""
        if stage2 is None:
            stage2 = self.firmware.stage("stage2")
        await self.write(b"\x00\x80\x06\x30" + b"\x00" * 8)           # restart (fragment 0)
        await self.write(b"\x01" + b"\x00" * 4 + struct.pack("<I", CMD_LOAD) + stage2)
        await asyncio.sleep(0.2)

    async def readmem(self, address, words=5):
        """Up to five words read from `address` in flash through the raw
        flash reader.  Reading the same addresses through their ordinary
        memory map returned stale bytes on the download partition, so
        every flash read goes through the reader."""
        await self.command(CMD_READ, address, words * 4)
        return (await self.reply())[:words * 4]

    async def result(self, cmd, address=0, count=0, data=b""):
        """Run a command; return its raw result from the reply's marker bytes 4..7."""
        await self.command(cmd, address, count, data)
        return struct.unpack_from("<I", await self.reply(), 4)[0]


class Session:
    """Connections to the light, made again whenever the light ends one.

    The light ends every Bluetooth connection about 30 seconds after making
    it, idle or busy.  The session opens a new one when that happens or
    when `limit` seconds have passed, confirms that the stub still answers,
    and repeats the step in progress (every step is safe to repeat).

    The stub lives in the light's memory, so it is gone after a power cycle
    or a restart of the light. When a new connection finds that it does not
    answer, the session sends the three writes of install_stub.py again and
    repeats the step. That works only if the overflow takes on the new start
    of the light (see install_stub.py); otherwise the session stops.
    """

    def __init__(self, address, firmware, limit=20.0):
        self.address = address
        self.firmware = firmware
        self.limit = limit               # seconds of work per connection
        self.client = None
        self.light = None
        self.opened = 0.0
        self.connections = 0
        self.writes = 0                 # over all connections

        self.reinstalls = 0             # times the program was put back

    async def close(self):
        if self.client is not None:
            self.writes += self.light.writes
            try:
                await self.client.disconnect()
            except Exception:
                pass
            self.client = self.light = None

    async def connect(self):
        await self.close()
        for attempt in range(8):
            client = BleakClient(self.address, timeout=15)
            try:
                await client.connect()
                break
            except Exception:
                try:
                    await client.disconnect()      # release the half-made link
                except Exception:
                    pass
                if attempt == 7:
                    raise
                await asyncio.sleep(1.0)
        self.client = client
        self.light = Light(client, self.firmware)
        await client.start_notify(NOTIFY_UUID, lambda _s, d: self.light.notifications.append(bytes(d)))
        self.opened = time.monotonic()
        self.connections += 1

    async def confirm(self):
        """True if the stub answers: a flash read of the erased test sector
        returns twenty 0xFF bytes.  This works with both stage 2 variants."""
        got = await self.light.readmem(self.firmware.test_sector, 5)
        return got == b"\xff" * 20

    async def reinstall(self):
        """The stub is gone, as after a power cycle or a restart of the
        light. Put it back on the open connection and confirm it; stop if
        the overflow did not take on this start of the light."""
        self.reinstalls += 1
        print("  the stub is gone; putting it back", flush=True)
        await self.light.install()
        if not await self.confirm():
            raise InstallFailed("the stub does not answer after being put back; power-cycle the "
                                "light and run install_stub.py first")

    async def ensure(self):
        """Make sure there is an open connection whose stub answers, putting
        the program back if a new connection finds it gone."""
        if self.light is None or not self.client.is_connected \
                or time.monotonic() - self.opened > self.limit:
            await self.connect()
            if not await self.confirm():
                await self.reinstall()

    async def run(self, operation):
        """await operation(light); repeated when the light has ended the link"""
        for attempt in range(12):
            try:
                await self.ensure()
                return await operation(self.light)
            except (BleakError, AssertionError, OSError) as exc:
                if self.client is not None and self.client.is_connected:
                    raise InstallFailed(f"no answer on a live link ({type(exc).__name__}: {exc})") from exc
                print("  the light ended the link; reconnecting", flush=True)
                await asyncio.sleep(0.5)
        raise InstallFailed("the link could not be kept")

    async def reset(self, timeout=10.0):
        """Send the stock reset through the stub and wait for the link to
        drop. Returns True when the link dropped, False when it was still up
        after `timeout` seconds. Raises InstallFailed when the stub could not
        be reached or put back, or when the reset write failed on a link that
        stayed up."""
        try:
            await self.ensure()
        except (BleakError, OSError) as exc:
            raise InstallFailed(f"could not reach the light to send the reset ({type(exc).__name__}: {exc})") from exc
        try:
            await self.light.command(CMD_RESET)
        except BleakError as exc:
            if self.client is None or not self.client.is_connected:
                return True                            # the light restarted before it could answer
            raise InstallFailed(f"the reset write failed on a live link ({type(exc).__name__}: {exc})") from exc
        for _ in range(int(timeout / 0.25)):
            if self.client is None or not self.client.is_connected:
                return True
            await asyncio.sleep(0.25)
        return self.client is None or not self.client.is_connected


def tuya_interface(services):
    """The Tuya Bluetooth interface a device advertises: 'A201' (the older
    interface these tools drive), 'FD50' (a different interface the tools do
    not support), or None if no Tuya service is advertised."""
    services = [str(uuid).lower() for uuid in services]
    if any(uuid.startswith("0000fd50-") for uuid in services):
        return "FD50"
    if any(uuid.startswith("0000a201-") for uuid in services):
        return "A201"
    return None


async def find_tuya_lights(seconds=10.0, include_services=False):
    """Bluetooth addresses of nearby devices that advertise Tuya's service
    data (the original light advertises as 'TY')."""
    from bleak import BleakScanner

    seen = {}

    def found(device, advertisement):
        if advertisement.service_data or device.name == "TY":
            result = (device.name, advertisement.rssi)
            if include_services:
                result += (tuple(advertisement.service_data),)
            seen[device.address] = result

    async with BleakScanner(found):
        await asyncio.sleep(seconds)
    return seen
