"""Is this water deep enough? The one rule, for US and Canadian charts alike, for a leg (depth.chart_check,
chs.leg_check) and for the path finder's grid (pathfinder.chart_depths, chs.paint_depth_limits).

Only numbers in and out: no charts, files or boat. Depths in m below the chart's datum, None where the
chart gives none; the minimum depth is the boat's as a chart writes it (common.charted_m).

- A depth area lies between its least and most depth. Every depth in it enough: OPEN. None enough: SHOAL.
  Some: BAND, the chart can't say (a depth grid may). No least depth: it may be dry somewhere. Neither: SHOAL.
- A danger (rock, wreck, obstruction, sounding) blocks when it is shallower than the minimum, or its
  depth is not known.
"""
from __future__ import annotations

import math

OPEN, BAND, SHOAL = 1, 2, 3        # as the path finder's grid and the Canadian leg check number them
TOLERANCE_M = 1e-6                 # a depth area's edge exactly at the minimum is deep enough on its deep side

# in a painted grid the depths are whole cm (int16): NO_LIMIT, no minimum depth is too much; ALWAYS, every one is
NO_LIMIT, ALWAYS = 32767, -32768


def limits(least: float | None, most: float | None) -> tuple[float, float]:
    """(band, shoal) of a depth area, as minimum depths in m: a BAND for a minimum over the first, SHOAL from
    the second on. Kept in a painted tile, they give the class for any boat (class_of)."""
    band = -math.inf if least is None else least
    if most is None:
        return band, -math.inf if least is None else math.inf
    return band, most


def class_of(band: float, shoal: float, min_m: float) -> int:
    """The class for a minimum depth, from an area's limits."""
    if shoal <= min_m + TOLERANCE_M:
        return SHOAL
    return BAND if band < min_m - TOLERANCE_M else OPEN


def depth_class(least: float | None, most: float | None, min_m: float) -> int:
    """OPEN, BAND or SHOAL: a depth area for a minimum depth."""
    return class_of(*limits(least, most), min_m)


def danger_blocks(depth: float | None, min_m: float) -> bool:
    """Whether a danger with this depth over it (None: not known) is one for a boat that keeps min_m."""
    return depth is None or depth < min_m


def danger_limit(depth: float | None) -> float:
    """A danger drawn as an area among the depth areas: SHOAL for every minimum deeper than it (1 cm on)."""
    return -math.inf if depth is None else depth + 0.01


def cm(depth: float) -> int:
    """A limit in m as a painted grid keeps it: whole cm, clipped (beyond ±320 m no boat's class depends on it)."""
    if math.isinf(depth):
        return NO_LIMIT if depth > 0 else ALWAYS
    return int(max(-32000, min(32000, round(depth * 100))))


def cms(depths):
    """cm for a numpy array."""
    import numpy as np
    out = np.clip(np.round(np.clip(depths, -1000, 1000) * 100), -32000, 32000).astype(np.int16)
    out[depths == np.inf], out[depths == -np.inf] = NO_LIMIT, ALWAYS
    return out


def danger_cm(depth: float | None) -> int:
    """A danger's depth as a painted grid keeps it: ALWAYS where it is not known."""
    return ALWAYS if depth is None else cm(depth)


def classes(band_cm, shoal_cm, min_m: float):
    """class_of for whole grids of limits in cm (numpy arrays)."""
    import numpy as np
    m = min_m * 100
    out = np.full(np.shape(band_cm), OPEN, dtype=np.uint8)
    out[band_cm < m - 1e-4] = BAND
    out[shoal_cm <= m + 1e-4] = SHOAL
    return out


def dangers_block(danger, min_m: float):
    """danger_blocks for a whole grid of danger_cm."""
    return danger < min_m * 100 - 1e-4
