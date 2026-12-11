"""2C53T live viewer (steps 1-5 of PLAN.md).

Keys: F11 full screen (Esc leaves it), P afterglow on/off.

Scope view:

- Grid in divisions like the unit; time labels under it, CH1 volts on the left axis, CH2 on the right.
- Software trigger: records are not aligned to the trigger, so each one is shifted so that the
  edge the unit triggers on (its channel, level, edge) sits at time 0.
- The band the unit's own screen shows (12 divisions around the trigger) is lit; the rest of the
  record, which only the PC gets, is drawn on a darker background.
- Each channel's zero marker, the trigger level and a CLIPPED flag when a wave leaves the range.
"""

from __future__ import annotations

import os
import random
import sys
import time
import traceback

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QMainWindow, QStackedWidget, QVBoxLayout, QWidget

import scopeview as sv
from pages import GeneratorPage, MeterPage
from panel import SidePanel
from controls import ControlStrip
from modecontrols import GeneratorControls, MeterControls, ModeBar
from link_worker import LOG_DIR, LinkWorker, fnlink

PERF = [] if os.environ.get("VIEWER_PERF") else None   # (lag behind arrival, draw time) per frame
CH_COLOURS = ("#f2d84b", "#4bb8f2")      # CH1 yellow, CH2 blue, like the unit
STALE_S = 1.0                            # no record for this long: the trace is drawn dimmed
HALF_RECORD_DIVS = 1023 / sv.PER_DIV / 2 # about 20.5 divisions each side of the trigger
Y_DIVS = 5.0                             # the ADC range is a bit wider than the 8 screen divisions
GHOSTS = 10                              # afterglow: how many earlier traces fade behind the live one
IDLE_BLANK_S = 300                       # OLED care: no scope for this long -> near-black idle screen


class Viewer(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("2C53T viewer")
        self.resize(1600, 900)

        pg.setConfigOptions(antialias=True, background="#050505", foreground="#9a9a9a")
        self.plot = pg.PlotWidget(axisItems={"right": pg.AxisItem("right")})
        self.plot.setFocusPolicy(Qt.NoFocus)          # arrow keys go to the window (controls), not the view
        p = self.plot.getPlotItem()
        p.showAxis("right")
        p.setMouseEnabled(x=False, y=False)
        p.hideButtons()
        p.setXRange(-HALF_RECORD_DIVS, HALF_RECORD_DIVS, padding=0)
        p.setYRange(-Y_DIVS, Y_DIVS, padding=0)
        for name in ("bottom", "left", "right"):
            ax = p.getAxis(name)
            ax.setStyle(tickFont=QFont("Segoe UI", 15))
        p.getAxis("left").setTextPen(CH_COLOURS[0])
        p.getAxis("right").setTextPen(CH_COLOURS[1])

        # the unit's screen: 12 x 8 divisions around the trigger, lit; the rest darker
        self.screen_band = pg.LinearRegionItem(values=(-6, 6), movable=False,
                                               brush=pg.mkBrush(40, 40, 40, 110), pen=pg.mkPen(None))
        self.screen_band.setZValue(-20)
        p.addItem(self.screen_band)
        for d in np.arange(-20, 21):
            line = pg.InfiniteLine(pos=d, angle=90, pen=pg.mkPen(255, 255, 255, 55 if d % 6 else 90,
                                                                style=Qt.DotLine))
            line.setZValue(-10)
            p.addItem(line)
        for d in range(-4, 5):
            line = pg.InfiniteLine(pos=d, angle=0, pen=pg.mkPen(255, 255, 255, 90 if d in (-4, 0, 4) else 55,
                                                                style=Qt.DotLine))
            line.setZValue(-10)
            p.addItem(line)
        self.trig_time = pg.InfiniteLine(pos=0, angle=90, pen=pg.mkPen("#3fd16a", width=1, style=Qt.DashLine))
        p.addItem(self.trig_time)
        self.trig_level = pg.InfiniteLine(pos=0, angle=0, pen=pg.mkPen("#3fd16a", width=1, style=Qt.DashLine))
        p.addItem(self.trig_level)

        self.ghosts = [[p.plot(pen=pg.mkPen(c + "%02x" % int(90 * (1 - i / GHOSTS)), width=2)) for i in range(GHOSTS)]
                       for c in CH_COLOURS]
        self.ghost_data = [[], []]
        self.afterglow = False
        self.curves = [p.plot(pen=pg.mkPen(c, width=2)) for c in CH_COLOURS]
        self.zero_marks = []
        for ch, c in enumerate(CH_COLOURS):
            m = pg.TextItem("%d▶" % (ch + 1), color=c, anchor=(0, 0.5))
            m.setFont(QFont("Segoe UI", 16, QFont.Bold))
            p.addItem(m)
            self.zero_marks.append(m)
        self.banner = pg.TextItem("", color="#ff5050", anchor=(0.5, 0))
        self.banner.setFont(QFont("Segoe UI", 26, QFont.Bold))
        p.addItem(self.banner)
        self.banner.setPos(0, Y_DIVS - 0.1)

        self.header = QLabel("")
        self.header.setFont(QFont("Segoe UI", 20))
        self.header.setStyleSheet("color:#dddddd; padding:6px 10px; background:#111111;")
        self.status = QLabel("starting")
        self.status.setFont(QFont("Segoe UI", 13))
        self.status.setStyleSheet("color:#cfcfcf; padding:4px 10px; background:#111111;")
        self.state_text, self.rate_text = "starting", ""

        scope_page = QWidget()
        sl = QVBoxLayout(scope_page)
        sl.setContentsMargins(0, 0, 0, 0)
        sl.setSpacing(0)
        sl.addWidget(self.header)
        self.panel = SidePanel(CH_COLOURS)
        mid = QHBoxLayout()
        mid.setContentsMargins(0, 0, 0, 0)
        mid.setSpacing(0)
        mid.addWidget(self.plot, 1)
        mid.addWidget(self.panel)
        sl.addLayout(mid, 1)
        self.controls = ControlStrip(CH_COLOURS)
        sl.addWidget(self.controls)
        self.scope_gen = GeneratorControls(compact=True)    # the generator plays while the scope runs
        self.panel.layout().insertWidget(self.panel.layout().count() - 1, self.scope_gen)
        self.panel.gen.hide()
        self.meter_page, self.gen_page = MeterPage(), GeneratorPage()
        self.meter_controls = MeterControls()
        self.meter_page.layout().insertWidget(1, self.meter_controls)
        self.gen_controls = GeneratorControls()
        self.gen_page.layout().insertWidget(1, self.gen_controls, 0, Qt.AlignHCenter)
        self.idle_page = QWidget()
        self.idle_page.setStyleSheet("background:#000000;")
        self.idle_label = QLabel("2C53T not connected", self.idle_page)
        self.idle_label.setFont(QFont("Segoe UI", 18))
        self.idle_label.setStyleSheet("color:#303030;")
        self.idle_label.adjustSize()
        self.stack = QStackedWidget()
        for page in (scope_page, self.meter_page, self.gen_page, self.idle_page):
            self.stack.addWidget(page)
        self.pages = {2: scope_page, 1: self.meter_page, 3: self.gen_page}   # by the unit's mode

        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.stack, 1)
        self.modebar = ModeBar()
        bottom = QHBoxLayout()
        bottom.setContentsMargins(0, 0, 0, 0)
        bottom.setSpacing(0)
        bottom.addWidget(self.modebar)
        bottom.addWidget(self.status, 1)
        lay.addLayout(bottom)
        self.setCentralWidget(box)
        self.setStyleSheet("QMainWindow{background:#050505;}")

        self.latest = [None, None]           # last record of each channel
        self.last_seen = [0.0, 0.0]
        self.settings = None
        self.ticks_key = None
        self.centre, self.triggered = 511, False   # the shift from the trigger channel's last record
        self.drawn_data = [None, None]             # which record each curve shows

        self.worker = LinkWorker()
        self.worker.record.connect(self.on_record)
        self.worker.link_state.connect(self.on_state)
        self.worker.rates.connect(self.on_rates)
        self.worker.status.connect(self.panel.on_status)
        self.worker.status.connect(self.meter_page.on_status)
        self.worker.status.connect(self.gen_page.on_status)
        self.worker.meter.connect(self.meter_page.on_meter)
        self.worker.control.connect(self.controls.on_result)
        self.worker.control.connect(self.on_control)
        self.worker.meter.connect(lambda ev: self.meter_controls.show_state(ev["state"]))
        self.worker.status.connect(self.on_generator_status)
        for w in (self.controls, self.modebar, self.meter_controls, self.gen_controls, self.scope_gen):
            w.request.connect(self.worker.send_control)
        self.worker.start()

        self.dimmer = QTimer(self)
        self.dimmer.timeout.connect(self.dim_stale)
        self.dimmer.start(250)
        self.disconnected_since = time.monotonic()
        self.idle_timer = QTimer(self)
        self.idle_timer.timeout.connect(self.idle_tick)
        self.idle_timer.start(30000)

    # ---- records -------------------------------------------------------------------------
    def on_record(self, rec) -> None:
        ch = rec["channel"]
        if ch not in (0, 1):
            return
        self.latest[ch] = rec
        self.last_seen[ch] = time.monotonic()
        self.panel.on_record(rec)
        s = fnlink.scope_settings(rec["state"])
        if s is None:
            return
        s["running"] = rec["state"][46] == 1
        s["auto_busy"] = rec["state"][47] != 0
        self.settings = s
        self.controls.show_state(rec["state"])
        enabled = [c["enabled"] for c in s["channels"]]
        self.panel.set_enabled(enabled)
        t0 = time.perf_counter()
        self.draw(s, enabled, ch)
        if PERF is not None:
            PERF.append((time.monotonic() - rec["t"], time.perf_counter() - t0))

    def draw(self, s: dict, enabled: list, arrived: int) -> None:
        """Draw the channel whose record just arrived. The link sends CH1 and CH2 records
        alternately, ~22 ms apart and from different acquisitions (measured 2026-12-11), so they
        are never true pairs: the trigger channel's record sets the shift and the other channel
        is drawn with the latest shift when its own record comes."""
        tch = 0 if s["trigger_channel"] != "CH2" else 1
        if not enabled[tch]:
            tch = 0 if enabled[0] else 1
        level = s["trigger_level"]
        if arrived == tch:
            trig = sv.find_trigger(sv.samples_of(self.latest[tch]), level, s["trigger_edge"] != "falling")
            self.triggered = trig is not None
            self.centre = trig if trig is not None else 511
        centre = self.centre
        trig = centre if self.triggered else None
        clipped = []
        for ch in (0, 1):
            rec = self.latest[ch]
            if enabled[ch] and rec is not None and ch != arrived:
                if rec["data"] is self.drawn_data[ch]:
                    y = sv.samples_of(rec)
                    if y.min() <= sv.CLIP_LO or y.max() >= sv.CLIP_HI:
                        clipped.append("CH%d" % (ch + 1))
                    continue
            if not enabled[ch] or rec is None:
                self.curves[ch].setData([], [])
                self.clear_ghosts(ch)
                self.zero_marks[ch].setVisible(False)
                continue
            y = sv.samples_of(rec)
            self.drawn_data[ch] = rec["data"]
            x = (np.arange(len(y)) - centre) / sv.PER_DIV
            if self.afterglow:
                xd, yd = self.curves[ch].getData()
                if xd is not None and len(xd):
                    self.ghost_data[ch].insert(0, (xd, yd))
                    del self.ghost_data[ch][GHOSTS:]
                for g, (gx, gy) in zip(self.ghosts[ch], self.ghost_data[ch]):
                    g.setData(gx, gy)
            self.curves[ch].setData(x, (y - 128) / sv.PER_DIV)
            self.curves[ch].setPen(pg.mkPen(CH_COLOURS[ch], width=2))
            zero = s["channels"][ch]["zero"]
            self.zero_marks[ch].setVisible(True)
            self.zero_marks[ch].setPos(-HALF_RECORD_DIVS + 0.05, (zero - 128) / sv.PER_DIV)
            if y.min() <= sv.CLIP_LO or y.max() >= sv.CLIP_HI:
                clipped.append("CH%d" % (ch + 1))
        self.trig_level.setPos((level - 128) / sv.PER_DIV)
        self.trig_level.setPen(pg.mkPen(CH_COLOURS[tch], width=1, style=Qt.DashLine))
        notes = []
        if clipped:
            notes.append("%s CLIPPED - zoom out (▲)" % " + ".join(clipped))
        if trig is None:
            notes.append("NOT TRIGGERED")
        if s["auto_busy"]:
            notes.append("AUTO is working...")
        elif not s["running"]:
            notes.append("STOPPED")
        self.banner.setText("    ".join(notes))
        self.banner.setColor("#ff5050" if clipped else "#f0a040")
        self.update_axes(s)
        self.update_header(s, trig is not None)

    # ---- axes and text -------------------------------------------------------------------
    def update_axes(self, s: dict) -> None:
        c1, c2 = s["channels"]
        key = (s["seconds_per_div"], c1["volts_per_div"], c1["zero"], c2["volts_per_div"], c2["zero"])
        if key == self.ticks_key:
            return
        self.ticks_key = key
        p = self.plot.getPlotItem()
        t = s["seconds_per_div"]
        p.getAxis("bottom").setTicks([[(d, sv.eng(d * t, "s")) for d in range(-18, 19, 6)],
                                      [(d, "") for d in range(-20, 21)]])
        for name, c in (("left", c1), ("right", c2)):
            # labels at whole divisions from the channel's own zero, so they read 0, 1 V, 2 V ...
            z = (c["zero"] - 128) / sv.PER_DIV
            ticks = [(z + k, sv.eng(k * c["volts_per_div"], "V")) for k in range(-12, 13)
                     if -Y_DIVS <= z + k <= Y_DIVS]
            p.getAxis(name).setTicks([ticks, []])

    def update_header(self, s: dict, triggered: bool) -> None:
        parts = ["H = %s/div" % sv.eng(s["seconds_per_div"], "s")]
        for ch, c in enumerate(s["channels"]):
            if c["enabled"]:
                parts.append("<span style='color:%s'>CH%d %s/div X%d %s</span>"
                             % (CH_COLOURS[ch], ch + 1, sv.eng(c["volts_per_div"], "V"), c["probe"], c["coupling"] or "?"))
        edge = "↑" if s["trigger_edge"] != "falling" else "↓"
        parts.append("Trigger %s %s %s%s" % (s["trigger_mode"] or "?", edge, s["trigger_channel"] or "?",
                                             "" if triggered else " (no edge found)"))
        self.header.setText("&nbsp;&nbsp;&nbsp;&nbsp;".join(parts))

    def on_state(self, st) -> None:
        self.state_text = st["text"]
        full = bool(st["connected"] and st.get("controls"))
        self.modebar.set_mode(st["mode"] if st["connected"] else None, full)
        self.meter_controls.set_available(full and st["mode"] == 1)
        self.gen_controls.set_available(full and st["mode"] == 3)
        self.scope_gen.set_available(full and st["mode"] == 2)
        if not st["connected"]:
            self.controls.set_available(False, "")
        elif not st.get("controls"):
            self.controls.set_available(False, "controls need patch 7 on the scope")
        elif st["mode"] != 2:
            self.controls.set_available(False, "close the panel on the scope to use the controls"
                                        if st["mode"] == 9 else "")
        else:
            self.controls.set_available(True, "")
        if st["connected"] and st["mode"] in self.pages:
            self.stack.setCurrentWidget(self.pages[st["mode"]])
            self.disconnected_since = None
        elif not st["connected"] and self.disconnected_since is None:
            self.disconnected_since = time.monotonic()
        colour = "#7ee07e" if st["connected"] else "#f0a040"
        self.status.setStyleSheet("color:%s; padding:4px 10px; background:#111111;" % colour)
        if not st["connected"]:
            self.rate_text = ""
        self.refresh_status()

    def on_control(self, res) -> None:
        other = res.get("other")
        if other:
            self.gen_controls.show_generator(other["generator"])
            self.scope_gen.show_generator(other["generator"])
        if res["error"] and self.stack.currentIndex() != 0:
            self.state_text = "control: " + res["error"]
            self.refresh_status()

    def on_generator_status(self, st) -> None:
        if st["kind"] == fnlink.STATUS_GENERATOR:
            self.gen_controls.show_generator(st["data"])
            self.scope_gen.show_generator(st["data"])

    def on_rates(self, r) -> None:
        parts = []
        if r["ch1"]:
            parts.append("CH1 %.1f rec/s" % r["ch1"])
        if r["ch2"]:
            parts.append("CH2 %.1f rec/s" % r["ch2"])
        parts.append("%d reports/s" % round(r["reports"]))
        self.rate_text = "   ".join(parts)
        self.refresh_status()

    def refresh_status(self) -> None:
        self.status.setText("%s      %s      F11 full screen \u00b7 P afterglow%s \u00b7 Space run/stop \u00b7 \u2190\u2192 time \u00b7 \u2191\u2193 CH1 V/div (Shift CH2, Ctrl position) \u00b7 PgUp/PgDn level \u00b7 1 2 channels \u00b7 T S E trigger"
                            % (self.state_text, self.rate_text, " (on)" if self.afterglow else ""))

    def dim_stale(self) -> None:
        now = time.monotonic()
        for ch in (0, 1):
            if self.last_seen[ch] and now - self.last_seen[ch] > STALE_S:
                self.curves[ch].setPen(pg.mkPen(CH_COLOURS[ch] + "40", width=2))

    # ---- step 5: keys, afterglow, OLED care ---------------------------------------------------
    def keyPressEvent(self, e) -> None:
        if e.key() == Qt.Key_F11:
            self.showNormal() if self.isFullScreen() else self.showFullScreen()
        elif e.key() == Qt.Key_Escape and self.isFullScreen():
            self.showMaximized()
        elif e.modifiers() & Qt.ControlModifier and e.key() in (Qt.Key_1, Qt.Key_2, Qt.Key_3):
            if self.modebar.buttons[1][0].isEnabled():
                self.worker.send_control(fnlink.CONTROL_OPS["mode"][0], e.key() - Qt.Key_0)
        elif self.stack.currentIndex() == 0 and self.controls.key(e.key(), e.modifiers()):
            pass
        elif e.key() == Qt.Key_P:
            self.afterglow = not self.afterglow
            if not self.afterglow:
                for ch in (0, 1):
                    self.clear_ghosts(ch)
            self.state_hint()
        else:
            super().keyPressEvent(e)

    def clear_ghosts(self, ch: int) -> None:
        self.ghost_data[ch] = []
        for g in self.ghosts[ch]:
            g.setData([], [])

    def state_hint(self) -> None:
        self.refresh_status()

    def idle_tick(self) -> None:
        """OLED care: after IDLE_BLANK_S without the unit, show an almost black screen whose only
        text moves every 30 s, so nothing bright stays in one place for hours."""
        if self.disconnected_since is None or time.monotonic() - self.disconnected_since < IDLE_BLANK_S:
            return
        self.stack.setCurrentWidget(self.idle_page)
        w, h = self.idle_page.width(), self.idle_page.height()
        lw, lh = self.idle_label.width(), self.idle_label.height()
        self.idle_label.move(random.randint(0, max(0, w - lw)), random.randint(0, max(0, h - lh)))

    def closeEvent(self, event) -> None:
        self.worker.stop()
        self.worker.wait(2000)
        super().closeEvent(event)


def _excepthook(kind, value, tb):
    LOG_DIR.mkdir(exist_ok=True)
    with open(LOG_DIR / "crash.log", "a", encoding="utf-8") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M:%S\n") + "".join(traceback.format_exception(kind, value, tb)) + "\n")
    sys.__excepthook__(kind, value, tb)


def main() -> int:
    sys.excepthook = _excepthook
    app = QApplication(sys.argv)
    # One viewer at a time: two would share the USB link and each get half the records.
    from PySide6.QtCore import QLockFile
    LOG_DIR.mkdir(exist_ok=True)
    lock = QLockFile(str(LOG_DIR / "viewer.lock"))
    if not lock.tryLock(100):
        return 0
    w = Viewer()
    w.show() if os.environ.get("VIEWER_WINDOWED") else w.showMaximized()
    # For checking from the command line: VIEWER_SHOT=file.png [VIEWER_SHOT_AFTER=seconds] saves
    # one picture of the window and quits.
    shot = os.environ.get("VIEWER_SHOT")
    if shot:
        def grab():
            w.grab().save(shot)
            w.close()
        QTimer.singleShot(int(float(os.environ.get("VIEWER_SHOT_AFTER", "5")) * 1000), grab)
    rc = app.exec()
    if PERF:
        lag = sorted(x[0] for x in PERF); dt = sorted(x[1] for x in PERF)
        pick = lambda a, q: a[min(len(a) - 1, int(q * len(a)))] * 1000
        print("frames %d  lag ms p50 %.1f p95 %.1f max %.1f   draw ms p50 %.1f p95 %.1f"
              % (len(PERF), pick(lag, .5), pick(lag, .95), lag[-1] * 1000, pick(dt, .5), pick(dt, .95)))
    return rc


if __name__ == "__main__":
    sys.exit(main())
