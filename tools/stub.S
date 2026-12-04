.syntax unified
.thumb
.thumb_func
.global _start

/* Resident command stub for the light's executable static-RAM window.
 * Assembled at its runtime addresses in two pieces:
 *
 *   stage 1  0x3F9284..0x3F92E1  installed by the overflow's single
 *            cursor write (the slot is its first word)
 *   stage 2  0x3F92F0..             loaded by stage 1 from one more write
 *
 * Why (live results of 2026-12-03):
 *  - Code at 0x3F9288 runs; code at 0x405E10, in the heap packet buffer
 *    (0x419EA0) and in the receive mbuf (0x42EB48) does not.  Only static
 *    RAM below 0x400000 is known to be executable, and the overflow aims
 *    the receive cursor once per boot, so the payload must share the
 *    write that fills the callback slot.
 *  - The 0xFC-byte state structure at 0x3F9294 is referenced at +4 (a
 *    0x4C-byte record), +0x50 (a flag byte at 0x3F92E4) and
 *    +0xE4/+0xE6 (the connection handle the reply path needs).  The two
 *    pieces leave all of those alone.
 *  - The BLE handler copies every fragment the stock handler decodes to
 *    the cursor.  Stage 1 therefore parks the cursor in the upper half
 *    of the packet buffer (P + 0x700) before any normal request, so the
 *    window is never overwritten, and uses the same mechanism once to
 *    load stage 2: a write carrying command 6 is handed to the stock
 *    handler with the cursor at 0x3F92E8, and the decoder copies that
 *    write's bytes there (value bytes 1..8 land at 0x3F92E8..EF, stage
 *    2's bytes follow from 0x3F92F0).
 *
 * Entry (stage 1): r0 = event {type 7 @0, conn @2, handle @8, len @0xC,
 * data @0x10} from the GATT callback 0xB7618, which uses r5 (the receive
 * mbuf) after the call; r4-r7 are therefore preserved by push/pop.
 *
 * Command words in a write's value.  The value pointer is (mbuf data
 * + 3), so aligned words start at value+1:
 *   value+5..8   cmd: 1 read, 2 reset, 3 erase, 4 write, 5 checksum,
 *                    6 load stage 2; anything else, including a genuine
 *                    request (its header bytes land in this position), is
 *                    forwarded to the stock handler and answered.
 *   value+9..12  address A    value+13..16  count or length
 *   value+17..   data (write)
 *
 * read: the raw flash reader copies up to 20 bytes from A into the
 *       reply-marker source 0x405E10, which a device-info reply carries at
 *       body offset 55.  A is read through the driver, not through the
 *       memory-mapped flash address: the latter returned stale bytes for
 *       the download partition (live, 2026-12-03), so address-based reads
 *       and sums of a freshly written area are not trustworthy.
 * reset (stage 1): calls the stock software reset routine 0x44A89; the
 *       bootloader then installs a valid image found in the download
 *       partition.
 * erase/write: call the raw flash driver entry points that the stock
 *       wrappers call after their range check -- 0x9BDA8(A, 4096) and
 *       0x9BD86(A, value+17, len).  The wrappers themselves (0xCCA6C...)
 *       only admit up to three registered application partitions and
 *       returned 3 for every download-partition address (live,
 *       2026-12-03).  The raw result is stored in marker[4:8]; a read-back
 *       through the driver is the ground truth.
 * checksum: the raw reader fills the packet buffer's second quarter
 *       (P + 0x100 .. P + 0x700, 1536 bytes) from A and the sum of those
 *       bytes goes to marker[4:8].
 * Command frames are never forwarded: they are not valid frames, and the
 * stock decoder's known overflow on short headers must not be fed them.
 *
 * The addresses below belong to firmware 1.5.21. build_stub.py passes the
 * addresses of another firmware version as these names on the command
 * line; without them these values are used.
 */
#ifndef SLOT        /* the GATT callback slot in static RAM */
#define SLOT        0x3F9284
#endif
#ifndef STATEPTR    /* the variable holding the receive state object */
#define STATEPTR    0x405E2C
#endif
#ifndef PPTR        /* the variable holding the packet buffer */
#define PPTR        0x405E28
#endif
#ifndef STOCK       /* the stock Bluetooth callback, entered in Thumb mode */
#define STOCK       0x82EE5
#endif
#ifndef RESET       /* the stock software reset, entered in Thumb mode */
#define RESET       0x44A89
#endif
#ifndef MARK        /* the reply marker source */
#define MARK        0x405E10
#endif
#ifndef READ        /* the raw flash read routine, entered in Thumb mode */
#define READ        0x9BD65
#endif

/* ---------------- stage 1 ---------------------------------------------- */
.org SLOT
    .word   SLOT + 5                  /* the slot: Thumb entry four bytes in */

.org SLOT + 4
_start:
    push    {r4, r5, r6, r7, lr}
    adds    r7, r0, #0                 /* keep the event */
    ldr     r4, [r7, #0x10]
    adds    r4, #1                     /* aligned command base */
    ldr     r5, [r4, #4]               /* cmd */
    ldr     r4, .L1STATEPTR
    ldr     r4, [r4]                   /* the receive state object */
    movs    r6, #6
    cmp     r5, r6
    beq     .Lload
    /* park the receive cursor at P + 0x700 */
    movs    r6, #2
    cmp     r5, r6
    beq     .Lreset                    /* command 2: the stock software reset */
    /* park the receive cursor at P + 0x700 */
    ldr     r5, .L1PPTR
    ldr     r5, [r5]
    ldr     r6, .L1STAGE
    adds    r5, r5, r6
    str     r5, [r4, #0x14]
    ldr     r6, .L1MAIN
    bx      r6                         /* stage 2 continues with r7 = event */
.Lreset:
    ldr     r0, .L1RESET
    blx     r0
    b       .                           /* never returns; hold if it did */
.Lload:
    ldr     r5, .L1TARGET               /* 0x3F92E8 */
    str     r5, [r4, #0x14]
    ldr     r5, .L1STOCK
    adds    r0, r7, #0
    blx     r5                         /* the stock decoder copies this write */
    pop     {r4, r5, r6, r7, pc}
    .align  2
.L1STATEPTR: .word   STATEPTR
.L1PPTR:     .word   PPTR
.L1STAGE:    .word   0x000700
.L1MAIN:     .word   SLOT + 0x6D      /* stage 2, Thumb */
.L1TARGET:   .word   SLOT + 0x64
.L1STOCK:    .word   STOCK
.L1RESET:    .word   RESET         /* stock software reset, Thumb */
            .global _stage1_end
_stage1_end:

/* ---------------- stage 2 ---------------------------------------------- */
.org SLOT + 0x6C
.Lmain:                                 /* r5 = P + 0x700 (from stage 1), r7 = event */
    ldr     r4, [r7, #0x10]
    adds    r4, #1
    ldr     r3, [r4, #4]               /* cmd */
    ldr     r6, .LMARK                 /* r6 = marker */
    cmp     r3, #1
    beq     .Lread
    cmp     r3, #3
    beq     .Lerase
    cmp     r3, #4
    beq     .Lwrite
    cmp     r3, #5
    beq     .Lsum

.Lforward:                              /* a genuine request */
    ldr     r5, .LSTOCK
    adds    r0, r7, #0
    blx     r5
    pop     {r4, r5, r6, r7, pc}

.Lread:                                 /* raw flash read(A, marker, count<=20) */
    ldr     r0, [r4, #8]
    adds    r1, r6, #0
    ldr     r2, [r4, #12]
    ldr     r5, .LREAD
    blx     r5
    pop     {r4, r5, r6, r7, pc}

.Lerase:                                /* raw erase(A, 4096) = read + 0x44 */
    ldr     r0, [r4, #8]
    movs    r1, #0x10
    lsls    r1, r1, #8
    ldr     r5, .LREAD
    adds    r5, #0x44
    blx     r5
    b       .Lstore

.Lwrite:                                /* raw write(A, value+17, len) = read + 0x22 */
    ldr     r0, [r4, #8]
    movs    r1, #16
    adds    r1, r4, r1
    ldr     r2, [r4, #12]
    ldr     r5, .LREAD
    adds    r5, #0x22
    blx     r5
    b       .Lstore

#ifdef MEMREAD
/* Build with -DMEMREAD: command 5 becomes a plain memory copy of
 * count bytes (at most 20) from A into the marker, for RAM and
 * peripheral registers, which the raw flash reader does not read.
 * build_stub.py --memread builds this variant. */
.Lsum:                                  /* copy count bytes from A into the marker */
    ldr     r0, [r4, #8]               /* A */
    ldr     r2, [r4, #12]              /* count */
    adds    r1, r6, #0
    cmp     r2, #0                     /* a zero count must not wrap around */
    beq     .Lsumdone
.Lsumloop:
    ldrb    r3, [r0]
    adds    r0, #1
    strb    r3, [r1]
    adds    r1, #1
    subs    r2, #1
    bne     .Lsumloop
.Lsumdone:
    pop     {r4, r5, r6, r7, pc}
#else
.Lsum:                                  /* raw read(A, scratch, 0x600); sum -> r0 */
    ldr     r0, [r4, #8]               /* A */
    movs    r2, #6
    lsls    r2, r2, #8                 /* 0x600 */
    subs    r1, r5, r2                 /* scratch = P + 0x100 */
    ldr     r3, .LREAD
    blx     r3
    movs    r2, #6                     /* the call clobbers r2: rebuild 0x600 */
    lsls    r2, r2, #8
    subs    r1, r5, r2                 /* scratch again */
    movs    r0, #0                     /* sum */
.Lsumloop:
    ldrb    r3, [r1]
    adds    r1, #1
    adds    r0, r3
    subs    r2, #1
    bne     .Lsumloop
    /* fall through */
#endif /* MEMREAD */

.Lstore:                                /* marker[4:8] := result */
    str     r0, [r6, #4]
    pop     {r4, r5, r6, r7, pc}

    .align  2
.LMARK:      .word   MARK
.LREAD:      .word   READ
.LSTOCK:     .word   STOCK
            .global _stage2_end
_stage2_end:
