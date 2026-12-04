.syntax unified
.thumb
.thumb_func
.global _start

/* Escalation probe 1: return immediately.
 * Host prefix "e0 00 00" -> entry at value-1 (halfword e000, "b .+4")
 * -> value+3 == here.  lr is the gadget's return address, so bx lr
 * returns to the gadget, which pops {r3, pc} back into the GATT
 * callback with r0 = event type.  If the light survives this, the
 * Thumb entry works. */
_start:
    bx      lr
