"""--generator-1hz: the timer the generator's routine programs, with and without the fix.

Runs the GEN_FREQUENCY control (patch 7, op 22) on two images in the emulator and records the
writes to TMR7's divider (0x40001428) and period (0x4000142C). Without the fix the divider at
1 Hz is cut to 16 bits (the 2.2 Hz stock plays); with it, every other frequency must give the
same writes as stock's routine, and 1 Hz must give updates at 100 a second as the other
frequencies give 100 per period.

    python test/test_gen1hz_emu.py --plain IMAGE_WITHOUT --fixed IMAGE_WITH --ram SRAM_DUMP.bin
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_control_emu import Rig  # noqa: E402
from unicorn import UC_HOOK_CODE  # noqa: E402
from unicorn.arm_const import UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0  # noqa: E402

CLOCKS_GET = 0x08031430    # stock's crm_clocks_freq_get(&clocks), called by the routine for clocks.sclk


def real_clock(rig):
    """The emulator's RCC reads as reset (8 MHz); the unit runs at 240 MHz. The routine takes
    the first word of the clocks struct, so the call is answered with 240 MHz in every field."""
    def hook(mu, addr, size, _):
        mu.mem_write(mu.reg_read(UC_ARM_REG_R0), int(CLOCK).to_bytes(4, "little") * 5)
        mu.reg_write(UC_ARM_REG_PC, mu.reg_read(UC_ARM_REG_LR))
    rig.e.mu.hook_add(UC_HOOK_CODE, hook, begin=CLOCKS_GET, end=CLOCKS_GET)
    return rig

TMR7_DIV, TMR7_PERIOD = 0x40001428, 0x4000142C
CLOCK = 240e6
FREQS = (1, 2, 3, 5, 10, 19, 20, 21, 50, 100, 440, 1000, 9999, 25000, 50000)


def timer_writes(rig, hz):
    rig.reset()
    rig.e.w8(0x20000F50, 1)                       # output on: stock programs the timer then
    rig.command(22, hz)
    w = {a: v for a, size, v, pc in rig.periph if a in (TMR7_DIV, TMR7_PERIOD)}
    return w.get(TMR7_DIV), w.get(TMR7_PERIOD)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--plain", required=True, type=Path)
    ap.add_argument("--fixed", required=True, type=Path)
    ap.add_argument("--ram", required=True, type=Path)
    a = ap.parse_args()
    plain, fixed = real_clock(Rig(a.plain.read_bytes(), a.ram.read_bytes())), real_clock(Rig(a.fixed.read_bytes(), a.ram.read_bytes()))
    fails = 0
    for hz in FREQS:
        p, f = timer_writes(plain, hz), timer_writes(fixed, hz)
        rate = CLOCK / ((f[0] + 1) * (f[1] + 1)) if None not in f else 0
        if hz == 1:
            ok = f != p and f[0] <= 0xFFFF and abs(rate - 100 * hz) / (100 * hz) < 0.001
        else:
            ok = f == p
        fails += not ok
        print("%-4s %6d Hz  stock div %s period %s | fixed div %s period %s  -> %.4f updates/s per Hz" % (
            "ok" if ok else "FAIL", hz, p[0], p[1], f[0], f[1], rate / hz if rate else 0))
    print("\n%d frequencies, %d failed" % (len(FREQS), fails))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
