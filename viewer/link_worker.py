"""The thread that owns the USB link to the 2C53T.

It opens the device, subscribes to the streams, turns HID reports into whole records and hands
them to the window through Qt signals. When the link drops (mode change, a panel open on the
unit, cable out) it closes everything and keeps trying to reopen every RETRY_S, so the window
never has to care. Every transition is written to logs/link.log with a timestamp: that log is
how we learn what the unit really does on a mode change.
"""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

from PySide6.QtCore import QThread, Signal

# fnlink.py sits in the repository root, one folder up (or in ../fnirsi-2c53t-link beside a separate viewer)
for _d in (Path(__file__).resolve().parent.parent / "fnirsi-2c53t-link", Path(__file__).resolve().parent.parent):
    sys.path.insert(0, str(_d))
import fnlink  # noqa: E402  (the tested protocol code, used unchanged)

RETRY_S = 0.5          # between attempts to reopen the device
SILENCE_S = 1.5        # no report for this long while subscribed: ask INFO to see if the link is alive
READ_MS = 100          # one blocking read at most this long, so stop() is quick
MODE_POLL_S = 2.0      # INFO this often: a mode can change without the link dropping (patch 7)
BUSY_RETRIES = 10      # a CONTROL the unit refused as busy is tried again this many times...
BUSY_WAIT_S = 0.15     # ...this far apart

LOG_DIR = Path(__file__).resolve().parent / "logs"


class LinkWorker(QThread):
    record = Signal(object)        # {"channel", "seq", "tick", "state", "data", "t"}
    link_state = Signal(object)    # {"connected": bool, "mode": int|None, "text": str}
    rates = Signal(object)         # {"ch1": rec/s, "ch2": rec/s, "reports": reports/s}
    meter = Signal(object)         # {"d": decode_meter_event(...), "func", "state": 40 bytes, "t"}
    status = Signal(object)        # {"kind": STATUS_*, "data": payload bytes, "t"}: measurements, generator, meter
    control = Signal(object)       # {"op", "arg", "error": str|None, "state": 48 bytes|None, "other": page-1 dict|None,
                                   #  "mode": int|None}: a CONTROL finished

    def __init__(self):
        super().__init__()
        self._stop = False
        self._pending = {}                         # op -> argument, newest wins; run in arrival order
        self._lock = threading.Lock()
        LOG_DIR.mkdir(exist_ok=True)
        self._log = open(LOG_DIR / "link.log", "a", encoding="utf-8", buffering=1)
        self._t0 = time.monotonic()
        self.log("viewer started")

    # ---- helpers -------------------------------------------------------------------------
    def log(self, text: str) -> None:
        self._log.write("%s  %8.3f  %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), time.monotonic() - self._t0, text))

    def stop(self) -> None:
        self._stop = True

    def send_control(self, op: int, arg: int) -> None:
        """From the window: set one scope setting (patch 7). A newer value for the same setting
        replaces one not yet sent."""
        with self._lock:
            self._pending.pop(op, None)
            self._pending[op] = arg

    def _next_control(self):
        with self._lock:
            if not self._pending:
                return None
            op = next(iter(self._pending))
            return op, self._pending.pop(op)

    def _run_control(self, link, transport, handle, op: int, arg: int) -> None:
        t0 = time.monotonic()
        for attempt in range(BUSY_RETRIES + 1):
            try:
                st = link.control(op, arg, timeout_s=5.0)
                break
            except fnlink.LinkError as e:
                text = str(e)
                if not (text.startswith("control refused") or text.startswith("control %d not finished" % op)
                        or text.startswith("device refused")):
                    raise                           # the link itself is gone
                busy = "busy" in text
                if busy and attempt < BUSY_RETRIES:
                    # the unit ignores keys for a moment (a mode just entered): keep the
                    # stream flowing meanwhile, then try again
                    end = time.monotonic() + BUSY_WAIT_S
                    while time.monotonic() < end:
                        rs = transport.read(20)
                        if rs is not None and rs[0] in fnlink.EVENTS:
                            handle(rs)
                    continue
                self.log("control %d %d: %s" % (op, arg, text))
                self.control.emit({"op": op, "arg": arg, "error": text.replace("control refused: ", ""),
                                   "state": None, "other": None, "mode": None})
                return
        page0 = link.control_status() if "state" not in st else st
        other = st if "generator" in st else None
        self.control.emit({"op": op, "arg": arg, "error": None, "state": page0["state"], "other": other,
                           "mode": st["mode"]})
        self.log("control %d %d: done in %.0f ms" % (op, arg, (time.monotonic() - t0) * 1000))

    @staticmethod
    def _present() -> bool:
        import hid
        return bool(hid.enumerate(fnlink.VID, fnlink.PID))

    # ---- the loop ------------------------------------------------------------------------
    def run(self) -> None:
        announced_waiting = False
        while not self._stop:
            transport = None
            try:
                transport = fnlink.HidTransport()
            except fnlink.LinkError:
                if not announced_waiting:
                    self.link_state.emit({"connected": False, "mode": None, "text": "waiting for the scope"})
                    self.log("device not present")
                    announced_waiting = True
                time.sleep(RETRY_S)
                continue
            announced_waiting = False
            try:
                self._session(transport)
            except (fnlink.LinkError, OSError, ValueError) as e:
                self.log("link lost: %s (device still enumerated: %s)" % (e, self._present()))
            finally:
                try:
                    transport.close()
                except Exception:
                    pass
            if not self._stop:
                self.link_state.emit({"connected": False, "mode": None, "text": "reconnecting"})
                time.sleep(RETRY_S)
        self.log("viewer stopped")
        self._log.close()

    def _session(self, transport) -> None:
        asm = fnlink.ScopeAssembler()
        counts = {0: 0, 1: 0, "reports": 0}

        def handle(rs: bytes) -> None:
            counts["reports"] += 1
            if rs[0] in (fnlink.EVT_SCOPE_HEADER, fnlink.EVT_SCOPE_DATA):
                rec = asm.feed(rs)
                if rec is not None:
                    counts[rec["channel"]] = counts.get(rec["channel"], 0) + 1
                    rec["t"] = time.monotonic()
                    self.record.emit(rec)
            elif rs[0] == fnlink.EVT_METER and rs[2] == 1:      # 1 = a display frame (else an echo)
                try:
                    d = fnlink.decode_meter_event(bytes(rs[8:20]), bytes(rs[24:64]), rs[20])
                except fnlink.LinkError:
                    return
                self.meter.emit({"d": d, "func": rs[20], "state": bytes(rs[24:64]), "t": time.monotonic()})
            elif rs[0] == fnlink.EVT_STATUS:
                self.status.emit({"kind": rs[2], "data": bytes(rs[8:8 + rs[3]]), "t": time.monotonic()})

        link = fnlink.Link(transport, on_event=handle)
        info = link.info()
        mode = info["mode"]
        self.log("connected: patch %d, mode %d (%s), link count %d"
                 % (info["patch"], mode, fnlink.MODES.get(mode, "?"), info["links"]))
        controls = bool(info["features"] & fnlink.FEATURE_CONTROL)
        self.link_state.emit({"connected": True, "mode": mode, "controls": controls,
                              "text": "connected - %s" % fnlink.MODES.get(mode, "mode %d" % mode)})
        link.stream(fnlink.STREAM_METER | fnlink.STREAM_SCOPE | fnlink.STREAM_STATUS)
        with self._lock:
            self._pending.clear()                   # nothing asked for before this session
        if controls:
            self.control.emit({"op": 0, "arg": 0, "error": None, "state": link.control_status()["state"]})

        last_report = time.monotonic()
        last_info = time.monotonic()
        window_start = time.monotonic()

        def new_mode(m: int) -> None:
            nonlocal mode
            if m != mode:
                self.log("mode %d -> %d without a drop" % (mode, m))
                mode = m
                self.link_state.emit({"connected": True, "mode": mode, "controls": controls,
                                      "text": "connected - %s" % fnlink.MODES.get(mode, "mode %d" % mode)})
        try:
            while not self._stop:
                job = self._next_control() if controls else None
                if job is not None:
                    self._run_control(link, transport, handle, *job)
                    if controls:
                        new_mode(link.control_status()["mode"])
                    last_report = time.monotonic()
                    continue
                rs = transport.read(20 if self._pending else READ_MS)
                now = time.monotonic()
                if rs is not None and rs[0] in fnlink.EVENTS:
                    handle(rs)
                    last_report = now
                elif now - last_report > SILENCE_S:
                    # Quiet: either a mode without scope data, or the link is gone. INFO tells which.
                    new_mode(link.info()["mode"])
                    last_report = now
                    last_info = now
                if now - last_info > MODE_POLL_S:
                    new_mode(link.info()["mode"])
                    last_info = now
                if now - window_start >= 1.0:
                    span = now - window_start
                    self.rates.emit({"ch1": counts[0] / span, "ch2": counts.get(1, 0) / span,
                                     "reports": counts["reports"] / span})
                    counts = {0: 0, 1: 0, "reports": 0}
                    window_start = now
        finally:
            try:
                link.stream(0)
            except Exception:
                pass
