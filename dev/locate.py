"""Find, in a BK7231N firmware image, the addresses the OverBLEwn chain uses.

The tools carry fixed addresses that belong to firmware 1.5.21. This module
finds the same things in other images by the shape of the code around
them, so that a stub can be built for that image.

Every locator is written to be checked against 1.5.21, where the
addresses are known from the lights:

    python dev/locate.py <image.bin> [...]

Nothing here runs or contacts anything. An address found here is still
only a candidate until the emulator check for the chain passes with it.
"""

import sys

import fwtool

ROM = fwtool.ROM
RAM_VARIABLES = range(0x400000, 0x430000)      # where the application keeps its pointer variables
STATIC_RAM = range(0x3F0000, 0x400000)         # where the firmware keeps its callback slots

DECODER_ENTRY = bytes.fromhex("f7b50192002900d1")   # push {r0-r2,r4-r7,lr}; str r2,[sp,4]; cmp r1,#0
INCOMPLETE = 0xFFFFE100                             # the decoder's "packet not complete" result


def one(items, what):
    """The only distinct item, or an error naming what was looked for."""
    items = sorted(set(items))
    if len(items) != 1:
        raise LookupError(f"{what}: expected one, found {len(items)}")
    return items[0]


def literal_of(instruction):
    """The constant address a `ldr rX, [pc, #imm]` instruction refers to."""
    return ((instruction.address + 4) & ~3) + int(instruction.op_str.split("#")[1].rstrip("]"), 0)


def literal_loads(image, literal):
    """Addresses of the `ldr rX, [pc, #imm8]` instructions whose constant sits at `literal`."""
    code, found = image.code, []
    for offset in range(0, len(code) - 4, 2):
        half = code[offset] | code[offset + 1] << 8
        if half & 0xF800 == 0x4800 and ((ROM + offset + 4) & ~3) + (half & 0xFF) * 4 == literal:
            found.append(ROM + offset)
    return found


def instructions_before(image, address, count):
    """Up to `count` instructions that end at `address`.

    The code is read forward from the start of the function, which is an
    instruction boundary; reading backward from an arbitrary address
    could start in the middle of a four-byte instruction.
    """
    start = image.entry(address)
    ins = [x for x in image.disasm(start, (address - start) // 2) if x.address < address]
    if not ins or ins[-1].address + ins[-1].size != address:
        return []
    return ins[-count:]


def is_code_address(image, value):
    return value & 1 and ROM < value < image.end


# ---------------------------------------------------------------- decoder

def decoder(image):
    """The packet reassembly routine.

    It is found by its first eight bytes or, where those differ, by its
    three return codes, which sit together in its constant pool, and by
    the push that opens it.
    """
    code = image.code
    sites, pos = [], code.find(DECODER_ENTRY)
    while pos >= 0:
        sites.append(pos)
        pos = code.find(DECODER_ENTRY, pos + 1)
    if len(sites) == 1:
        return ROM + sites[0]
    starts = []
    for pool in image.constants(INCOMPLETE):
        if image.u32(pool - 4) != 0x0FFFFFFF or image.u32(pool + 4) != 0xFFFFE0FF:
            continue
        push = code.rfind(DECODER_ENTRY[:2], max(0, pool - ROM - 0x400), pool - ROM)
        if push >= 0:
            starts.append(ROM + push)
    return one(starts, "decoder")


def handler(image, decoder_address):
    """The function that calls the decoder, and the address of that call."""
    site = one(image.callers(decoder_address), "decoder call site")
    return image.function(site), site


# ------------------------------------------------------- receive variables

def receive_variables(image, decoder_address):
    """The variables holding the receive-state object and the packet buffer.

    Just before the decoder is called, the code loads the receive-state
    pointer from a variable and passes the object to the decoder. In the
    constant pool, the packet-buffer pointer variable follows it.
    """
    start, site = handler(image, decoder_address)
    loads = [ins for ins in image.disasm(start, (site - start) // 2) if ins.address < site
             and ins.mnemonic == "ldr" and "[pc" in ins.op_str and image.u32(literal_of(ins)) in RAM_VARIABLES]
    state_variable = image.u32(literal_of(loads[-1]))
    pool = one([p for p in image.constants(state_variable) if site < p < site + 0x400], "state variable in the pool")
    packet_variable = image.u32(pool + 4)
    if packet_variable not in RAM_VARIABLES:
        raise LookupError(f"packet-buffer variable {packet_variable:#x} is not a RAM address")
    return state_variable, packet_variable


# ------------------------------------------------------------- reply marker

def reply_marker(image):
    """Where the device-info reply gets its marker bytes, its offset in the
    reply, and its length.

    The reply builder loads a RAM address into r1, adds to r2 the copy
    length beyond 12, adds the body offset to r0, and calls memcpy.
    """
    code, found = image.code, []
    for offset in range(0, len(code) - 16, 2):
        half = code[offset] | code[offset + 1] << 8
        if half & 0xF800 != 0x4800:                           # ldr rX, [pc, #imm8]
            continue
        address = ROM + offset
        literal = ((address + 4) & ~3) + (half & 0xFF) * 4
        if not ROM <= literal < image.end - 4 or image.u32(literal) not in RAM_VARIABLES:
            continue
        ins = image.disasm(address, 4)
        if [x.mnemonic for x in ins[1:]] != ["adds", "adds", "bl"] \
                or not ins[1].op_str.startswith("r2, #") or not ins[2].op_str.startswith("r0, #"):
            continue
        before = [x for x in image.disasm(address - 0x30, 24) if x.address < address]        # a rough look back
        base = next((int(x.op_str.split("#")[1], 0) for x in reversed(before)
                     if x.mnemonic == "movs" and x.op_str.startswith("r2, #")), 0)
        found.append((image.u32(literal), int(ins[2].op_str.split("#")[1], 0),
                      base + int(ins[1].op_str.split("#")[1], 0)))
    marker, offset, length = one(found, "marker copy into the reply")
    return marker, offset, length


# -------------------------------------------------------- Bluetooth callback

def slot_call_sites(image):
    """Sites of `ldr rX,[pc]; ldr rX,[rX]; cmp rX,#0; beq; blx rX`."""
    code, sites = image.code, []
    for offset in range(0, len(code) - 12, 2):
        h = [code[offset + 2 * i] | code[offset + 2 * i + 1] << 8 for i in range(5)]
        r = (h[0] >> 8) & 7
        if h[0] & 0xF800 == 0x4800 and h[1] == 0x6800 | r << 3 | r and h[2] == 0x2800 | r << 8 \
                and h[3] & 0xFF00 == 0xD000 and h[4] == 0x4780 | r << 3:
            sites.append(ROM + offset)
    return sites


def access_callback(image):
    """The Bluetooth access callback, and the RAM word it calls through.

    The callback builds an event of type 7 on its stack, loads a static
    RAM word, and calls the pointer it holds when it is not zero.
    """
    sites = []
    for site in slot_call_sites(image):
        before = [x for x in image.disasm(site - 0x30, 24) if x.address < site]     # a rough look back
        if any(x.mnemonic == "movs" and x.op_str.endswith(", #7") for x in before) \
                and any(x.mnemonic == "strb" for x in before):
            sites.append(site)
    site = one(sites, "access callback")
    slot = image.u32(literal_of(image.disasm(site, 1)[0]))
    if slot not in STATIC_RAM:
        raise LookupError(f"callback slot {slot:#x} is not in static RAM")
    return image.entry(site), site, slot


def stock_callback(image, slot):
    """The callback the firmware registers in the slot.

    A two-instruction function stores its argument in the slot. The only
    caller of that function loads the stock callback's address from its
    constants just before the call.
    """
    setters = []
    for literal in image.constants(slot):
        for load in literal_loads(image, literal):
            ins = image.disasm(load, 2)
            if len(ins) == 2 and ins[1].mnemonic == "str" \
                    and ins[1].op_str.split(", [")[1].rstrip("]") == ins[0].op_str.split(", ")[0]:
                setters.append(load)
    setter = one(setters, "slot setter")
    caller = one(image.callers(setter), "caller of the slot setter")
    values = [image.u32(literal_of(x)) for x in instructions_before(image, caller, 4)
              if x.mnemonic == "ldr" and x.op_str.startswith("r0, [pc") and is_code_address(image, image.u32(literal_of(x)))]
    if not values:
        raise LookupError("stock callback: nothing loaded into r0 before the call")
    return values[-1] & ~1                      # the argument of the call: the last value loaded into r0


# ------------------------------------------------------------------- flash

def flash_dispatchers(image):
    """The raw flash read, write and erase routines.

    Each saves its arguments, calls one function that returns a table of
    routines, and calls entry 0 (read), 1 (write) or 2 (erase) of that
    table with the same arguments.
    """
    tables = {}
    code = image.code
    for offset in range(0, len(code) - 40, 2):
        half = code[offset] | code[offset + 1] << 8
        if half & 0xFE00 != 0xB400 or not half & 0x100:      # push {.., lr}
            continue
        ins = image.disasm(ROM + offset, 14)
        if not ins or ins[0].mnemonic != "push" or sum(x.mnemonic in ("mov", "adds") for x in ins[1:4]) < 2:
            continue
        call = next((x for x in ins[1:5] if x.mnemonic == "bl"), None)
        if call is None:
            continue
        rest = ins[ins.index(call) + 1:]
        if len(rest) < 5 or rest[0].mnemonic != "ldr" or not rest[0].op_str.split(", ")[1].startswith("[r0") \
                or rest[1].mnemonic != "cmp" or rest[2].mnemonic != "beq" \
                or not any(x.mnemonic == "blx" for x in rest[3:7]):
            continue
        entry = int(rest[0].op_str.split("#")[1].rstrip("]"), 0) if "#" in rest[0].op_str else 0
        tables.setdefault(call.op_str, {})[entry] = ROM + offset
    for entries in tables.values():
        if {0, 4, 8} <= set(entries):
            return entries[0], entries[4], entries[8]
    raise LookupError("flash dispatchers: no read, write and erase trio")


# ------------------------------------------------------------------ reboot

def _loops_forever(image, start):
    """True when a call in the function is followed directly by a branch to itself."""
    ins = image.disasm(start, 60)
    return any(ins[k].mnemonic == "bl" and ins[k + 1].mnemonic == "b" and ins[k + 1].op_str == f"#{ins[k + 1].address:#x}"
               for k in range(len(ins) - 1))


def _disables_interrupts(image, start):
    """True when the function calls, then sets r0 to 1, then calls again."""
    ins = image.disasm(start, 10)
    return any(ins[k].mnemonic == "bl" and ins[k + 1].op_str == "r0, #1" and ins[k + 2].mnemonic == "bl"
               for k in range(len(ins) - 2))


def reboot(image):
    """Beken's reboot routine.

    It opens the watchdog device by name, waits, sends it the reboot
    command, closes it and then loops forever. 1.5.21 holds two nearly
    identical such routines. The tools reach the one that first disables
    interrupts, so that is the one chosen.
    """
    found = []
    pos = image.code.find(b"wdt\0")
    while pos >= 0:
        for literal in image.constants(ROM + pos):
            for load in literal_loads(image, literal):
                start = image.function(load)
                if _loops_forever(image, start):
                    found.append(start)
        pos = image.code.find(b"wdt\0", pos + 1)
    found = sorted(set(found))
    preferred = [start for start in found if _disables_interrupts(image, start)]
    return one(preferred or found, "reboot routine")


def profile(image):
    """Every address the chain needs, for one image."""
    gatt, _, slot = access_callback(image)
    decoder_address = decoder(image)
    state, packet = receive_variables(image, decoder_address)
    marker, offset, length = reply_marker(image)
    read, write, erase = flash_dispatchers(image)
    return {
        "decoder": decoder_address,
        "state_variable": state,
        "packet_variable": packet,
        "marker": marker,
        "reply_offset": offset,
        "reply_length": length,
        "callback_slot": slot,
        "gatt_callback": gatt,
        "stock_callback": stock_callback(image, slot),
        "flash_read": read,
        "flash_write": write,
        "flash_erase": erase,
        "reboot": reboot(image),
    }


REFERENCE = {                                       # firmware 1.5.21, from the lights
    "decoder": 0xC2568,
    "state_variable": 0x405E2C,
    "packet_variable": 0x405E28,
    "marker": 0x405E10,
    "reply_offset": 55,
    "reply_length": 22,
    "callback_slot": 0x3F9284,
    "gatt_callback": 0xB7618,
    "stock_callback": 0x82EE4,
    "flash_read": 0x9BD64,
    "flash_write": 0x9BD86,
    "flash_erase": 0x9BDA8,
    "reboot": 0x41E78,                              # the tools reach it through a trampoline, 0x44A89
}


def main():
    for path in sys.argv[1:]:
        try:
            found = profile(fwtool.load(path))
        except LookupError as exc:
            print(f"{path}: {exc}")
            continue
        print(path)
        for name, expected in REFERENCE.items():
            mark = "same as 1.5.21" if found[name] == expected else f"DIFFERS from 1.5.21 ({expected:#x})"
            print(f"  {name:<16} {found[name]:#010x}   {mark}")


if __name__ == "__main__":
    main()
