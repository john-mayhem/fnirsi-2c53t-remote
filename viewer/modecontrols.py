"""Step 6b: switching modes, the multimeter's keys and the generator's settings from the PC
(needs ops 16..24 of patch 7's CONTROL request).

What every widget shows comes from the unit: the meter's state bytes in its events, the
generator's settings in the status stream or a CONTROL report. A click only asks.
"""

from __future__ import annotations

from PySide6.QtCore import QLocale, Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QDoubleSpinBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton,
                               QSpinBox)

from link_worker import fnlink

OP = {name: op for name, (op, _) in fnlink.CONTROL_OPS.items()}
BTN = ("QPushButton{background:#1b1b1b; color:%s; border:1px solid %s; border-radius:6px; padding:4px 14px;}"
       "QPushButton:hover{background:#262626;} QPushButton:pressed{background:#333;}"
       "QPushButton:disabled{color:#444; border-color:#222;}")
SPIN = ("QAbstractSpinBox{background:#151515; color:%s; border:1px solid #333; border-radius:6px; padding:2px 8px;}"
        "QAbstractSpinBox:disabled{color:#444;}")
MODES = ((1, "Meter", "#9ad0ff"), (2, "Scope", "#f5d742"), (3, "Generator", "#c0a0ff"))
METER_ENTRIES = ("Auto", "V", "Cont / Diode", "Ω", "Cap", "Temp", "mA", "A")
VARIANTS = {1: ("DC", "AC"), 2: ("Diode", "Continuity"), 6: ("DC", "AC"), 7: ("DC", "AC")}


def _button(text, colour, fn, size=14):
    b = QPushButton(text)
    b.setFont(QFont("Segoe UI", size, QFont.Bold))
    b.setStyleSheet(BTN % (colour, "#333"))
    b.setFocusPolicy(Qt.NoFocus)
    b.clicked.connect(fn)
    return b


def _mark(b, colour, on):
    b.setStyleSheet(BTN % ((colour, colour) if on else ("#9a9a9a", "#333")))


class ModeBar(QFrame):
    """Meter / Scope / Generator: stock's own long-press switches."""
    request = Signal(int, int)

    def __init__(self):
        super().__init__()
        self.setStyleSheet("QFrame{background:#111111;}")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 2, 8, 2)
        lay.setSpacing(4)
        self.buttons = {}
        for mode, text, colour in MODES:
            b = _button(text, colour, (lambda m: lambda: self.request.emit(OP["mode"], m))(mode), 11)
            b.setToolTip("Ctrl+%d" % mode)
            lay.addWidget(b)
            self.buttons[mode] = (b, colour)
        self.set_mode(None, False)

    def set_mode(self, mode, available: bool) -> None:
        for m, (b, colour) in self.buttons.items():
            b.setEnabled(available)
            _mark(b, colour, m == mode)


class MeterControls(QFrame):
    """The function menu, DC/AC (or diode/continuity) and HOLD, as on the unit."""
    request = Signal(int, int)

    def __init__(self):
        super().__init__()
        self.setStyleSheet("QFrame{background:#0d0d0d;}")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 6, 10, 6)
        lay.setSpacing(6)
        self.entries = []
        for i, text in enumerate(METER_ENTRIES):
            b = _button(text, "#9ad0ff", (lambda k: lambda: self.request.emit(OP["meterfunc"], k))(i))
            lay.addWidget(b)
            self.entries.append(b)
        lay.addSpacing(24)
        self.variant = _button("DC", "#9ad0ff", self._flip_variant)
        lay.addWidget(self.variant)
        self.hold = _button("HOLD", "#ff9040", self._flip_hold)
        lay.addWidget(self.hold)
        lay.addStretch(1)
        self.state = None
        self.available = False
        self.set_available(False)

    def set_available(self, on: bool) -> None:
        self.available = on
        for b in self.entries + [self.variant, self.hold]:
            b.setEnabled(on)
        self.show_state(self.state)

    def show_state(self, state) -> None:
        """The meter's state bytes (0x20001020..): entry +5, variant +14, HOLD +20."""
        self.state = state
        if not state or len(state) < 21:
            return
        entry, variant, hold = state[5], state[14], state[20]
        for i, b in enumerate(self.entries):
            _mark(b, "#9ad0ff", i == entry)
        names = VARIANTS.get(entry)
        self.variant.setVisible(names is not None)
        if names:
            self.variant.setText(names[0] if variant != 2 else names[1])
        _mark(self.hold, "#ff9040", hold == 1)
        for b in self.entries + [self.variant, self.hold]:
            b.setEnabled(self.available)

    def _flip_variant(self) -> None:
        if self.state:
            self.request.emit(OP["metervariant"], 1 if self.state[14] == 2 else 2)

    def _flip_hold(self) -> None:
        if self.state:
            self.request.emit(OP["hold"], 0 if self.state[20] else 1)


class GeneratorControls(QFrame):
    """Output, waveform, frequency, duty, amplitude. Typed values go when Enter is pressed (or
    an arrow / the wheel steps them); a box being edited is not overwritten by the stream."""
    request = Signal(int, int)

    def __init__(self, compact: bool = False):
        super().__init__()
        self.setStyleSheet("QFrame{background:#101010; border-left:4px solid #c0a0ff;}"
                           "QLabel{color:#8a8a8a; border:none;}")
        size = 13 if compact else 16
        if not compact:
            self.setMaximumWidth(1100)
        grid = QGridLayout(self)
        grid.setContentsMargins(12, 8, 12, 8)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(6)
        title = QLabel("Generator")
        title.setFont(QFont("Segoe UI", size + 2, QFont.Bold))
        title.setStyleSheet("color:#c0a0ff; border:none;")
        self.output = _button("OFF", "#c0a0ff", self._flip_output, size)
        self.output.setToolTip("the generator's output")
        grid.addWidget(title, 0, 0)
        grid.addWidget(self.output, 0, 1, 1, 3)

        self.prev = _button("◀", "#c0a0ff", lambda: self._step_wave(-1), size)
        self.next = _button("▶", "#c0a0ff", lambda: self._step_wave(1), size)
        self.wave = QLabel("—")
        self.wave.setFont(QFont("Segoe UI", size, QFont.Bold))
        self.wave.setStyleSheet("color:#e6e6e6; border:none;")
        self.wave.setAlignment(Qt.AlignCenter)
        grid.addWidget(self._label("Wave", size), 1, 0)
        grid.addWidget(self.prev, 1, 1)
        grid.addWidget(self.wave, 1, 2)
        grid.addWidget(self.next, 1, 3)

        self.freq = QSpinBox()
        self.freq.setRange(1, 50000)
        self.freq.setSuffix(" Hz")
        self.duty = QSpinBox()
        self.duty.setRange(0, 100)
        self.duty.setSuffix(" %")
        self.ampl = QDoubleSpinBox()
        self.ampl.setRange(0.0, 3.0)
        self.ampl.setDecimals(1)
        self.ampl.setSingleStep(0.1)
        self.ampl.setSuffix(" V")
        self.ampl.setLocale(QLocale.c())             # 3.0 V, whatever the Windows region says
        for row, (name, box, op, scale) in enumerate((("Freq", self.freq, "genfreq", 1), ("Duty", self.duty, "genduty", 1),
                                                     ("Ampl", self.ampl, "genampl", 10)), start=2):
            box.setFont(QFont("Consolas", size, QFont.Bold))
            box.setStyleSheet(SPIN % "#c0a0ff")
            box.setKeyboardTracking(False)            # one request per Enter, not one per digit typed
            box.setAccelerated(True)
            box.valueChanged.connect((lambda o, s, b: lambda _v: self._typed(o, s, b))(op, scale, box))
            grid.addWidget(self._label(name, size), row, 0)
            grid.addWidget(box, row, 1, 1, 3)
        self.gen = None
        self._quiet = False
        self.set_available(False)

    @staticmethod
    def _label(text, size):
        l = QLabel(text)
        l.setFont(QFont("Segoe UI", size))
        return l

    def set_available(self, on: bool) -> None:
        for w in (self.output, self.prev, self.next, self.freq, self.duty, self.ampl):
            w.setEnabled(on)

    def show_generator(self, data: bytes) -> None:
        """The generator's ten setting bytes (status block or CONTROL report page 1)."""
        if len(data) < 10:
            return
        self.gen = bytes(data[:10])
        g = fnlink.decode_generator(self.gen)
        on = self.gen[0] == 1
        self.output.setText("output ON" if on else "output OFF")
        _mark(self.output, "#7ee07e" if on else "#c0a0ff", on)
        self.wave.setText(g["waveform"] or "waveform %d" % g["waveform_index"])
        self._quiet = True
        for box, value in ((self.freq, g["frequency_hz"]), (self.duty, g["duty_percent"]), (self.ampl, g["amplitude_v"])):
            if not box.hasFocus():
                box.setValue(value)
        self._quiet = False

    def _typed(self, op: str, scale: int, box) -> None:
        if not self._quiet:
            self.request.emit(OP[op], int(round(box.value() * scale)))

    def _flip_output(self) -> None:
        if self.gen:
            self.request.emit(OP["genout"], 0 if self.gen[0] else 1)

    def _step_wave(self, d: int) -> None:
        if self.gen:
            self.request.emit(OP["genwave"], (self.gen[1] + d) % fnlink.STOCK_WAVEFORMS)
