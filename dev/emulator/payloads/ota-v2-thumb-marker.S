.syntax unified
.thumb
.thumb_func
.global _start

/* Thumb marker-only probe: cursor fix + callback restore + marker + return.
 * No forwarding, no event patching, no stock callback call.
 * Host prefix "e0 00 00" for the odd-pointer Thumb entry.
 *
 * After this probe, the callback should be restored to stock. A normal
 * query sent afterward goes through the stock path. If the reply
 * carries "MARK" at body offset 55, the Thumb code executed fully.
 */
_start:
    push    {r4, r5, r6, r7, lr}
    /* fix the receive cursor: state->dest = P + 0x7F0 */
    movs    r4, #0x40
    lsls    r4, r4, #8
    adds    r4, #0x5E
    lsls    r4, r4, #8
    adds    r4, #0x2C               /* r4 = 0x405E2C */
    ldr     r4, [r4]                /* r4 = the state object */
    movs    r5, #0x40
    lsls    r5, r5, #8
    adds    r5, #0x5E
    lsls    r5, r5, #8
    adds    r5, #0x28               /* r5 = 0x405E28 */
    ldr     r5, [r5]                /* r5 = P */
    movs    r6, #0x7F
    lsls    r6, r6, #4              /* r6 = 0x7F0 */
    adds    r5, r6                  /* r5 = P + 0x7F0 */
    str     r5, [r4, #0x14]         /* state->dest = P + 0x7F0 */
    /* restore the stock GATT callback */
    movs    r4, #0x3F
    lsls    r4, r4, #8
    adds    r4, #0x92
    lsls    r4, r4, #8
    adds    r4, #0x84               /* r4 = 0x3F9284 */
    /* 0x00082EE5, most-significant byte first: 08 -> 082E -> 082EE5.
     * (The earlier port started from #0x82, which produced 0x00822EE5.) */
    movs    r5, #0x08
    lsls    r5, r5, #8
    adds    r5, #0x2E
    lsls    r5, r5, #8
    adds    r5, #0xE5               /* r5 = 0x82EE5 */
    str     r5, [r4, #0]            /* callback := stock */
    /* write "MARK" to the reply source */
    movs    r6, #0x40
    lsls    r6, r6, #8
    adds    r6, #0x5E
    lsls    r6, r6, #8
    adds    r6, #0x10               /* r6 = 0x405E10 */
    movs    r7, #0x4B               /* "MARK" = 0x4B52414D LE, MSB first */
    lsls    r7, r7, #8
    adds    r7, #0x52
    lsls    r7, r7, #8
    adds    r7, #0x41
    lsls    r7, r7, #8
    adds    r7, #0x4D               /* r7 = 0x4B52414D */
    str     r7, [r6, #0]
    /* return — no forwarding */
    pop     {r4, r5, r6, r7, pc}
