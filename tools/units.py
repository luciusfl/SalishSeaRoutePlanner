"""Units of measure: every conversion the planner makes, each by a function named for what it turns into what.

The plan speaks feet (depths, heights, clearances), nautical miles and knots; the charts and models of both
countries answer in metres and metres a second. A conversion is written here once and nowhere else, so none can be
made the wrong way round: metres_from_feet, not "/ FT_PER_M". Each takes a number or a numpy array.
"""
M_PER_NM = 1852.0            # by definition
FT_PER_M = 3.28084           # the international foot, 0.3048 m
KN_PER_MS = 1.94384          # 3600 / 1852


def feet_from_metres(m):
    return m * FT_PER_M


def metres_from_feet(ft):
    return ft / FT_PER_M


def nm_from_metres(m):
    return m / M_PER_NM


def metres_from_nm(nm):
    return nm * M_PER_NM


def knots_from_ms(ms):
    """Metres a second in knots."""
    return ms * KN_PER_MS


def ms_from_knots(kn):
    return kn / KN_PER_MS


def feet_as_published(value, unit: str):
    """A figure published in feet or in metres ("m", "metres"), in feet."""
    return feet_from_metres(value) if unit.strip().lower().startswith("m") else value
