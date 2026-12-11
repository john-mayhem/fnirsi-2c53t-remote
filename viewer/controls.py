"""Step 6a: the scope's settings from the PC (needs patch 7, the CONTROL request).

A strip of buttons under the trace, and keys. Every change goes to the unit as a target value;
the unit reaches it with its own key handlers and the strip shows what the unit reports back,
so the strip never shows a setting the unit does not have. While a change is on its way,
further presses step from the value asked for, so holding a key does not lose steps.
"""

from __future__ import annotations

import time

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton

import scopeview as sv
from link_worker import fnlink

OP = {name: op for name, (op, _) in fnlink.CONTROL_OPS.items()}
POS_STEP = 5                 # position / trigger level per press: 0.2 division (25 counts per division)
MSG_S = 4.0                  # how long a refusal stays shown

BTN = ("QPushButton{background:#1b1b1b; color:%s; border:1px solid #333; border-radius:6px; padding:4px 12px;}"
       "QPushButton:hover{background:#262626;} QPushButton:pressed{background:#333;}"
       "QPushButton:disabled{color:#444; border-color:#222;}")


def _s8(b: int) -> int:
    return b - 256 if b > 127 else b


class ControlStrip(QFrame):
    request = Signal(int, int)          # op, argument: to the link thread

    def __init__(self, colours):
        super().__init__()
        self.colours = colours
        self.raw = None                 # stock's state bytes 0x00..0x2F as last reported
        self.want = {}                  # op -> value asked for and not yet confirmed
        self.available = False
        self.setStyleSheet("QFrame{background:#0d0d0d;} QLabel{color:#cfcfcf;}")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 6, 10, 6)
        lay.setSpacing(6)
        self.buttons = []

        self.run = self._button("RUN", "#7ee07e", lambda: self.set("run", 0 if self._run() else 1), "Space")
        lay.addWidget(self.run)
        lay.addSpacing(18)

        lay.addWidget(self._label("Time"))
        lay.addWidget(self._button("◀", "#ddd", lambda: self.step("timebase", -1, 0, 28), "Left"))
        self.time = self._value(110)
        lay.addWidget(self.time)
        lay.addWidget(self._button("▶", "#ddd", lambda: self.step("timebase", 1, 0, 28), "Right"))
        lay.addSpacing(18)

        self.ch = []
        for ch, c in enumerate(colours):
            n = ch + 1
            w = {}
            w["on"] = self._button("CH%d" % n, c, (lambda k: lambda: self.toggle_channel(k))(ch), str(n))
            lay.addWidget(w["on"])
            lay.addWidget(self._button("−", c, (lambda k: lambda: self.step("vdiv%d" % k, -1, 0, 9))(n),
                                       "Down" if ch == 0 else "Shift+Down"))
            w["vdiv"] = self._value(110, c)
            lay.addWidget(w["vdiv"])
            lay.addWidget(self._button("+", c, (lambda k: lambda: self.step("vdiv%d" % k, 1, 0, 9))(n),
                                       "Up" if ch == 0 else "Shift+Up"))
            lay.addWidget(self._button("▼", c, (lambda k: lambda: self.step("pos%d" % k, -POS_STEP, -100, 100))(n),
                                       "Ctrl+Down" if ch == 0 else "Ctrl+Shift+Down"))
            lay.addWidget(self._button("▲", c, (lambda k: lambda: self.step("pos%d" % k, POS_STEP, -100, 100))(n),
                                       "Ctrl+Up" if ch == 0 else "Ctrl+Shift+Up"))
            w["coupling"] = self._button("DC", c, (lambda k: lambda: self.flip("coupling%d" % k, k - 1))(n))
            lay.addWidget(w["coupling"])
            w["probe"] = self._button("×1", c, (lambda k: lambda: self.flip("probe%d" % k, 5 + k))(n))
            lay.addWidget(w["probe"])
            lay.addSpacing(18)
            self.ch.append(w)

        lay.addWidget(self._label("Trigger"))
        self.tmode = self._button("Auto", "#3fd16a", self.cycle_mode, "T")
        lay.addWidget(self.tmode)
        self.tsrc = self._button("CH1", "#3fd16a", self.flip_source, "S")
        lay.addWidget(self.tsrc)
        self.tedge = self._button("↑", "#3fd16a", lambda: self.flip("trigedge", 0x18), "E")
        lay.addWidget(self.tedge)
        lay.addWidget(self._button("▼", "#3fd16a", lambda: self.step("triglevel", -POS_STEP, -100, 100), "PgDown"))
        lay.addWidget(self._button("▲", "#3fd16a", lambda: self.step("triglevel", POS_STEP, -100, 100), "PgUp"))
        lay.addSpacing(18)
        self.msg = QLabel("")
        self.msg.setFont(QFont("Segoe UI", 13))
        self.msg.setStyleSheet("color:#f0a040;")
        lay.addWidget(self.msg, 1)
        self.msg_until = 0.0
        self.msg_timer = QTimer(self)
        self.msg_timer.timeout.connect(self._msg_expire)
        self.msg_timer.start(500)
        self.set_available(False, "")

    # ---- widgets -------------------------------------------------------------------------------
    def _button(self, text, colour, fn, key=None):
        b = QPushButton(text)
        b.setFont(QFont("Segoe UI", 14, QFont.Bold))
        b.setStyleSheet(BTN % colour)
        b.setFocusPolicy(Qt.NoFocus)                 # keys belong to the window, not to a button
        b.clicked.connect(fn)
        if key:
            b.setToolTip("key: %s" % key)
        self.buttons.append(b)
        return b

    @staticmethod
    def _label(text):
        l = QLabel(text)
        l.setFont(QFont("Segoe UI", 13))
        l.setStyleSheet("color:#8a8a8a;")
        return l

    @staticmethod
    def _value(width, colour="#e6e6e6"):
        l = QLabel("—")
        l.setFont(QFont("Consolas", 16, QFont.Bold))
        l.setStyleSheet("color:%s;" % colour)
        l.setAlignment(Qt.AlignCenter)
        l.setFixedWidth(width)
        return l

    # ---- what the unit reports ---------------------------------------------------------------
    def set_available(self, on: bool, why: str) -> None:
        self.available = on
        for b in self.buttons:
            b.setEnabled(on)
        if not on:
            self.want.clear()
            if why:
                self.show_msg(why, forever=True)
        elif self.msg_until == float("inf"):
            self.show_msg("")

    def show_state(self, raw: bytes) -> None:
        """Stock's state bytes 0x00..0x2F, from a record header or a CONTROL response."""
        self.raw = bytes(raw[:48])
        r = self.raw
        running = r[0x2E] == 1
        self.run.setText("RUN" if running else "STOP")
        self.run.setStyleSheet(BTN % ("#7ee07e" if running else "#ff5050"))
        t = fnlink.seconds_per_div(r[0x2D])
        self.time.setText(sv.eng(t, "s") if t else "?")
        for ch, w in enumerate(self.ch):
            on = bool(r[0x14] & (1 << ch))
            probe = 10 if r[6 + ch] == 1 else 1
            v = fnlink.volts_per_div(r[2 + ch])
            w["on"].setStyleSheet(BTN % (self.colours[ch] if on else "#555"))
            w["vdiv"].setText(sv.eng(v * probe, "V") if v else "?")
            w["coupling"].setText({0: "AC", 1: "DC"}.get(r[ch], "?"))
            w["probe"].setText("×%d" % probe)
        self.tmode.setText({0: "Normal", 1: "Auto", 2: "Single"}.get(r[0x17], "?"))
        self.tsrc.setText({0: "CH1", 1: "CH2"}.get(r[0x16], "?"))
        self.tedge.setText({0: "↑", 1: "↓"}.get(r[0x18], "?"))

    def on_result(self, res) -> None:
        """A command finished (or was refused) in the link thread."""
        op, arg = res["op"], res["arg"]
        if self.want.get(op) == arg:
            del self.want[op]
        if res["error"]:
            self.want.pop(op, None)
            self.show_msg(res["error"])
        if res.get("state") is not None:
            self.show_state(res["state"])

    # ---- the current value of a setting --------------------------------------------------------
    def _run(self) -> bool:
        return bool(self.raw and self.raw[0x2E] == 1)

    def _current(self, name: str):
        r = self.raw
        if r is None:
            return None
        if name == "timebase":
            return r[0x2D]
        if name.startswith("vdiv"):
            return r[1 + int(name[-1])]
        if name.startswith("pos"):
            return _s8(r[3 + int(name[-1])])
        if name == "triglevel":
            return int.from_bytes(r[0x1C:0x1E], "little", signed=True)
        return None

    # ---- actions ---------------------------------------------------------------------------------
    def set(self, name: str, value: int) -> None:
        if not self.available:
            return
        op = OP[name]
        self.want[op] = value
        self.request.emit(op, value)

    def step(self, name: str, delta: int, lo: int, hi: int) -> None:
        base = self.want.get(OP[name], self._current(name))
        if base is None:
            return
        target = max(lo, min(hi, base + delta))
        if target != base:
            self.set(name, target)

    def flip(self, name: str, offset: int) -> None:
        if self.raw is not None:
            self.set(name, 0 if self.want.get(OP[name], self.raw[offset]) else 1)

    def toggle_channel(self, ch: int) -> None:
        if self.raw is None:
            return
        mask = self.want.get(OP["channels"], self.raw[0x14]) ^ (1 << ch)
        if mask:                                    # the unit keeps at least one channel on
            self.set("channels", mask)

    def cycle_mode(self) -> None:
        if self.raw is not None:
            # Auto -> Normal -> Single -> Auto
            nxt = {1: 0, 0: 2, 2: 1}
            self.set("trigmode", nxt.get(self.want.get(OP["trigmode"], self.raw[0x17]), 1))

    def flip_source(self, *_):
        if self.raw is None:
            return
        src = 1 - self.want.get(OP["trigsource"], self.raw[0x16])
        if self.raw[0x14] & (1 << src):
            self.set("trigsource", src)
        else:
            self.show_msg("CH%d is off: switch it on to trigger on it" % (src + 1))

    # ---- keys (called by the window) -------------------------------------------------------------
    def key(self, key: int, mods) -> bool:
        shift = bool(mods & Qt.ShiftModifier)
        ctrl = bool(mods & Qt.ControlModifier)
        n = 2 if shift else 1
        if key == Qt.Key_Space:
            self.set("run", 0 if self._run() else 1)
        elif key == Qt.Key_Left:
            self.step("timebase", -1, 0, 28)
        elif key == Qt.Key_Right:
            self.step("timebase", 1, 0, 28)
        elif key in (Qt.Key_Up, Qt.Key_Down):
            d = 1 if key == Qt.Key_Up else -1
            if ctrl:
                self.step("pos%d" % n, d * POS_STEP, -100, 100)
            else:
                self.step("vdiv%d" % n, d, 0, 9)
        elif key in (Qt.Key_PageUp, Qt.Key_PageDown):
            self.step("triglevel", POS_STEP if key == Qt.Key_PageUp else -POS_STEP, -100, 100)
        elif key in (Qt.Key_1, Qt.Key_2):
            self.toggle_channel(0 if key == Qt.Key_1 else 1)
        elif key == Qt.Key_T:
            self.cycle_mode()
        elif key == Qt.Key_S:
            self.flip_source()
        elif key == Qt.Key_E:
            self.flip("trigedge", 0x18)
        else:
            return False
        return True

    # ---- messages --------------------------------------------------------------------------------
    def show_msg(self, text: str, forever: bool = False) -> None:
        self.msg.setText(text)
        self.msg_until = float("inf") if forever else time.monotonic() + MSG_S

    def _msg_expire(self) -> None:
        if self.msg.text() and time.monotonic() > self.msg_until:
            self.msg.setText("")
