"""Step 4: the multimeter and generator screens.

Meter: the reading as the unit's display has it (fnlink.decode_meter_event: digits from the
display frame, unit from its annunciators, checked against stock's own unit code), giant; the
function; HOLD (the unit's frozen value, with the live one under it); the frequency in AC V; the
MAX / MEAN / MIN boxes; and a trend of the last two minutes, which the unit itself does not have.
Generator: the settings, large.
"""

from __future__ import annotations

import collections
import time

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from link_worker import fnlink

TREND_S = 120

UNIT_TEXT = {"Ohm": "Ω", "degC": "°C"}
PREFIX_TEXT = {"u": "µ"}
STATS_UNIT_TEXT = {"mV": "mV", "V": "V", "nF": "nF", "degC": "°C", "uA": "µA"}


def millifarad_as_micro(text: str, prefix: str, unit: str) -> tuple:
    """The meter shows big capacitors in mF (3.300 mF); the owner reads them in uF (3300 uF).
    Same digits moved three places, nothing invented: '3.300' mF -> '3300' uF."""
    if unit != "F" or prefix != "m":
        return text, prefix
    t = text.strip()
    try:
        value = float(t)
    except ValueError:
        return text, prefix
    decimals = len(t.split(".")[1]) if "." in t else 0
    return "%.*f" % (max(0, decimals - 3), value * 1000), "u"


def unit_text(prefix: str, unit: str) -> str:
    return PREFIX_TEXT.get(prefix, prefix) + UNIT_TEXT.get(unit, unit)


def _label(text: str, size: int, colour: str, bold: bool = False, family: str = "Segoe UI") -> QLabel:
    l = QLabel(text)
    l.setFont(QFont(family, size, QFont.Bold if bold else QFont.Normal))
    l.setStyleSheet("color:%s;" % colour)
    return l


class MeterPage(QWidget):
    def __init__(self):
        super().__init__()
        self.setStyleSheet("background:#050505;")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(40, 30, 40, 20)
        lay.setSpacing(8)

        top = QHBoxLayout()
        self.function = _label("Multimeter", 28, "#9ad0ff", True)
        self.hold = _label("", 28, "#ff9040", True)
        self.beep = _label("", 28, "#7ee07e", True)
        top.addWidget(self.function)
        top.addStretch(1)
        top.addWidget(self.beep)
        top.addSpacing(30)
        top.addWidget(self.hold)
        lay.addLayout(top)

        self.reading = _label("—", 170, "#ffffff", True, "Consolas")
        self.reading.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.reading, 3)
        self.sub = _label("", 30, "#a0a0a0", False, "Consolas")
        self.sub.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.sub)

        stats = QHBoxLayout()
        self.stats = {}
        for name in ("MAX", "MEAN", "MIN"):
            box = QVBoxLayout()
            box.addWidget(_label(name, 14, "#808080"), 0, Qt.AlignHCenter)
            v = _label("—", 34, "#e0e0e0", False, "Consolas")
            box.addWidget(v, 0, Qt.AlignHCenter)
            self.stats[name] = v
            stats.addLayout(box)
        lay.addLayout(stats)

        self.trend = pg.PlotWidget()
        self.trend.setMouseEnabled(x=False, y=False)
        self.trend.hideButtons()
        self.trend.showGrid(x=True, y=True, alpha=0.2)
        self.trend.setLabel("bottom", "seconds ago")
        self.trend.setXRange(-TREND_S, 0, padding=0)
        self.trend_curve = self.trend.plot(pen=pg.mkPen("#9ad0ff", width=2))
        lay.addWidget(self.trend, 2)
        self.history = collections.deque()     # (time, si value, unit key)
        self.state40 = b""

    def on_meter(self, ev) -> None:
        d, func = ev["d"], ev["func"]
        self.state40 = ev["state"]
        name = fnlink.METER_FUNCTIONS.get(func, "")
        measuring = fnlink.METER_MEASURING.get(ev["state"][6], "") if len(ev["state"]) > 6 else ""
        self.function.setText(measuring if measuring and measuring != "nothing yet" else (name or "Multimeter"))
        text, prefix = millifarad_as_micro(d["text"], d["prefix"], d["unit"])
        unit = unit_text(prefix, d["unit"]) if d["unit"] else ""
        live = (text.strip() or "—") + ("  " + unit if unit else "")
        colour = "#ffffff" if d["consistent"] else "#707070"      # grey while a range or function settles
        if d["hold"] and d["held"]:
            h = d["held"]
            htext, hprefix = millifarad_as_micro(h["text"], h["prefix"], h["unit"])
            self.reading.setText(htext + "  " + unit_text(hprefix, h["unit"]))
            self.hold.setText("HOLD")
            self.sub.setText("live: " + live)
        else:
            self.reading.setText(live)
            self.hold.setText("")
            self.sub.setText("%d Hz" % d["frequency_hz"] if d["frequency_hz"] is not None else "")
        self.reading.setStyleSheet("color:%s;" % colour)
        self.beep.setText("♪ BEEP" if d["continuity"] else "")

        now = time.monotonic()
        if d["consistent"] and d["si"] is not None:
            key = d["unit"]
            if self.history and self.history[-1][2] != key:
                self.history.clear()                  # another quantity: start the trend again
            self.history.append((now, d["si"], key))
        while self.history and now - self.history[0][0] > TREND_S:
            self.history.popleft()
        if self.history:
            t = np.array([h[0] - now for h in self.history])
            v = np.array([h[1] for h in self.history])
            self.trend_curve.setData(t, v)
            self.trend.setLabel("left", UNIT_TEXT.get(self.history[-1][2], self.history[-1][2]))
        else:
            self.trend_curve.setData([], [])

    def on_status(self, st) -> None:
        if st["kind"] != fnlink.STATUS_METER or len(self.state40) < 40:
            return
        state = self.state40[:40] + st["data"]       # status carries meter state bytes 40..55
        if len(state) < 53:
            return
        for name, value, decimals, code in fnlink.decode_meter_stats(state):
            unit = STATS_UNIT_TEXT.get(fnlink.STATS_UNITS.get(code, ""), "")
            self.stats[name].setText("—" if value is None else "%.*f %s" % (min(decimals, 6), value, unit))


class GeneratorPage(QWidget):
    def __init__(self):
        super().__init__()
        self.setStyleSheet("background:#050505;")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(40, 30, 40, 30)
        lay.addWidget(_label("Signal generator", 28, "#c0a0ff", True))
        lay.addStretch(1)
        self.wave = _label("—", 60, "#ffffff", True)
        self.wave.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.wave)
        self.freq = _label("—", 150, "#c0a0ff", True, "Consolas")
        self.freq.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.freq)
        self.rest = _label("", 40, "#b0b0b0", False, "Consolas")
        self.rest.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.rest)
        lay.addStretch(2)

    def on_status(self, st) -> None:
        if st["kind"] != fnlink.STATUS_GENERATOR:
            return
        g = fnlink.decode_generator(st["data"])
        from scopeview import eng
        self.wave.setText(g["waveform"] or "waveform %d" % g["waveform_index"])
        self.freq.setText(eng(g["frequency_hz"], "Hz", 6))
        self.rest.setText("duty %d %%     amplitude %.1f V" % (g["duty_percent"], g["amplitude_v"]))
