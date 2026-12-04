# Flash layout and where a light keeps its settings

This is what the 2 MB flash of a BK7231N module with Tuya firmware looks
like. The addresses were confirmed on lights running 1.5.21. The sizes
of the settings areas come from the firmware's own list of them, in the
1.5.40 program at address `0xE2758` and in the routine at `0x43644`.

## Map

| Area | Start | Size | Contents |
| --- | --- | --- | --- |
| Boot loader | `0x000000` | `0x11000` | the first-stage loader; the header of its container is at `0x10F9A` |
| Program | `0x011000` | `0x119000` | the application, in a container with a checksum every 32 bytes; its stored form runs to about `0x10D000` and its header is at `0x129F0A` |
| Staging area (download partition) | `0x12A000` | `0xA6000` | an image waiting to be installed; erased on a light that has installed its firmware |
| RF data | `0x1D0000` | `0x1000` | factory data in tag-length-value form; the Wi-Fi address of the light is in it, at `0x1D0024` on the second light |
| User-file store | `0x1D1000` | `0x19000` | one sector, then the file area from `0x1D2000`: index page at `0x1D2000`, data pages from `0x1D3000` |
| Run-time record | `0x1EB000` | `0x1000` | a short record that the firmware writes, which starts with `0xA5` |
| Protected records | `0x1ED000` | `0x1000` | the records `gw_bi` and `gw_wsm` again, encrypted with a fixed key |
| Key-value store | `0x1EE000` | `0x12000` | key block first, then 4 KiB data blocks to the end of the flash |

The record at `0x1EB000` and the protected records were seen in public
dumps and in the program's code, not read from a light. On two public
dumps, one of 1.5.21 and one of 1.5.40, the protected records were byte
for byte the same as those two records in the key-value store.

`dev/build_tuya_image.py` builds a flash image for a light from the
program of a public dump and the reads of that light's settings. Its
notes say which parts of the flash it copies.

## Flash offsets and memory addresses differ

The processor sees the program at address `0x10000`. The same bytes sit at
flash offset `0x11000`. The stored copy carries a 16-bit checksum after
every 32 data bytes, and the chip's flash controller removes those when it
reads. Two consequences:

- A raw flash read at `0x10000` shows the factory layout, not the running
  program. Compare raw reads with a raw flash dump.
- A read through the memory map at address `0x10000` shows the running
  program without the checksums.

The tools read flash through the chip's flash routine, so their addresses
are flash offsets.

## The two settings stores

Tuya light firmware keeps its settings in two stores in flash. Both may
hold the wiring record of a light. `tools/read_config.py` reads both and
decodes whichever has it.

### Key-value store

The store starts with a 4 KiB key block and continues with 4 KiB data
blocks. The blocks are encrypted with AES in ECB mode; the key block is
encrypted with a fixed key and holds the key for the data blocks. The
`bk7231tools` package can decode it (`KVStorage`).

Records seen on lights:

| Record | Contents |
| --- | --- |
| `gw_di` | version information: firmware version, bootloader version, protocol version |
| `user_param_key` | the wiring record, when the firmware wrote it here |
| `gw_bi`, `gw_ai`, `tuya_seed` and others | the light's device keys and credentials |

The standard extraction in `bk7231tools` reads only the first 32 KiB of
the store. Read at least 64 KiB and stop at the first erased block. In a
public dump, the pages of one record were in the last sector of the
flash.

### User-file store

The store has an index page at `0x1D2000` with named records followed by
data pages from `0x1D3000`. The names on the lights tested were
`oem_cfg`, `gamma_cfg` and `log_seq_stat`. The data pages are not
encrypted. The wiring record is plain text there, in a `{name:value,...}`
format without quotes, starting with a brace.

## The wiring record

The record names the colour mode and the pin of every colour channel.

| Field | Meaning |
| --- | --- |
| `cmod` | colour mode: `rgb`, `cw` (cool and warm white), `rgbcw`, `rgbc` or `c` |
| `dmod` | driver type; `0` means the pins drive the LEDs directly with PWM |
| `r_pin`, `g_pin`, `b_pin`, `c_pin`, `w_pin` | pin numbers of the red, green, blue, cool white and warm white channels |
| `r_lv` and the other `*_lv` fields | active level of each channel; `1` means active high |
| `pwmhz` | PWM frequency in hertz |

Pins appear in the record only for the channels the light has. On the two
lights tested the record read `cmod:rgb`, `r_pin:26`, `g_pin:6`,
`b_pin:24` and `pwmhz:2000`.

When `dmod` is not `0`, the light has a driver chip and the pin fields do
not apply. The Tuya Pinout Config page of the LibreTiny documentation
lists the driver chips and their fields.

The BK7231N has six PWM-capable pins: P6 (PWM0), P7 (PWM1), P8 (PWM2),
P9 (PWM3), P24 (PWM4) and P26 (PWM5).

## Pin registers

The stock firmware configures each pin with one 32-bit word. Reading these
words shows which pins the running software drives.

| Register | Address | Layout |
| --- | --- | --- |
| Pin configuration | `0x00802800 + 4 * pin` | bit 0 input level, bit 1 output level, bit 2 input enable, bit 3 output enable, bit 4 pull-up, bit 5 pull enable, bit 6 peripheral function enable |
| Function select, pins 0 to 15 | `0x00802880` | two bits per pin; `1` selects the PWM function |
| Function select, pins 16 to 31 | `0x008028B8` | two bits per pin |
| PWM controllers | `0x00802B00 + 0x40 * group` | three groups of two channels; the control word has the mode and enable bits of both channels, then four time registers per channel |

`tools/read_pins.py` reads and decodes these.

## What the kickstart does to the stores

The LibreTiny kickstart uses the area from `0x1D3000` for its own settings.
That area overlaps the data pages of the user-file store. Read a light's
configuration before writing the kickstart to it.
