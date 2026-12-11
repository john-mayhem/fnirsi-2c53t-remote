"""Step 3: the side panel. The unit's own measurements per channel in large type, and the generator.

The voltages come from the link's status stream: stock's own measurement words (decoded by
fnlink.decode_scope_measurements, checked against the unit's screen by the patch's author).
Frequency, period, duty and width come from the record's raw samples instead (raw_timing):
on 2026-12-11 an ESP32's DAC (a staircase of 8-bit steps, no filter) played known signals, and
stock's own frequency was wrong on its sines and triangles at fast time bases (a 10 kHz sine
read 39 kHz, a 2 kHz triangle 2.6 kHz) while the raw samples gave 10002.6 and 1999.8 Hz. On
the scope's own smooth generator, stock's frequency was right from 1 to 50 kHz: what fools it
is a stepped signal, which the raw count's hysteresis ignores. With fewer than two whole
periods in the record the box falls back to stock's value, shown grey.
"""

from __future__ import annotations

import time

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QFrame, QGridLayout, QLabel, QVBoxLayout, QWidget

import scopeview as sv
from link_worker import fnlink

RAW_KEYS = ("frequency_hz", "period_s", "duty_positive_percent", "width_positive_s")
RAW_FRESH_S = 1.5          # a raw result older than this (no records: STOP, slow time base) is dropped


def raw_timing(sample_period: float, data: bytes):
    """Frequency, period, duty and width of a record (1024 samples after a filler byte) from its
    crossings of the middle level: armed below mid - hysteresis, counted above mid + hysteresis,
    and each crossing placed between the two samples around mid by linear interpolation.
    None without two whole periods."""
    s = data[1:]
    lo, hi = min(s), max(s)
    if hi - lo < 8:
        return None
    mid, hyst = (hi + lo) / 2.0, max(2.0, (hi - lo) / 8.0)

    def crossing(i: int, rising: bool) -> float:
        j = i
        while j > 0 and ((s[j - 1] >= mid) if rising else (s[j - 1] <= mid)):
            j -= 1
        if j == 0:
            return float(i)
        a, b = s[j - 1], s[j]
        return j - 1 + (mid - a) / (b - a) if b != a else float(j)

    rises, falls, state = [], [], None
    for i, v in enumerate(s):
        if v <= mid - hyst:
            if state == "high":
                falls.append(crossing(i, False))
            state = "low"
        elif v >= mid + hyst:
            if state == "low":
                rises.append(crossing(i, True))
            state = "high"
    if len(rises) < 3:
        return None
    period = (rises[-1] - rises[0]) / (len(rises) - 1) * sample_period
    highs = []
    for r, r_next in zip(rises, rises[1:]):
        f = [x for x in falls if r < x < r_next]
        if f:
            highs.append(f[0] - r)
    width = sum(highs) / len(highs) * sample_period if highs else 0.0
    return {"frequency_hz": 1.0 / period, "period_s": period,
            "duty_positive_percent": width / period * 100.0 if highs else 0.0, "width_positive_s": width}


# (key in decode_scope_measurements, label, unit, big?)
ROWS = (("frequency_hz", "Freq", "Hz", True),
        ("vpp", "Vpp", "V", True),
        ("duty_positive_percent", "Duty +", "%", False),
        ("period_s", "Period", "s", False),
        ("vmax", "Vmax", "V", False),
        ("vmin", "Vmin", "V", False),
        ("vrms", "Vrms", "V", False),
        ("avg", "Avg", "V", False),
        ("width_positive_s", "Width +", "s", False))


def _fmt(key: str, unit: str, m: dict) -> str:
    v = m[key]
    if unit == "%":
        return "%.1f %%" % v
    if key == "frequency_hz" and v == 0:
        return "—"
    if unit == "s" and v == 0:
        return "—"
    return sv.eng(v, unit, 4)


class ChannelBox(QFrame):
    def __init__(self, ch: int, colour: str):
        super().__init__()
        self.ch = ch
        self.setStyleSheet("QFrame{background:#101010; border-left:4px solid %s;}" % colour)
        lay = QGridLayout(self)
        lay.setContentsMargins(14, 10, 12, 10)
        lay.setHorizontalSpacing(14)
        lay.setVerticalSpacing(2)
        title = QLabel("CH%d" % (ch + 1))
        title.setFont(QFont("Segoe UI", 20, QFont.Bold))
        title.setStyleSheet("color:%s; border:none;" % colour)
        lay.addWidget(title, 0, 0, 1, 2)
        self.values = {}
        row = 1
        for key, label, unit, big in ROWS:
            l = QLabel(label)
            l.setFont(QFont("Segoe UI", 16 if big else 14))
            l.setStyleSheet("color:#8a8a8a; border:none;")
            v = QLabel("—")
            v.setFont(QFont("Consolas", 40 if big else 22, QFont.Bold if big else QFont.Normal))
            v.setStyleSheet("color:%s; border:none;" % (colour if big else "#e6e6e6"))
            v.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            lay.addWidget(l, row, 0, Qt.AlignLeft | Qt.AlignVCenter)
            lay.addWidget(v, row, 1)
            self.values[key] = (v, unit, colour if big else "#e6e6e6")
            row += 1
        self.raw, self.raw_at = None, 0.0

    def show_raw(self, timing) -> None:
        self.raw, self.raw_at = timing, time.monotonic()

    def show_measurements(self, m: dict) -> None:
        raw = self.raw if self.raw and time.monotonic() - self.raw_at < RAW_FRESH_S else None
        for key, (label, unit, colour) in self.values.items():
            from_raw = raw is not None and key in RAW_KEYS
            label.setText(_fmt(key, unit, raw if from_raw else m))
            grey = key in RAW_KEYS and not from_raw
            label.setStyleSheet("color:%s; border:none;" % ("#707070" if grey else colour))
            label.setToolTip("" if key not in RAW_KEYS else
                             "from the record's raw samples" if from_raw else
                             "the scope's own value (fewer than two periods in the record)")


class SidePanel(QWidget):
    def __init__(self, colours):
        super().__init__()
        self.setFixedWidth(540)
        self.setStyleSheet("background:#070707;")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(10)
        self.boxes = [ChannelBox(0, colours[0]), ChannelBox(1, colours[1])]
        for b in self.boxes:
            lay.addWidget(b)
        self.gen = QLabel("Generator: —")
        self.gen.setWordWrap(True)
        self.gen.setFont(QFont("Segoe UI", 15))
        self.gen.setStyleSheet("color:#b0b0b0; background:#101010; padding:10px; border-left:4px solid #888;")
        lay.addWidget(self.gen)
        lay.addStretch(1)

    def on_record(self, rec) -> None:
        """Timing from the raw samples of each record as it arrives."""
        s = fnlink.scope_settings(rec["state"])
        if s is not None and rec["channel"] in (0, 1):
            self.boxes[rec["channel"]].show_raw(raw_timing(s["sample_period"], rec["data"]))

    def on_status(self, st) -> None:
        kind, data = st["kind"], st["data"]
        if kind in (fnlink.STATUS_SCOPE_CH1, fnlink.STATUS_SCOPE_CH2):
            if len(data) >= 4 * fnlink.SCOPE_MEASURED_WORDS:
                self.boxes[kind - fnlink.STATUS_SCOPE_CH1].show_measurements(fnlink.decode_scope_measurements(data))
        elif kind == fnlink.STATUS_GENERATOR:
            g = fnlink.decode_generator(data)
            self.gen.setText("Generator\n%s  \u00b7  %s  \u00b7  %d %%  \u00b7  %.1f V"
                             % (g["waveform"] or "?", sv.eng(g["frequency_hz"], "Hz", 4), g["duty_percent"],
                                g["amplitude_v"]))

    def set_enabled(self, enabled) -> None:
        for b, on in zip(self.boxes, enabled):
            b.setVisible(on)
