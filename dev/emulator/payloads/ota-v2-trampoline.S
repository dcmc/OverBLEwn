.syntax unified
.thumb
.thumb_func
.global _start

/* Slot-window trampoline, assembled at link address 0 and running at
 * 0x3F9288 (both 0 mod 4, so the literal offset holds).
 * Entry: r0 = event, lr = return into the GATT callback.
 *   r4 = P (the 0x808-byte assembled-packet buffer, [0x405E28]) + 61:
 *   Thumb entry of the payload stored by ota-v2-p-exec.py at P+60. */
_start:
    ldr     r4, .LPTR
    ldr     r4, [r4]
    adds    r4, #61
    bx      r4
    .align  2
.LPTR:
    .word   0x405E28
