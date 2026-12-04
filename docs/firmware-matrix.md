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
the chain is checked separately: the resident program that the tools
install is run in an emulator against a firmware image's own code
(`dev/emulator/test_resident_stub.py`). Its result is in the last
column of the table below and in `dev/profiles/`. In that check the
flash routines and the reboot routine are stopped at their entry and
modelled, not run. The same check compares their code with the code
of 1.5.21, where they ran on lights, and finds it the same.

## The light line

Images whose application carries the firmware key `key8u54q9dtru5jw`.

| Version | Application | Image SHA-256 prefix | Dumps | SDK | Decoder | Resident program |
| --- | --- | --- | --- | --- | --- | --- |
| 1.2.7 | oem_bk7231n_light_ty | `f11a38252f0a` | 1 | - | no decoder with the known entry bytes | not emulated |
| 1.2.16 | oem_bk7231n_light_ty | `f8d92f6d42d8` | 17 | - | no decoder with the known entry bytes | not emulated |
| 1.3.1 | oem_bk7231n_light_ty | `afef38437de9` | 3 | - | no decoder with the known entry bytes | not emulated |
| 1.3.21 | oem_bk7231n_light_ty | `04782790f74c` | 14 | - | overflow reproduced, decoder at `0xd5e58` | not emulated |
| 1.5.10 | oem_bk7231n_light_ty | `59d74d4b7d94` | 1 | 3.3.2 | overflow reproduced, decoder at `0xc1ab0` | not emulated |
| 1.5.21 | oem_bk7231n_light_ty | `c14523b75c00` | 6 | 3.3.40 | overflow reproduced, decoder at `0xc2568` | 34/34 checks passed; run on two lights |
| 1.5.32 | oem_bk7231n_light_ty | `f07f18e78ced` | 6 | 3.3.42 | overflow reproduced, decoder at `0xc28d8` | 34/34 checks passed; not run on a light |
| 1.5.40 | oem_bk7231n_light_ty | `a9bfdd38de0e` | 5 | 3.3.43 | overflow reproduced, decoder at `0xc1c08` | 34/34 checks passed; offered by the tools as a beta; not run on a light |
| 1.6.0 | oem_bk7231n_light_ty | `a2aa7b9b4c30` | 2 | 3.3.44 | overflow reproduced, decoder at `0xc2348` | 34/34 checks passed; not run on a light |

9 images carry the key. 6 of them reproduce the
decoder overflow. The dumps counted under one image all hold the same
application bytes, whatever their file names say.

## What this census does not cover

- The Tuya OTA images for versions 1.5.29 and 1.6.3. They have no public
  dump and are not in this count.
- The 38 dumps with no application container. One, a 1.5.40 dump,
  was examined: it holds the application bytes of the other 1.5.40
  dumps, but no header in front of the staging area for them. The
  reason for the others was not established.
- The Tuya firmware versions before 1.5.21. They are out of scope, so
  their images are catalogued and decoder-tested but nothing more.
- Whether the resident program works on a light for any version other
  than 1.5.21. The tools offer 1.5.40 as a beta; for 1.5.32 and 1.6.0
  it is emulated only.
- Whether the memory at the callback slot runs code on the chip for
  1.5.40 and 1.6.0, where the slot is at a different address than in
  1.5.21.
