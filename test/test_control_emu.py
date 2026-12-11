#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Emulated test of the CONTROL request (patch 7) on a real unit's SRAM.

    python test/test_control_emu.py --image IMAGE.bin --ram SRAM_DUMP.bin

SRAM_DUMP.bin is 0x38000 bytes read from a unit in scope mode (fnlink.Link.read(0x20000000,
0x38000)); the link's own block is cleared first, as at power-on. For every op and a spread
of values it runs the real path: the request through stock's USB interrupt, link_tick()
posting the token (xQueueGenericSendFromISR recorded), then the key task from the hooked
0x08040058 with that token, through stock's own key handlers, until it is back at
0x08040038. It checks the value stock ends up with, what is put back, the key task's stack
depth, and that nothing touches the flash controller or USB from the key task.
"""

from __future__ import annotations

import argparse
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_WRITE  # noqa: E402
from unicorn.arm_const import UC_ARM_REG_SP, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2  # noqa: E402
from unicorn import arm_const  # noqa: E402
import usbemu  # noqa: E402
from usbemu import UsbEmu, Nak, SYSTEM_MODE  # noqa: E402

GS = 0x200000F8
LINK_RAM = 0x20037000
KEY_QUEUE_HANDLE = 0x20002D70
SEND = 0x08041CF0
SEND_ISR = 0x08041F08
RECEIVE = 0x080421D8
DELAY = 0x08041390
HOOK = 0x08040058
TOKEN_BACK = 0x08040038
KEY_BACK = 0x08040060
KEY_STACK_TOP = 0x20036000          # a stand-in task stack, below the harness's own
KEY_STACK_BYTES = 0x300             # what the patched image gives the key task
CMD_CONTROL = 0x05
EVENTS = (0x90, 0xA0, 0xA1, 0xB0)

results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond)))
    print("%s  %s%s" % ("ok  " if cond else "FAIL", name, (" -- " + str(detail)) if detail and not cond else ""))


def request(e, cmd, seq=0, length=0, addr=0):
    rq = bytes([cmd, seq, length, 0]) + struct.pack("<i", addr) + bytes(56)
    e.host_out(1, rq)
    for _ in range(100):
        try:
            rs = e.host_in(1)
        except Nak:
            e.sof()
            continue
        if rs[0] not in EVENTS:
            return rs
    raise RuntimeError("no response")


class Rig:
    def __init__(self, image, ram):
        ram = bytearray(ram)
        ram[LINK_RAM - 0x20000000:0x38000 - 0x20] = bytes(0x38000 - 0x20 - (LINK_RAM - 0x20000000))
        self.e = e = UsbEmu(image, bytes(ram))
        e.stock_usb_init()
        self.posted = []           # (queue handle, byte) through xQueueGenericSendFromISR
        self.sent = []             # (queue handle, byte) through xQueueGenericSend
        self.periph = []           # peripheral writes while the key task runs
        self.in_key = False
        self.min_sp = KEY_STACK_TOP
        self.steps = 0

        def send_isr(em):
            mu = em.mu
            self.posted.append((mu.reg_read(UC_ARM_REG_R0), em.r8(mu.reg_read(UC_ARM_REG_R1))))
            woken = mu.reg_read(UC_ARM_REG_R2)
            if woken:
                em.w32(woken, 0)
            return 1

        def send(em):
            mu = em.mu
            item = mu.reg_read(UC_ARM_REG_R1)
            self.sent.append((mu.reg_read(UC_ARM_REG_R0), em.r8(item) if item else None))
            return 1

        e.stub(SEND_ISR, send_isr)
        e.stub(SEND, send)
        e.stub(RECEIVE, lambda em: 0)
        e.stub(DELAY, lambda em: None)

        def code(mu, addr, size, _):
            if self.in_key:
                self.steps += 1
                sp = mu.reg_read(UC_ARM_REG_SP)
                if sp < self.min_sp:
                    self.min_sp = sp
        e.mu.hook_add(UC_HOOK_CODE, code)

        def wr(mu, access, addr, size, value, _):
            if self.in_key:
                self.periph.append((addr, size, value, mu.reg_read(UC_ARM_REG_PC)))
        e.mu.hook_add(UC_HOOK_MEM_WRITE, wr, begin=0x40000000, end=0x4002FFFF)

        if e.r8(SYSTEM_MODE) != 2:
            raise RuntimeError("the dump is not in scope mode (%d)" % e.r8(SYSTEM_MODE))
        e.tick(1005)
        if not e.connected():
            raise RuntimeError("link did not connect")
        e.enumerate()
        self.base_ram = bytes(e.mu.mem_read(0x20000000, 0x36000))
        self.base_regs = dict(e.regs)

    def reset(self):
        e = self.e
        e.mu.mem_write(0x20000000, self.base_ram)
        e.regs.clear()
        e.regs.update(self.base_regs)
        self.posted.clear()
        self.sent.clear()
        self.periph.clear()
        self.min_sp = KEY_STACK_TOP
        self.steps = 0

    def gs(self, off, n=1):
        return bytes(self.e.mu.mem_read(GS + off, n))

    def run_key(self, key):
        """Like key_task, stopping at either way back into stock."""
        e, mu = self.e, self.e.mu
        stops = {TOKEN_BACK, KEY_BACK}

        def stopper(mu, addr, size, _):
            if addr in stops:
                mu.emu_stop()
        h = mu.hook_add(UC_HOOK_CODE, stopper)
        sp = KEY_STACK_TOP - 8
        e.w8(sp + 7, key)
        regs = {"r4": sp + 7, "r5": 0, "r6": KEY_QUEUE_HANDLE, "r7": GS, "r8": 0x08046548, "r9": 0x40015434}
        for name, v in regs.items():
            mu.reg_write(getattr(arm_const, "UC_ARM_REG_" + name.upper()), v)
        mu.reg_write(UC_ARM_REG_SP, sp)
        self.in_key = True
        try:
            mu.emu_start(HOOK | 1, 0xFFFFFFFE, count=30_000_000)
        finally:
            self.in_key = False
            mu.hook_del(h)
        return mu.reg_read(UC_ARM_REG_PC), mu.reg_read(UC_ARM_REG_SP), mu.reg_read(UC_ARM_REG_R1)

    def command(self, op, arg):
        """CONTROL op/arg end to end. Returns (response to the request, token posted, where the
        key task came back, status response after)."""
        e = self.e
        rs = request(e, CMD_CONTROL, 0x41, op, arg)
        e.tick(1)
        token = self.posted[-1] if self.posted else None
        back = None
        if token is not None:
            back = self.run_key(token[1])
        st = request(e, CMD_CONTROL, 0x42, 0, 0)
        return rs, token, back, st


def s8(b):
    return b - 256 if b > 127 else b


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", required=True, type=Path)
    ap.add_argument("--ram", required=True, type=Path)
    ap.add_argument("-v", action="store_true")
    args = ap.parse_args()
    image = args.image.read_bytes()
    ram = args.ram.read_bytes()
    rig = Rig(image, ram)
    e = rig.e
    base = rig.gs(0, 0x38)
    print("dump: mode %d, channels %d, vdiv %d/%d, pos %d/%d, timebase %d, run %d, trig mode %d src %d edge %d level %d"
          % (e.r8(SYSTEM_MODE), base[0x14], base[2], base[3], s8(base[4]), s8(base[5]), base[0x2D], base[0x2E],
             base[0x17], base[0x16], base[0x18], struct.unpack_from("<h", base, 0x1C)[0]))

    # ---- protocol --------------------------------------------------------------------------
    rig.reset()
    info = request(e, 0x01)
    check("INFO: patch 7, feature bit 3", info[8 + 9] == 7 and info[44] & 0x08, info[:48].hex())
    st = request(e, CMD_CONTROL, 1, 0, 0)
    check("CONTROL 0: report only, idle", st[2] == 0 and st[9] == 0 and st[12] == 2 and st[16:64] == rig.gs(0, 48))
    rs = request(e, CMD_CONTROL, 2, 25, 0)
    check("CONTROL: op past the last refused", rs[2] == 2)
    rs = request(e, CMD_CONTROL, 3, 2, 5)
    check("CONTROL: accepted, id 1, stage POST", rs[2] == 0 and rs[8] == 1 and rs[9] == 1, rs[:16].hex())
    rs2 = request(e, CMD_CONTROL, 4, 2, 6)
    check("CONTROL: a second one while the first is pending is BUSY", rs2[2] == 4)
    e.tick(1)
    check("tick: one token 0x81 into the key queue", rig.posted == [(e.r32(KEY_QUEUE_HANDLE), 0x81)], rig.posted)
    e.tick(1)
    check("tick: posted once", len(rig.posted) == 1)
    st = request(e, CMD_CONTROL, 5, 0, 0)
    check("stage QUEUED", st[9] == 2)
    e.tick(2001)
    st = request(e, CMD_CONTROL, 6, 0, 0)
    check("not taken for 2 s: TIMEOUT, idle", st[9] == 0 and st[10] == 1 and st[11] == 4, st[:16].hex())
    before = rig.gs(0, 0x1000)
    pc, sp, _ = rig.run_key(0x81)
    check("a late token is dropped: back at 0x08040038, state untouched",
          pc == TOKEN_BACK and rig.gs(0, 0x1000) == before and sp == KEY_STACK_TOP - 8)
    pc, sp, r1 = rig.run_key(5)
    check("a stock key (5) takes stock's path: 0x08040060 with r1 = state[0xE10] & 0xFE",
          pc == KEY_BACK and sp == KEY_STACK_TOP - 8 and r1 == (e.r8(GS + 0xE10) & 0xFE) and rig.gs(0, 0x1000) == before)

    # ---- every op ---------------------------------------------------------------------------
    cases = []
    cases += [("RUN", 1, v, lambda g: g[0x2E]) for v in (0, 1)]
    cases += [("TIMEBASE", 2, v, lambda g: g[0x2D]) for v in range(29)]
    for ch in (0, 1):
        cases += [("VDIV%d" % (ch + 1), 3 + ch, v, (lambda c: lambda g: g[2 + c])(ch)) for v in range(10)]
        cases += [("POS%d" % (ch + 1), 5 + ch, v, (lambda c: lambda g: s8(g[4 + c]))(ch))
                  for v in (-100, -99, -50, -1, 0, 1, 37, 99, 100)]
        cases += [("COUPLING%d" % (ch + 1), 7 + ch, v, (lambda c: lambda g: g[c])(ch)) for v in (0, 1)]
        cases += [("PROBE%d" % (ch + 1), 9 + ch, v, (lambda c: lambda g: g[6 + c])(ch)) for v in (0, 1)]
    cases += [("CHANNELS", 11, v, lambda g: g[0x14]) for v in (1, 2, 3)]
    cases += [("TRIG_MODE", 12, v, lambda g: g[0x17]) for v in (0, 1, 2)]
    cases += [("TRIG_SOURCE", 13, v, lambda g: g[0x16]) for v in (0, 1)]
    cases += [("TRIG_EDGE", 14, v, lambda g: g[0x18]) for v in (0, 1)]
    cases += [("TRIG_LEVEL", 15, v, lambda g: struct.unpack_from("<h", g, 0x1C)[0])
              for v in (-100, -60, -1, 0, 1, 25, 100)]

    deepest = 0
    by_op = {}
    for name, op, v, get in cases:
        rig.reset()
        keep = rig.gs(0xF68, 4) + rig.gs(0x354, 2)
        try:
            rs, token, back, st = rig.command(op, v)
        except Exception as exc:  # noqa: BLE001
            check("%s %d: runs" % (name, v), False, exc)
            continue
        g = rig.gs(0, 0x38)
        got = get(g)
        depth = KEY_STACK_TOP - rig.min_sp
        deepest = max(deepest, depth)
        flash = [w for w in rig.periph if 0x40022000 <= w[0] < 0x40022400]
        usb = [w for w in rig.periph if 0x40005C00 <= w[0] < 0x40006400]
        ok = (rs[2] == 0 and token is not None and back[0] == TOKEN_BACK and back[1] == KEY_STACK_TOP - 8
              and st[9] == 0 and st[10] == rs[8])
        err = st[11]
        now = rig.gs(0xF68, 4) + rig.gs(0x354, 2)
        restored = now == keep
        if not restored and name == "CHANNELS" and now[:4] + now[5:] == keep[:4] + keep[5:]:
            # stock itself moves the arrows to the channel left on (state[0x354] bit 7) when
            # the one they were on goes off: that change is stock's and stays
            restored = bool(g[0x14] & (1 << (now[4] >> 7)))
        redraw = any(q == e.r32(0x20002D6C) for q, _ in rig.sent)
        line = "%-11s %4d -> %4d  err %d  depth %3d  %6d instr  posts %s" % (
            name, v, got, err, depth, rig.steps,
            ",".join("%x:%s" % (q & 0xFFFF, b) for q, b in rig.sent[:6]) + ("..." if len(rig.sent) > 6 else ""))
        if args.v:
            print("      " + line)
        by_op.setdefault(name, []).append((v, got, err, ok, restored, flash, usb, depth, redraw))

    for name, rows in by_op.items():
        reached = [(v, got, err) for v, got, err, *_ in rows if got != v or err != 0]
        check("%-11s every value reached, error 0" % name, not reached, reached[:6])
        check("%-11s request, token, key task back at 0x08040038, done" % name, all(r[3] for r in rows))
        check("%-11s mode, panel cursor and arrows put back" % name, all(r[4] for r in rows))
        check("%-11s no flash controller or USB write from the key task" % name, all(not r[5] and not r[6] for r in rows))
        check("%-11s screen redraw requested" % name, all(r[8] for r in rows))
    check("key task stack: deepest %d of %d bytes" % (deepest + 8, KEY_STACK_BYTES), deepest + 8 < KEY_STACK_BYTES - 128)

    # ---- modes, multimeter, generator (ops 16..24) ----------------------------------------------
    MODE = 0x20001060

    def run(op, v):
        """One command on the current emulated state; returns (error, page-1 report, clean)."""
        rig.periph.clear()
        rig.sent.clear()
        rig.min_sp = KEY_STACK_TOP
        rs, token, back, st = rig.command(op, v)
        p1 = request(e, CMD_CONTROL, 0x43, 0, 1)
        clean = (rs[2] == 0 and token is not None and back[0] == TOKEN_BACK and back[1] == KEY_STACK_TOP - 8
                 and not [w for w in rig.periph if 0x40022000 <= w[0] < 0x40022400 or 0x40005C00 <= w[0] < 0x40006400])
        return st[11], p1[16:30], clean, KEY_STACK_TOP - rig.min_sp

    if info[44] & 0x08 and request(e, CMD_CONTROL, 9, 0, 0)[13] >= 24:
        depth2 = 0
        # the generator, from the oscilloscope
        for op, name, values, get in (
                (20, "GEN_OUTPUT", (0, 1), lambda p: p[0]),
                (21, "GEN_WAVEFORM", (0, 1, 5, 12, 3), lambda p: p[1]),
                (22, "GEN_FREQUENCY", (1, 999, 12345, 50000, 1000), lambda p: struct.unpack_from("<I", p, 4)[0]),
                (23, "GEN_DUTY", (0, 25, 100, 50), lambda p: p[8]),
                (24, "GEN_AMPLITUDE", (0, 15, 30), lambda p: p[9])):
            rig.reset()
            bad = []
            for v in values:
                err, p, clean, d = run(op, v)
                depth2 = max(depth2, d)
                if err or get(p) != v or not clean:
                    bad.append((v, err, get(p), clean))
            check("%-13s set from the scope, read back, nothing in flash/USB" % name, not bad, bad)
        rig.reset()
        run(24, 30)
        hi = max(struct.unpack_from("<100H", bytes(e.mu.mem_read(0x20000F5A, 200))))
        run(24, 10)
        lo = max(struct.unpack_from("<100H", bytes(e.mu.mem_read(0x20000F5A, 200))))
        check("GEN_AMPLITUDE: stock rebuilt the table (peak %d at 3.0 V, %d at 1.0 V)" % (hi, lo), hi > 2 * lo > 0)
        for op, v in ((22, 0), (22, 50001), (23, 101), (24, 31), (21, 13)):
            rig.reset()
            err, *_ = run(op, v)
            check("generator op %d arg %d refused (BAD_ARG)" % (op, v), err == 1)

        # modes, the way the long-press keys do it
        rig.reset()
        steps = []
        for target in (1, 2, 3, 2, 3, 1, 3, 1, 2):
            err, p, clean, d = run(16, target)
            depth2 = max(depth2, d)
            steps.append((target, err, e.r8(MODE), clean))
            if target == 1:
                e.w8(0x20001024, 0)                 # the meter task, ready: stock clears this
        check("MODE: every switch between meter, scope and generator lands, no flash/USB",
              all(err == 0 and m == t and c for t, err, m, c in steps), steps)
        rig.reset()
        e.w8(MODE, 9)
        err, *_ = run(16, 2)
        check("MODE 2 from an open panel (mode 9): back to the scope", err == 0 and e.r8(MODE) == 2)

        # the multimeter
        rig.reset()
        run(16, 1)
        e.w8(0x20001024, 0)
        bad = []
        for v in (0, 1, 2, 3, 4, 5, 6, 7, 0, 7, 3):
            err, p, clean, d = run(17, v)
            depth2 = max(depth2, d)
            if err or p[10] != v or not clean:
                bad.append((v, err, p[10]))
        check("METER_FUNCTION: every entry reached, both ways round", not bad, bad)
        bad = []
        for entry in (1, 2, 6, 7):
            run(17, entry)
            for v in (2, 1, 2, 1):
                err, p, clean, d = run(18, v)
                if err or p[11] != v or not clean:
                    bad.append((entry, v, err, p[11]))
        check("METER_VARIANT: DC/AC and diode/continuity in entries 1, 2, 6, 7", not bad, bad)
        run(17, 3)
        err, *_ = run(18, 2)
        check("METER_VARIANT refused in resistance (no variant)", err == 2)
        bad = []
        for v in (1, 1, 0, 1, 0):
            err, p, clean, d = run(19, v)
            if err or p[12] != v or not clean:
                bad.append((v, err, p[12]))
        check("METER_HOLD on and off", not bad, bad)
        err, *_ = run(20, 1)
        check("generator op refused in the multimeter", err == 2)
        rig.reset()
        err, *_ = run(17, 3)
        check("meter op refused in the oscilloscope", err == 2)
        check("key task stack, ops 16..24: deepest %d of %d bytes" % (depth2 + 8, KEY_STACK_BYTES),
              depth2 + 8 < KEY_STACK_BYTES - 128)

    # ---- refusals ---------------------------------------------------------------------------
    for name, op, v in (("TIMEBASE", 2, 29), ("VDIV1", 3, 10), ("POS1", 5, 101), ("CHANNELS", 11, 0), ("TRIG_MODE", 12, 3)):
        rig.reset()
        before = rig.gs(0, 0x1000)
        rs, token, back, st = rig.command(op, v)
        check("%s %d refused (BAD_ARG), state untouched" % (name, v), st[11] == 1 and rig.gs(0, 0x1000) == before)
    rig.reset()
    e.w8(GS + 0xF68, 9)
    before = rig.gs(0, 0x1000)
    rs, token, back, st = rig.command(3, 5)
    check("panel open: NOT_SCOPE, state untouched", st[11] == 2 and rig.gs(0, 0x1000) == before)
    rig.reset()
    e.w8(GS + 0x2F, 1)
    before = rig.gs(0, 0x1000)
    rs, token, back, st = rig.command(3, 5)
    check("stock busy (state[0x2F]): BUSY, state untouched", st[11] == 3 and rig.gs(0, 0x1000) == before)

    # ---- the link stays up while a panel is open ----------------------------------------------
    rig.reset()
    e.w8(SYSTEM_MODE, 9)
    e.tick(5)
    check("mode 9: the link stays connected", e.connected())
    e.w8(SYSTEM_MODE, 4)
    e.tick(1)
    check("mode 4 (settings): the link hands USB back", not e.connected())

    bad = [n for n, ok in results if not ok]
    print("\n%d checks, %d failed" % (len(results), len(bad)))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
