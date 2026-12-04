# Security policy

## What this repository contains

This repository documents a security weakness in Tuya light firmware and
ships tools that use it. The weakness lets any device in Bluetooth range
replace a light's firmware without authentication.

The affected firmware is `oem_bk7231n_light_ty` version 1.5.21 for the
Beken BK7231N chip. The same reassembly routine is present in later builds
of the same firmware that were examined.

## Disclosure status

The weakness has not been reported to Tuya. There is no fix from the
vendor at the time of writing.

If you build on this work and plan to publish, report the issue to the
vendor first and give them time to release a fix. A private report with
the technical details from `docs/exploit.md` is enough to start.

## Reporting a problem

To report an error in this documentation or the tools, open an issue in
the repository.

Do not use the issue tracker to report a new security problem in a
vendor's product. Report it to the vendor.

## Responsible use

Use these tools only on devices you own. Replacing firmware on a device
that belongs to someone else is illegal in most places, and the tools make
a permanent change that the device's own software cannot undo.

The settings files that `read_config.py` and `dump_flash.py` write hold
the keys and Wi-Fi credentials of the light they were read from. Keep them
private and delete them when you are done with them.
