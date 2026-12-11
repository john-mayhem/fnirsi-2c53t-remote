"""Step 3: the side panel. The unit's own measurements per channel in large type, and the generator.

The numbers come from the link's status stream: stock's own measurement words (decoded by
fnlink.decode_scope_measurements, checked against the unit's screen by the patch's author), so
they are exactly what the unit would show with PRM on, all of them at once.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QFrame, QGridLayout, QLabel, QVBoxLayout, QWidget

import scopeview as sv
from link_worker import fnlink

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
            self.values[key] = (v, unit)
            row += 1

    def show_measurements(self, m: dict) -> None:
        for key, (label, unit) in self.values.items():
            label.setText(_fmt(key, unit, m))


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
