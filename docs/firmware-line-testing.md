# Offline BK7231N firmware-line test

The `oem_bk7231n_light_ty` 1.5.21 install chain was demonstrated on two
lights. This follow-up runs the real Bluetooth fragment decoder and its copy
routine from public, decrypted application images. No light was contacted.

## Decoder result

`dev/test_firmware_line.py` locates the decoder by its unique 1.5.21 entry
signature, executes it in Unicorn 2.1.4 with a 20-byte destination buffer,
and checks bytes changed immediately after that buffer. Its control input
fits the buffer. The other inputs are well-formed fragments with 21 or 64
payload bytes.

| Firmware | SDK | Application SHA-256 prefix | Decoder address | Bytes changed after buffer, 20 / 21 / 64 payload bytes |
| --- | --- | --- | --- | --- |
| 1.5.21 | 3.3.40 | `c14523b75c009478` | `0xC2568` | 0 / 1 / 44 |
| 1.5.32 | 3.3.42 | `f07f18e78cedc79e` | `0xC28D8` | 0 / 1 / 44 |
| 1.5.40 | 3.3.43 | `a9bfdd38de0ebb20` | `0xC1C08` | 0 / 1 / 44 |
| 1.5.40, second application variant | 3.3.43 | `a8db0e715a319efb` | `0xC1C08` | 0 / 1 / 44 |
| 1.6.0 | 3.3.44 | `a2aa7b9b4c30e6ac` | `0xC2348` | 0 / 1 / 44 |

A second public 1.5.32 full dump has an identical application-region byte
sequence to the 1.5.32 image in the table. The two 1.5.40 application
variants were tested separately. They are one build: a sixth 1.5.40 dump
holds the same application bytes as the other five, but no container
header for them, so the tools that extract by that header did not find
the application in it. The application extracted from it by a pattern
search instead is the same as the table's image for its first 970,557
bytes; the two differ only after that. Every address that
`dev/locate.py` finds in it is the address it finds in the table's image.
The six dumps are treated as one firmware.

The 1.5.21 full-chain Thumb-entry emulator,
[`emulate-ble-thumb-entry-v2.py`](../dev/emulator/emulate-ble-thumb-entry-v2.py),
was rerun as a control and passed 31/31 checks. Its addresses, allocator
setup, flash calls and assembled payloads are specific to that build. The
table establishes the same decoder overflow in the tested newer images. It
does not establish a complete OverBLEwn installation on those versions.
The [firmware matrix plan](firmware-matrix-plan.md) tracks the work of
porting the chain to those versions.

The newer images also contain exact 16-byte entry matches for the 1.5.21
allocator, GATT callback and indirect-call gadget. Disassembly of each GATT
callback shows the RAM slot it reads before the indirect call. These are
static observations that help scope a future full-chain emulator port.

| Firmware | Allocator | GATT callback | Indirect-call gadget | Callback RAM slot |
| --- | --- | --- | --- | --- |
| 1.5.21 | `0xB41F8` | `0xB7618` | `0x2F8A6` | `0x3F9284` |
| 1.5.32 | `0xB43B0` | `0xB78D4` | `0x2F946` | `0x3F9284` |
| 1.5.40 | `0x821B8` | `0xCDBD0` | `0x2FB06` | `0x3F94D8` |
| 1.6.0 | `0x82208` | `0xCE524` | `0x2FB5E` | `0x3F94E4` |

The full flash dumps used for this test are from
[openshwprojects/FlashDumps](https://github.com/openshwprojects/FlashDumps/tree/main/IoT/BK7231N).
They and their extracted storage stay outside Git because dumps can contain
device credentials. Run the harness on decrypted application binaries with
`python dev/test_firmware_line.py <decrypted-app.bin> ...` after installing
`unicorn==2.1.4` in a test environment.

## Versions awaiting decrypted images

The [Tuya OTA URL index](https://github.com/divadiow/Misc/blob/5a6a47f7af5223d78348071bdac092994c6285a5/Tuya/Tuya-OTA-urls/channel-0/urls-bk7231n.txt)
lists vendor images for 1.5.29 and 1.6.3. Both were downloaded and their
Tuya UG wrappers and RBL headers parsed. The RBL algorithm field is `0x102`
(`CRYPT_AES256 | COMPRESS_GZIP`) in both. `bk7231tools` 2.1.2 can extract
decrypted code from a full flash dump, but its RBL parser does not unpack
these encoded OTA payloads. Neither OTA image contains the decoder's plain
signature, so neither was passed to the emulator.

| Version | Public OTA SHA-256 | Result |
| --- | --- | --- |
| 1.5.29 | `4fbf09629f6e202cd777b688e22877c870d0e33ee98915a197b1b1e2dbdc0247` | Awaiting decrypted application |
| 1.6.3 | `5900b83bc438babeba82f54813333adcdc0db5c85042f097eb1cb5c1706accbd` | Awaiting decrypted application |

CloudCutter's [firmware inventory](https://github.com/tuya-cloudcutter/tuya-cloudcutter/wiki/Known-Patched-Firmware)
lists these versions, but that inventory concerns its own exploit. It is not
evidence that OverBLEwn's decoder overflow is fixed or exploitable there.
