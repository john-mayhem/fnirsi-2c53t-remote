/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * Optional stub (build_link_image.py --generator-1hz): the generator at 1 Hz.
 *
 * Stock programs TMR7 for the generator's frequency at 0x08029D40. Near its end:
 *     08029da6: vdiv.f32 s0, s0, s16        s0 = clock / (200 x hertz, or 2000 x hertz under 20 Hz)
 *     08029daa: vmov.f32 s2, #-1.0
 *     08029dae: mov.w   r0, #1
 *     08029db2: it lo ; movs r0, #0x13      the period register: 1, or 19 under 20 Hz
 *     08029db6: str     r0, [r4, #0x2c]     <- these two are replaced by `b.w link_stub_gen1hz ; nop`
 *     08029db8: vadd.f32 s0, s0, s2
 *     08029dbc: vcvt.u32.f32 s0, s0         <- execution resumes here
 *     08029dc0: vstr    s0, [r4, #0x28]     the divider register, which keeps 16 bits
 * At 1 Hz, with the clock at 240 MHz, s0 is 120000 and the register keeps 54463 of the 119999
 * stored: 100 updates a second were wanted and 220 come, 2.2 Hz. Every other whole frequency
 * up to 50000 Hz gives 60000 or less.
 *
 * The stub halves s0 and doubles the period (r0 + 1) while s0 is over 65536, then does what
 * the two displaced instructions did. For any s0 that fits it changes nothing. It uses s1
 * and s3, which the routine does not use after this point (it converts s0, stores it and
 * returns), and the flags, which it has finished with.
 */
    .syntax unified
    .cpu cortex-m4
    .fpu fpv4-sp-d16
    .thumb

    .section .text.gen, "ax", %progbits

    .global link_stub_gen1hz
    .thumb_func
link_stub_gen1hz:
    vldr    s1, gen1hz_limit
    vmov.f32 s3, #0.5
1:  vcmp.f32 s0, s1
    vmrs    APSR_nzcv, fpscr
    ble     2f
    vmul.f32 s0, s0, s3
    adds    r0, #1
    lsls    r0, r0, #1
    subs    r0, #1
    b       1b
2:  str     r0, [r4, #0x2c]
    vadd.f32 s0, s0, s2
    ldr     r12, =0x08029DBD        /* vcvt.u32.f32 s0, s0 (Thumb) */
    bx      r12

    .balign 4
gen1hz_limit:
    .float  65536.0

    .pool
