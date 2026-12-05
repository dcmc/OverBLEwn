# Firmware matrix plan

OverBLEwn was proven on two lights running Tuya firmware 1.5.21. This plan
tests the chain against the public BK7231N firmware images, offline, and
makes the tools select the right procedure for the firmware a light runs.

The starting point is the tag `v1.5.21-proven`. The tag `v1.5.40-proven`
marks the commit at which the tools recorded 1.5.40 as proven as well.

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
| Beta | Chain emulated, and the tools accept the firmware, labelled as a beta. Nothing of the chain has been run on a light with it |
| Device-proven | The full chain was run on a light running that firmware |

Firmware 1.5.21 is device-proven, by runs on two lights, and 1.5.40 by
a run on one.

## What the emulator cannot show

Four things need a light running the firmware:

- whether the two memory blocks sit side by side after power-up;
- whether the memory around the callback slot runs code;
- whether that firmware's boot loader installs a staged image;
- how the real flash driver behaves.

A firmware that reaches "chain emulated" is not yet offered by the
tools. The owner decides whether it is offered as a beta. One run on a
light then shows whether it works there. If the whole chain runs, the
firmware is device-proven from then on. 1.5.40 took this path.

The emulator check stops at the entry of the flash routines and of the
reboot routine and models them. So it shows that the program calls the
addresses that were found for a firmware; it does not run those routines.
For 1.5.32, 1.5.40 and 1.6.0, `dev/same_code.py` shows that these
routines are the same code as in 1.5.21, where they ran on lights. The
decoder and the stock callback are the same code too.

## Runs on lights

| Date | Firmware | Light | Result |
| --- | --- | --- | --- |
| 2026-12-03 and 2026-12-04 | 1.5.21 | two Novostella floodlights | Full chain: the kickstart was written and installed |
| 2026-12-04 | 1.5.40 | one of the same floodlights, after it was flashed with an image built by `dev/build_tuya_image.py` | Full chain: the resident program ran, the firmware check passed on all 631 blocks, the flash test passed, and the kickstart was written, verified and installed by the boot loader at a restart |

On 1.5.40 the first start behaved as 1.5.21 does when the two receive
blocks are not side by side: the three writes were accepted and the
program did not run. Nothing on the light changed in that attempt. After
one power cycle the program ran.

The light had been flashed with an image from `dev/build_tuya_image.py`,
which carries the settings read from the second floodlight. Its owner
then added the light to the Tuya app, found that it behaved normally, and
put it into pairing mode, as every run of the tools on a light is made
with the light in pairing mode. The settings read back from the light
before the kickstart write show what the firmware had done by then. It
kept the key of the settings store and the binding record, wrote its own
version record, and, as a Tuya device does when it is reset, removed the
Wi-Fi record, the timers and the pin record of the settings store. The
pin record of the file store remained.

## Open items

- `install_kickstart.py` takes the restart for a lost link. The light
  restarts as soon as the command arrives and no longer answers, and the
  script tries twelve times to reach it again before it reports that the
  reset was sent. On 2026-12-04 that took about 25 minutes, and the light
  had started the kickstart long before. The script should finish as soon
  as the link drops after the restart command.
- 1.5.32 and 1.6.0 pass the same emulator checks as 1.5.40 and have not
  been run on a light. Whether the tools offer them, as betas, is for
  the owner to decide.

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
one examined, a 1.5.40 dump, holds the same application bytes as the
other 1.5.40 dumps but no header for them. The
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

Status: the resident program passes 34 of 34 checks against 1.5.21,
1.5.32, 1.5.40 and 1.6.0. The checks also show, for each image, that
the firmware keeps the same record after the callback slot as 1.5.21,
that the flash and reboot routines are the same code as in 1.5.21, and
that the image's own allocator places the two receive blocks side by
side, after which the overflow write of the tools reaches the callback
slot. The tools themselves, run in the emulator against an image, pass
9 of 9 checks on 1.5.21 and 1.5.40. The addresses and the result of each
are in `dev/profiles/`. The program has run on lights for 1.5.21 and 1.5.40.
Versions before 1.5.21 are out of scope.

### 4. The tools use the procedure of the firmware the user names

- Each image that passes the chain emulation gets a profile: its
  addresses, flash layout, the checksums of its stub images and the
  block sums of public dumps of its program area.
- The user names the firmware with `--firmware`, and every tool takes its
  addresses and images from that firmware's profile.
- Once the program is installed, the tools compare sums of 25 blocks of
  the light's program area with the reference sums. `install_stub.py`,
  `flash_test.py` and `install_kickstart.py` stop when they differ, so
  nothing is written to a light that is not on the firmware named.
- `compare_flash.py` compares every block of the program area with the
  reference when no reference file is given.
- On a firmware that is a beta, `install_kickstart.py` asks for a typed
  confirmation before it erases anything.

Status: done for 1.5.40, which the tools offer. On 2026-12-04 the whole
chain was run on a light with it.

One thing planned here did not work: a read-only step that asks the
stock firmware for its version before the first write. The reply to a
device information request carries only the major and minor version
digits, and the advertisement carries only the protocol version, so the
tools cannot tell 1.5.21 from 1.5.40 before the first write.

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
| Which firmware beyond 1.5.21 is offered | 1.5.40, by the owner's decision, as a beta until the full chain was run on a light with it on 2026-12-04. 1.5.32 and 1.6.0 pass the same checks and are not offered |
| How a firmware is recognised before the first write | It is not. The user names it with `--firmware`; the tools check it once the program is installed |
| Are the OTA images for 1.5.29 and 1.6.3 decoded | Yes, when the census reaches them. They are in the light line and have no public dump |
| Where the private material is kept | In `access/` inside this repository, ignored by Git |
| Firmware versions before 1.5.21 | Out of scope |
