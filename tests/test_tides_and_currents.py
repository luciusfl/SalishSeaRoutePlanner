"""Heights between the published tides, and slack and strongest current out of a series."""
import math
from datetime import UTC, datetime, timedelta

import pytest

from tools import gates, tides

T0 = datetime(2027, 3, 1, tzinfo=UTC)


def h(hours):
    return T0 + timedelta(hours=hours)


HILO = [(h(0), 10.0), (h(6), -2.0), (h(12), 8.0)]


@pytest.mark.parametrize("hours, feet", [(0, 10.0), (3, 4.0), (6, -2.0), (9, 3.0), (12, 8.0), (1.5, 4 + 6 * math.cos(math.pi / 4))])
def test_between_high_and_low_water(hours, feet):
    assert tides._cosine(HILO, h(hours)) == pytest.approx(feet)


def test_between_six_minute_heights():
    assert tides._linear([(h(0), 1.0), (h(0.1), 2.0)], h(0.025)) == pytest.approx(1.25)


@pytest.mark.parametrize("between", [tides._cosine, tides._linear])
def test_no_height_outside_the_predictions(between):
    assert between(HILO, h(-0.1)) is None
    assert between(HILO, h(12.1)) is None
    assert between([], h(0)) is None


def test_slack_and_strongest_current():
    """A current of 4 kn at its strongest, slack every 6 h from 01:00, given every 30 min."""
    series = [(h(k / 2), 4 * math.sin(math.pi * (k / 2 - 1) / 6), 90.0) for k in range(28)]
    ev = gates.events(series, noaa=True)
    slacks = [e.t for e in ev if e.kind == "slack"]
    assert [round((t - T0).total_seconds() / 3600, 2) for t in slacks] == [1.0, 7.0, 13.0]
    peaks = [e for e in ev if e.kind.startswith("max") and h(1) < e.t < h(13)]
    assert [e.kind for e in peaks] == ["max flood", "max ebb"]
    for e, at in zip(peaks, (4, 10)):
        assert abs(e.t - h(at)) < timedelta(minutes=2)
        assert e.kn == pytest.approx(4.0, abs=0.02)


@pytest.fixture
def stations(monkeypatch):
    """stations(name=...): the tide stations in order of distance, each "ok", "down" (its server fails)
    or "empty" (it answers without predictions). Every one has a low water of 1 ft at 06:00 UTC."""
    from tools import water

    def use(**state):
        ids = list(state)
        listed = [{"id": n, "name": n, "lat": 48.0 + i / 100, "lng": -123.0, "agency": "CHS", "harmonic": True} for i, n in enumerate(ids)]

        def predictions(sid, t0, t1):
            if state[sid] == "down":
                raise LookupError("HTTP 503")
            if state[sid] == "empty":
                raise tides.NoPredictions(sid)
            n = int((t1 - t0) / timedelta(minutes=30)) + 1
            return [(t, 5 - 4 * math.cos(math.pi * ((t - h(6)) / timedelta(hours=6)))) for t in (t0 + timedelta(minutes=30 * k) for k in range(n))]
        monkeypatch.setattr(tides, "tide_stations", lambda: listed)
        monkeypatch.setattr(tides, "_chs", predictions)
        monkeypatch.setattr(tides, "_failed", set())
        monkeypatch.setattr(tides, "_empty", set())
        monkeypatch.setattr(water, "nearest", lambda items, la, lo, m, ok=None, kind=None:
                            next(((1000.0, s, 1000.0) for s in items if ok is None or ok(s)), None))
    return use


@pytest.mark.parametrize("first", ["down", "empty"])
def test_the_tide_comes_from_the_next_station(stations, first):
    stations(near=first, far="ok")
    t = tides.tide_at(48.0, -123.0, h(6))
    assert t.height_ft == pytest.approx(1.0) and "far" in t.station and "near gave no prediction" in t.station


def test_no_tide_when_no_station_answers(stations):
    stations(near="down", far="down")
    assert tides.tide_at(48.0, -123.0, h(6)) is None


def test_low_waters_pass_over_an_empty_station_but_not_a_failed_one(stations):
    stations(near="empty", far="ok")
    assert [(s["station"], [t for t, _ in s["lows"]]) for s in tides.low_waters([(48.0, -123.0)], h(2), h(12))] == [("far", [h(6)])]
    stations(near="down", far="ok")              # its tide exists: another station's must not pass for it
    assert tides.low_waters([(48.0, -123.0)], h(2), h(12)) == []
