/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * Hook 3 (patch 7, --controls) is the key task of stock V1.2.0, right after xQueueReceive has
 * returned a key in the byte at [sp, #7]:
 *     08040054: 2801        cmp   r0, #1
 *     08040056: d1f7        bne   0x08040048          (nothing received: wait again)
 *     08040058: f897 0e10   ldrb.w r0, [r7, #0xe10]   <- replaced by `b.w link_stub_key; nop; nop`
 *     0804005c: f000 01fe   and.w  r1, r0, #0xfe
 *     08040060: 2902        cmp   r1, #2              <- a stock key resumes here
 *     ...
 *     08040038: f897 0f62   ldrb.w r0, [r7, #0xf62]   <- a token resumes here, as after any key:
 *     0804003c: 2800        cmp   r0, #0                 the backlight's level is written back to
 *     0804003e: bf18        it ne                        its PWM (r9 = 0x40015434), waking a
 *     08040040: f8c9 0000   strne.w r0, [r9]             dimmed screen, and the idle count at
 *     08040044: f8a7 5f6c   strh.w r5, [r7, #0xf6c]      0xF6C is cleared
 *     08040048: ...         xQueueReceive(next key)
 * Nothing branches into 0x0804005A..0x0804005F. The task never returns, so lr is dead; r4-r11
 * are callee-saved in link_control_key. Stock's keys are 1..20 (its table at 0x08046548 has
 * twenty entries and is indexed unchecked), so a byte >= 0x80 can only be the link's token.
 */
    .syntax unified
    .cpu cortex-m4
    .thumb

    .section .text.stubs, "ax", %progbits

    .global link_stub_key
    .thumb_func
link_stub_key:
    ldrb.w  r0, [sp, #7]
    cmp     r0, #0x80
    bhs     1f
    ldrb.w  r0, [r7, #0xe10]
    and.w   r1, r0, #0xfe
    ldr     r12, =0x08040061        /* cmp r1, #2 (Thumb) */
    bx      r12
1:
    bl      link_control_key
    ldr     r12, =0x08040039        /* ldrb.w r0, [r7, #0xf62] (Thumb) */
    bx      r12

    .pool
