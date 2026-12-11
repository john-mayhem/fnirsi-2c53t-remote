# 2C53T viewer

A Windows app that shows what the scope measures, live and full screen, and controls it. It
needs the link image (`stock-link`) on the scope. The controls need patch 7
(`build_link_image.py --controls`); without patch 7 the viewer still watches but cannot set
anything.

## Setup

1. Install Python 3.10 or newer from python.org.
2. Run `setup.cmd` once. It creates `.venv` here and installs PySide6, pyqtgraph, numpy and
   hidapi.
3. Plug in the scope and run `start.cmd`. The viewer finds the scope by itself, and finds it
   again after the cable is unplugged. Errors go to `logs\crash.log` and link events to
   `logs\link.log`.

## What it shows

- **Scope:** both channels in volts and time, with the part of the record that the unit's
  screen shows marked (the PC gets about 41 divisions, the unit shows about 12). Beside the
  trace are the unit's own measurements (frequency, Vpp, duty, period, Vmax/Vmin, Vrms, average,
  width) in large type, and the generator's settings.
- **Multimeter:** the reading as the unit's display has it, HOLD with the live value under it,
  MAX/MEAN/MIN, and a trend of the last two minutes. Big capacitors are shown in µF, not mF.
- **Generator:** waveform, frequency, duty cycle and amplitude.

The page follows the unit's mode, whether you change it from the PC or on the unit.

## Controls

Bottom left: **Meter / Scope / Generator** (Ctrl+1 / Ctrl+2 / Ctrl+3).

On the scope page the strip under the trace has a button for every setting. The same
settings are on keys:

| Key | Does |
|---|---|
| Space | RUN / STOP |
| ← → | time base |
| ↑ ↓ | CH1 V/div (Shift: CH2, Ctrl: position) |
| PgUp / PgDn | trigger level |
| 1, 2 | CH1, CH2 on/off |
| T, S, E | trigger mode, source, edge |
| P | afterglow |
| F11 | full screen |

**Meter page:** a button for each function (Auto, V, Continuity/Diode, Ω, Capacitance,
Temperature, mA, A), DC/AC (or Diode/Continuity where the function has it) and HOLD.

**Generator page (and a smaller panel on the scope page):** output on/off, ◀ ▶ for the
waveform, and boxes for frequency, duty cycle and amplitude. A typed value is sent with Enter;
the arrows and the mouse wheel send each step.

Every widget shows what the unit reports; a click only asks. When the unit refuses a
request, for example because a key isn't allowed in the current mode, the status line says
why.

The viewer uses `fnlink.py` from the repository root unchanged, so it is GPL-3.0 like the
rest.
