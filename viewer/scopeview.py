"""Turning records into a scope picture: software trigger, units, the unit's screen window.

Facts used (fnirsi-2c53t-link/docs/formats.md):
- 25 samples per horizontal division, 25 counts per vertical division.
- Zero volts of a channel is sample value 128 + its position; volts = (s - zero) / 25 * V/div.
- The unit's screen is 12 x 8 divisions, centred on count 128.
- Records are NOT aligned to the trigger: the viewer finds the edge itself.
- A wave out of the converter's range sits exactly on 5 or 244.
- Byte 0 of a record is filler, not a sample.
"""

from __future__ import annotations

import numpy as np

PER_DIV = 25
SCREEN_DIVS_X, SCREEN_DIVS_Y = 12, 8
CLIP_LO, CLIP_HI = 5, 244
HYST = 3                      # counts of hysteresis around the trigger level


def samples_of(rec) -> np.ndarray:
    return np.frombuffer(rec["data"], dtype=np.uint8)[1:].astype(np.int16)


def find_trigger(s: np.ndarray, level: int, rising: bool) -> int | None:
    """Index of the crossing of `level` on the given edge nearest the middle of the record, with
    hysteresis so noise on a flat part does not count. None if the wave never crosses."""
    if not rising:
        s, level = -s, -level
    below = s <= level - HYST
    above = s >= level
    crossings = []
    armed = False
    for i in range(len(s)):            # 1023 samples: a plain loop is fast enough at 33/s
        if below[i]:
            armed = True
        elif armed and above[i]:
            crossings.append(i)
            armed = False
    if not crossings:
        return None
    mid = len(s) // 2
    return min(crossings, key=lambda i: abs(i - mid))


def eng(value: float, unit: str, digits: int = 3) -> str:
    """1.5e-4, 's' -> '150 us'."""
    if value == 0:
        return "0 " + unit
    for scale, prefix in ((1e6, "M"), (1e3, "k"), (1, ""), (1e-3, "m"), (1e-6, "µ"), (1e-9, "n")):
        if abs(value) >= scale * 0.9995 or prefix == "n":
            return "%.*g %s%s" % (digits, value / scale, prefix, unit)
