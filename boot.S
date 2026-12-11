/* --generator-off-at-start: the generator's output restored as off at power-on.
 *
 * Stock's start-up code takes the generator's settings out of one word of the settings page
 * and stores them byte by byte; the first store, strb.w r2, [sl, #0xe58] at 0x0802CE2C, is the
 * output's byte. The builder puts a branch to this stub in its place. The stub stores 0 where
 * that instruction stored the page's byte and goes back to the instruction after it, with
 * every register and the flags as they were: the return address goes through the stack, in
 * the place of a register that is pushed for it. The waveform, the frequency, the duty and
 * the amplitude are stored by stock's own instructions, which follow. */
    .syntax unified
    .cpu cortex-m4
    .thumb
    .section .text.boot, "ax", %progbits
    .global link_stub_gen_off
    .thumb_func
link_stub_gen_off:
    push    {r0, r1}                /* r1's place is taken by the return address below */
    mov.w   r0, #0                  /* not movs: the flags stay                        */
    strb.w  r0, [sl, #0xe58]        /* ms[0xE58], the output: off                      */
    ldr     r0, =0x0802CE31         /* strb.w r0, [sl, #0xe59] (Thumb)                 */
    str     r0, [sp, #4]
    pop     {r0, pc}
    .pool
