"""Sunrise, sunset and civil twilight anywhere, on any day.

    sun_times(lat, lon, day) -> SunTimes(first_light, sunrise, sunset, last_light)

Worked out, not fetched: NOAA's solar calculator (gml.noaa.gov/grad/solcalc, after Meeus, Astronomical
Algorithms). Within a minute of the US Naval Observatory's times (tests/test_sun.py). Needs nothing else of the
planner. For the latitudes of the Salish Sea: where the sun does not rise or set on a day, ValueError.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

# the sun's centre below the horizon, degrees: at sunrise and sunset (its upper edge on the horizon, the air bending
# the light), and at the ends of civil twilight, while shores and marks can still be made out
HORIZON_DEG, CIVIL_TWILIGHT_DEG = 0.833, 6.0


@dataclass(frozen=True)
class SunTimes:
    """A day's sun at a place, in UTC."""
    first_light: datetime      # civil twilight begins
    sunrise: datetime
    sunset: datetime
    last_light: datetime       # civil twilight ends


def sun_times(lat: float, lon: float, day: date) -> SunTimes:
    """The sun's times at a place on a local calendar day."""
    return SunTimes(_at(lat, lon, day, -1, CIVIL_TWILIGHT_DEG), _at(lat, lon, day, -1, HORIZON_DEG),
                    _at(lat, lon, day, 1, HORIZON_DEG), _at(lat, lon, day, 1, CIVIL_TWILIGHT_DEG))


def _at(lat: float, lon: float, day: date, side: int, below_deg: float) -> datetime:
    """When the sun stands below_deg under the horizon, before (side -1) or after (1) the day's noon. The sun is
    taken where it stands at that moment, found in three rounds from noon: taken once a day it is up to 3 min off
    near the equinoxes."""
    la = math.radians(lat)
    noon = datetime(day.year, day.month, day.day, 12, tzinfo=timezone.utc) - timedelta(minutes=4 * lon)
    t = noon
    for _ in range(3):
        declination, equation_min = _sun(t)
        half_day = math.degrees(math.acos((-math.sin(math.radians(below_deg)) - math.sin(la) * math.sin(declination))
                                          / (math.cos(la) * math.cos(declination))))
        t = noon + timedelta(minutes=side * 4 * half_day - equation_min)
    return t


def _sun(t: datetime) -> tuple[float, float]:
    """The sun's declination (radians) and the equation of time (minutes) at a moment."""
    c = ((t - datetime(2000, 1, 1, 12, tzinfo=timezone.utc)) / timedelta(days=1)) / 36525     # Julian centuries
    mean_lon = math.radians((280.46646 + c * (36000.76983 + 0.0003032 * c)) % 360)
    anomaly = math.radians(357.52911 + c * (35999.05029 - 0.0001537 * c))
    ecc = 0.016708634 - c * (0.000042037 + 0.0000001267 * c)
    centre = (math.sin(anomaly) * (1.914602 - c * (0.004817 + 0.000014 * c))
              + math.sin(2 * anomaly) * (0.019993 - 0.000101 * c) + 0.000289 * math.sin(3 * anomaly))
    node = math.radians(125.04 - 1934.136 * c)
    lon = mean_lon + math.radians(centre - 0.00569 - 0.00478 * math.sin(node))                # apparent longitude
    tilt = math.radians(23.439291 - 0.0130042 * c + 0.00256 * math.cos(node))
    y = math.tan(tilt / 2) ** 2
    equation = (y * math.sin(2 * mean_lon) - 2 * ecc * math.sin(anomaly) + 4 * ecc * y * math.sin(anomaly) * math.cos(2 * mean_lon)
                - y * y / 2 * math.sin(4 * mean_lon) - 1.25 * ecc * ecc * math.sin(2 * anomaly))
    return math.asin(math.sin(tilt) * math.sin(lon)), 4 * math.degrees(equation)
