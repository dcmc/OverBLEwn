# Firmware matrix plan

OverBLEwn was proven on two lights running Tuya firmware 1.5.21. This plan
tests the chain against the public BK7231N firmware images, offline, and
makes the tools select the right procedure for the firmware a light runs.

The starting point is the tag `v1.5.21-proven`. The work is on the
`firmware-matrix` branch.

## What "confirmed working" means

An emulator cannot show everything a light does. Each firmware image is
therefore placed at one of these levels, and the tools and documents say
which level a firmware has reached.

| Level | Meaning |
| --- | --- |
| Catalogued | The dump is decrypted and the firmware is identified |
| Decoder overflow | The overflow is reproduced by running that image's real packet decoder |
| Addresses found | Every address the chain uses is located in the image by a repeatable search, and checked by running it |
| Chain emulated | A stub built for that image's addresses passes the same checks as the 1.5.21 chain |
| Device-proven | The full chain was run on a light running that firmware |

Only firmware 1.5.21 is device-proven.

## What the emulator cannot show

Four things need a light running the firmware:

- whether the two memory blocks sit side by side after power-up;
- whether the memory around the callback slot runs code;
- whether that firmware's boot loader installs a staged image;
- how the real flash driver behaves.

A firmware that reaches "chain emulated" is not yet supported for
installation. It needs one device test first.

The emulator check stops at the entry of the flash routines and of the
reboot routine and models them. So it shows that the program calls the
addresses that were found for a firmware; it does not run those routines.

## Phases

### 0. Baseline and workspace

- Tag the last 1.5.21 commit and open the `firmware-matrix` branch.
- Keep a pinned offline test environment in `.venv` (the packages are in
  `dev/requirements.txt`).
- Keep dumps, decrypted applications and extraction logs in the private
  `access/` folder, which Git ignores.

Status: done.

### 1. Census of every public dump

- Fetch the dumps of the `IoT/BK7231N` folder of
  [openshwprojects/FlashDumps](https://github.com/openshwprojects/FlashDumps/tree/main/IoT/BK7231N).
- Confirm the chip of each dump, decrypt its application, and read the
  firmware family, version, SDK version and build stamp.
- Group dumps that share one application image, so each image is tested
  once.
- Record every dump that cannot be decrypted on a short list.

Status: the public dumps are catalogued in
[firmware-matrix.md](firmware-matrix.md): 528 of 578 decrypt to 188
distinct application images. Open: 38 dumps hold a boot loader but no
application container, and the cause is known for one of them only. The
Tuya OTA images for 1.5.29 and 1.6.3 are in `access/ota/` and have not
been decoded yet.

### 2. One test harness driven by firmware profiles

- Bring the chain emulator into `dev/` and reproduce its 31 checks on
  1.5.21 as the gate for every later change.
- Replace the hard-coded 1.5.21 addresses with searches that find each
  address in an image.

Status: done. `dev/locate.py` finds the thirteen addresses the resident
program uses. In 1.5.21 they are the addresses known from the lights. The
program that the tools install has its own check,
`dev/emulator/test_resident_stub.py`.

### 3. Test each image in stages

Every unique image is catalogued and given the decoder test. The chain is
emulated for the light line only: the firmware family
`oem_bk7231n_light_ty` with firmware key `key8u54q9dtru5jw`.

Status: the resident program passes 25 of 25 checks against 1.5.21,
1.5.32, 1.5.40 and 1.6.0. The addresses and the result of each are in
`dev/profiles/`. The program has run on lights only for 1.5.21. Versions
before 1.5.21 are out of scope.

### 4. The tools identify the light, then use that firmware's procedure

- Each image that passes the chain emulation gets a profile: its
  addresses, flash layout, reference hashes and its own stub images.
- A new read-only `identify.py` asks the stock firmware for its product
  key and firmware version, and selects the profile or makes the tools
  refuse.
- `install_stub.py`, `compare_flash.py` and `install_kickstart.py` take
  their addresses from the selected profile.
- `install_kickstart.py` refuses unless `compare_flash.py` has matched the
  light against the profile's reference dump first.

Status: not started.

## The private folder

`access/` holds material that must not be in Git. Public dumps can hold
the Wi-Fi credentials and device keys of their previous owners, and the
firmware itself is not ours to publish.

| Path | Contents |
| --- | --- |
| `access/flashdumps/` | the public 2 MB dumps, under their original names |
| `access/extracted/` | decrypted applications and boot loaders, one folder per dump |
| `access/ota/` | Tuya OTA images that have no public dump |
| `access/kickstart/` | the ESPHome kickstart release file the installer checks |
| `access/manifests/` | file listings used to verify the downloads |

Nothing in the folder is printed or quoted in the documents or in the
test results. Only hashes, version numbers and addresses leave it.

## Decisions

| Question | Decision |
| --- | --- |
| Which firmware gets the chain emulation | The light line only. Other families get the decoder test. |
| Are emulator-confirmed profiles exposed in the tools | Yes, labelled as such, with the flash comparison enforced |
| Are the OTA images for 1.5.29 and 1.6.3 decoded | Yes, when the census reaches them. They are in the light line and have no public dump |
| Where the private material is kept | In `access/` inside this repository, ignored by Git |
| Firmware versions before 1.5.21 | Out of scope |
