.syntax unified
.arm
.global _start

/* Final payload (v2): restore the stock GATT callback, then invoke the
 * stock software reset routine at 0x44A88 (Thumb entry 0x44A89) that was
 * already exercised live by probe-ble-reset-reentry. The light reboots
 * with the kickstart RBL in the download partition; the bootloader's
 * RT-Thread OTA logic verifies and installs it automatically.
 */
_start:
    push    {r4, lr}
    ldr     r4, =0x003f9284
    ldr     r3, =0x00082ee5
    str     r3, [r4]                 /* callback := stock              */
    ldr     r3, =0x00044a89
    blx     r3                       /* stock software reset            */
    pop     {r4, pc}
    .ltorg
