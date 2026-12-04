# Firmware matrix

This page is generated from `dev/results/census.json` by
`dev/firmware_matrix.py`. It describes the public dumps of the
[BK7231N folder of openshwprojects/FlashDumps](https://github.com/openshwprojects/FlashDumps/tree/main/IoT/BK7231N)
as catalogued by `dev/firmware_census.py`. No light was contacted.

## Totals

| | Count |
| --- | --- |
| Dumps in the folder | 578 |
| Dumps decrypted | 528 |
| Distinct application images | 188 |
| Dumps with a boot loader but no application container | 38 |
| Files too small to be a dump (boot ROM and eFuse companions) | 12 |
| Images that reproduce the decoder overflow | 89 |
| Images with no decoder that has the known entry bytes | 99 |
| Images with a family name in a form the census recognises | 149 of 188 |
| Images with a version string in a form the census recognises | 144 of 188 |

## How to read the decoder column

The decoder test runs the real packet decoder of an image in an
emulator and counts the bytes it changes after a 20-byte buffer. The
three numbers are for a 20-byte, a 21-byte and a 64-byte payload.
The 1.5.21 result is 0, 1 and 44.

"No decoder with the known entry bytes" is not a negative result.
It means the first 16 bytes of the decoder differ in that build, or
that the routine is elsewhere. Those images have not been tested.

A reproduced overflow is not a reproduced installation. The rest of
the chain has only been emulated for 1.5.21, and installed on lights
only for 1.5.21.

## The light line

Images whose application carries the firmware key `key8u54q9dtru5jw`.

| Version | Application | Image SHA-256 prefix | Dumps | SDK | Decoder |
| --- | --- | --- | --- | --- | --- |
| 1.2.7 | oem_bk7231n_light_ty | `f11a38252f0a` | 1 | - | no decoder with the known entry bytes |
| 1.2.16 | oem_bk7231n_light_ty | `f8d92f6d42d8` | 17 | - | no decoder with the known entry bytes |
| 1.3.1 | oem_bk7231n_light_ty | `afef38437de9` | 3 | - | no decoder with the known entry bytes |
| 1.3.21 | oem_bk7231n_light_ty | `04782790f74c` | 14 | - | overflow reproduced, decoder at `0xd5e58` |
| 1.5.10 | oem_bk7231n_light_ty | `59d74d4b7d94` | 1 | 3.3.2 | overflow reproduced, decoder at `0xc1ab0` |
| 1.5.21 | oem_bk7231n_light_ty | `c14523b75c00` | 6 | 3.3.40 | overflow reproduced, decoder at `0xc2568` |
| 1.5.32 | oem_bk7231n_light_ty | `f07f18e78ced` | 6 | 3.3.42 | overflow reproduced, decoder at `0xc28d8` |
| 1.5.40 | oem_bk7231n_light_ty | `a9bfdd38de0e` | 5 | 3.3.43 | overflow reproduced, decoder at `0xc1c08` |
| 1.6.0 | oem_bk7231n_light_ty | `a2aa7b9b4c30` | 2 | 3.3.44 | overflow reproduced, decoder at `0xc2348` |

9 images carry the key. 6 of them reproduce the
decoder overflow. The dumps counted under one image all hold the same
application bytes, whatever their file names say.

## What this census does not cover

- The Tuya OTA images for versions 1.5.29 and 1.6.3. They have no public
  dump and are not in this count.
- The 38 dumps with no application container. One was examined: its
  application partition holds no container header where the others do.
  The reason for the others was not established.
- Whether any chain step after the decoder works on any version other
  than 1.5.21.
