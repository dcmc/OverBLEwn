.syntax unified
.thumb
.thumb_func
.global _start

/* Escalation probe 2: push/pop one register, then return.
 * Same entry as bx-lr; proves the stack below the GATT callback's frame
 * is writable and that a callee-saved push/pop pair returns cleanly. */
_start:
    push    {r4}
    pop     {r4}
    bx      lr
