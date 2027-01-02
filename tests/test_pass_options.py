"""The ways through a shallow pass reached with too little water (the user, 2026-12-23): leave earlier, motor from the
start, or anchor near it for the night. The made-up pass: reached 2 h after leaving, 1.5 ft of tide needed."""
from datetime import UTC, datetime, timedelta

import pytest

from tools import common, route, settings
from tools.common import LOCAL_TZ
from tools.tides import Tide

WPS = [route.Waypoint(47.60, -122.45, "A"), route.Waypoint(47.70, -122.45, "B")]
PASS_AT = (47.65, -122.45)
RING = [[-122.452, 47.648], [-122.448, 47.648], [-122.448, 47.652], [-122.452, 47.652], [-122.452, 47.648]]


def at(hh, mm=0, day=1):
    return datetime(2027, 3, day, hh, mm, tzinfo=LOCAL_TZ).astimezone(UTC)


@pytest.fixture
def options(monkeypatch, the_boat):
    """options(tide(local hour of 1 March), ...): the notes for a departure at 10:00, motoring taking `motor` h to the pass."""
    def use(tide, depart=at(10), motor=1.0, now=at(0), anchor=None):
        def legs(d, h):
            return [route.Leg(*WPS, 0.0, 6.0, steps=[route.Step(47.60, -122.45, d, 3.0, dt_h=h), route.Step(*PASS_AT, d + timedelta(hours=h), 3.0, dt_h=h)])]
        monkeypatch.setattr(route, "pass_records", lambda: [{"name": "The Gut", "least_depth_ft": 8.5, "areas": [[RING]]}])
        monkeypatch.setattr(route, "_pass_tides", {})
        monkeypatch.setattr(route, "now_utc", lambda: now)
        monkeypatch.setattr(route, "timed", lambda cfg, wps, d: legs(d, 2.0))
        monkeypatch.setattr(route, "build_legs", lambda wps: [route.Leg(*WPS, 0.0, 6.0)])

        def simulate(cfg, ls, d, *a, **k):
            assert cfg.motor_below > 100                         # in any wind
            ls[0].steps = legs(d, motor)[0].steps
        monkeypatch.setattr(route, "simulate", simulate)
        monkeypatch.setattr(route.tide_mod, "tide_at", lambda la, lo, t: Tide(t, tide((t - at(0)) / timedelta(hours=1)), "MLLW", "Test"))
        return route.pass_options(settings.Settings(the_boat), WPS, legs(depart, 2.0), depart, anchor)
    return use


def low(a, b):
    return lambda h: 0.0 if a <= h <= b else 5.0


def test_deep_enough_needs_no_way_round(options):
    assert options(lambda h: 5.0) == []


def test_leave_earlier_the_latest_that_gets_through(options):
    """Too low from 11:30: the pass must be reached an hour before, so by 10:20 to the 10 min; leaving 08:00 is the
    first half hour tried that does (10:00 at the pass)."""
    first, motor = options(low(11.5, 16), motor=2.5)
    assert first.startswith("The Gut is too shallow when Chance reaches it (12:00, tide +0.0 ft; it needs +1.5 ft). Leave by 08:00 PST: through The Gut 10:00")
    assert "with enough water, ETA Mon 01 Mar, 12:00 PST." in first
    assert "from the start does not help: The Gut is reached at 12:30, still with too little water (tide +0.0 ft)." in motor


def test_before_sunrise_it_says_so(options):
    assert "Leave by 06:00 PST, 50 min before sunrise: through The Gut 08:00" in options(low(9.4, 16))[0]


def test_motoring_from_the_start(options):
    """Too low from 13:10: at noon within the hour's margin not, at 11:00 (motoring) it is clear."""
    got = options(low(12.9, 20), motor=1.0)
    assert any(n.startswith("Or motor at ") and "through The Gut 11:00" in n for n in got)


def test_no_earlier_departure_helps(options):
    assert "Leaving up to 8 h earlier does not get through it with enough water." in options(low(0, 16))[0]


def test_too_late_to_leave_early(options):
    assert "It is too late now to leave early enough to get through it." in options(low(11.5, 16), now=at(9, 30))[0]


def anchorage(name="Snug Cove", rating="good", nm=2.0, abeam=at(11)):
    return {"name": name, "link": "https://x", "rating": rating, "lat": PASS_AT[0] - nm / 60, "lon": PASS_AT[1], "abeam": abeam.isoformat()}


@pytest.mark.parametrize("found, name", [
    ([anchorage()], "Snug Cove"), ([anchorage(), anchorage("Great Cove", "great", 4.0)], "Great Cove"), ([anchorage(), anchorage("Near Cove", nm=1.0)], "Near Cove"),
    ([anchorage(rating="acceptable")], None), ([anchorage(nm=5.5)], None), ([anchorage(abeam=at(15))], None), (None, None)])
def test_anchor_near_it_for_the_night(options, found, name):
    """Well sheltered, within 5 nm and before the pass; through from the first time after sunrise with the water staying."""
    got = [n for n in options(lambda h: 0.0 if h <= 33.1 else 5.0, anchor={"offered": found} if found else None) if "anchor overnight" in n]
    if name is None:
        assert got == []
    else:
        [n] = got
        assert f"[{name}](https://x)" in n and "go through it from Tue 09:08 PST" in n and "stays above +1.5 ft while passing" in n


def test_no_water_the_next_morning_either(options):
    assert not any("anchor overnight" in n for n in options(lambda h: 0.0, anchor={"offered": [anchorage()]}))
