.syntax unified
.thumb
.thumb_func
.global _start

/* Final payload, Thumb entry: restore the stock GATT callback, then
 * call the stock software reset routine 0x44A89 (Thumb entry; already
 * exercised live by probe-ble-reset-reentry).  The light reboots with
 * the kickstart RBL in the download partition and the bootloader
 * installs it.  Constants built MSB-first (0x82EE5 == 08 2E E5). */
_start:
    push    {r4, r5, r6, lr}
    movs    r4, #0x3F
    lsls    r4, r4, #8
    adds    r4, #0x92
    lsls    r4, r4, #8
    adds    r4, #0x84               /* r4 = 0x003F9284                */
    movs    r5, #0x08
    lsls    r5, r5, #8
    adds    r5, #0x2E
    lsls    r5, r5, #8
    adds    r5, #0xE5               /* r5 = 0x00082EE5                */
    str     r5, [r4]                /* callback := stock              */
    movs    r6, #0x04
    lsls    r6, r6, #8
    adds    r6, #0x4A
    lsls    r6, r6, #8
    adds    r6, #0x89               /* r6 = 0x00044A89                */
    blx     r6                      /* stock software reset           */
    pop     {r4, r5, r6, pc}
