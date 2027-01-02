"""Water above or below the tide tables: what is worked out of NOAA's forecast and gauges, which place and hour it
counts for, and that a plan only ever becomes more careful by it."""
import json
import math
import struct
import threading
import time
from datetime import datetime, timedelta

import pytest

from tools import currents, route, surge, tides
from tools.common import UTC
from tools.settings import Settings

RUN = datetime(2027, 1, 1, 21, tzinfo=UTC)
HALF = timedelta(minutes=30)
SEATTLE, FRIDAY = surge.GAUGES["9447130"][1:], surge.GAUGES["9449880"][1:]


def half_hours(start, n, f):
    return {start + i * HALF: f(i / 2) for i in range(n)}


def tide(h):
    """A mixed tide: 12.42 h and 24.84 h."""
    return 6 + 4 * math.cos(2 * math.pi * h / 12.42) + 2 * math.cos(2 * math.pi * h / 24.84)


# ================================================================ working it out

def test_the_slow_part_is_the_mean_of_25_hours_around():
    v = list(range(145))
    got = surge.slow_part(v)
    assert got[72] == 72 and got[25] == 25 and got[119] == 119            # the 25 h around each
    assert got[0] == got[24] == 25 and got[144] == got[120] == 119        # the first and last 25 h
    assert surge.slow_part([1.0] * 50) == [] and surge.slow_part([1.0] * 51) == [1.0] * 51


def test_a_tide_the_model_has_a_little_wrong_does_not_come_through():
    """The model's tide 10 % too large and its heights 5.7 ft lower than MLLW, the water 1.5 ft above the tables."""
    model = half_hours(RUN, 145, lambda h: 1.1 * tide(h) - 0.6 + 1.5 - 5.7)
    got = surge.differences(model, -5.7, half_hours(RUN, 200, tide))
    assert len(got) == 145 and all(x == pytest.approx(1.5, abs=0.12) for x in got)


def test_no_difference_where_the_tables_have_a_gap():
    tables = half_hours(RUN, 145, tide)
    del tables[RUN + 7 * HALF]
    assert surge.differences(half_hours(RUN, 145, tide), 0.0, tables) == []


@pytest.mark.parametrize("readings, ref", [(97, -5.7), (72, -5.7), (71, None), (0, None)])
def test_the_models_own_level_is_set_by_the_gauge(readings, ref):
    """The mean step from the readings of two days, with at least 72 of the 97 half-hours read."""
    start = RUN - surge.BACK
    got = surge.reference(half_hours(start, 145, lambda h: tide(h) - 5.7), half_hours(start, readings, tide))
    assert got == (ref and pytest.approx(ref))


@pytest.mark.parametrize("ft, kept", [(1.5, True), (-0.7, True), (4.0, True), (4.1, False), (-4.1, False), (float("nan"), False)])
def test_more_than_was_ever_measured_is_a_fault(ft, kept):
    assert ("a" in surge.without_faults({"a": [0.5, ft]})) is (kept)


def test_a_gauge_far_from_the_others_is_a_fault():
    ok = {"a": [1.5] * 3, "b": [1.2] * 3, "c": [1.7] * 3}
    assert set(surge.without_faults({**ok, "bad": [1.5, 3.3, 1.5]})) == {"a", "b", "c"}
    assert set(surge.without_faults({**ok, "far": [1.5, 2.9, 1.5]})) == {"a", "b", "c", "far"}
    assert set(surge.without_faults({"a": [0.0], "b": [3.0]})) == {"a", "b"}      # of two, who is right is not known


KEPT = {"run": RUN.isoformat(), "ft": {"9447130": [1.0, 2.0, 2.0], "9449880": [-0.5, -0.5, -0.9]}}


@pytest.mark.parametrize("place, hours, ft", [(SEATTLE, 0, 1.0), (SEATTLE, 0.25, 1.5), (SEATTLE, 1, 2.0), (SEATTLE, 1.01, None), (SEATTLE, -0.01, None),
                                              ((48.6, -122.9), 0.75, -0.7), ((46.2, -124.0), 0.5, None)])
def test_the_nearest_gauge_within_the_runs_hours(place, hours, ft):
    got = surge.value_at(KEPT, *place, RUN + timedelta(hours=hours))
    assert got == (ft if ft is None else pytest.approx(ft))


def test_no_gauge_no_difference():
    assert surge.value_at({"run": RUN.isoformat(), "ft": {}}, *SEATTLE, RUN) is None


# ================================================================ only ever the safer height

@pytest.fixture
def water(monkeypatch):
    """water(ft, datum): the table says 5.0 ft, the forecast ft above it."""
    def use(ft, datum="MLLW"):
        monkeypatch.setattr(tides, "tide_at", lambda la, lo, t: tides.Tide(t, 5.0, datum, "S"))
        monkeypatch.setattr(surge, "difference", lambda la, lo, t: ft)
    return use


@pytest.mark.parametrize("ft, under_keel, under_bridge", [(1.5, 5.0, 5.0), (3.0, 5.0, 5.0), (3.5, 5.0, 5.5), (-0.7, 4.3, 5.0), (0.0, 5.0, 5.0)])
def test_less_water_for_depths_more_than_the_margin_has_for_bridges(water, ft, under_keel, under_bridge):
    water(ft)
    d, c = tides.depth_tide(*SEATTLE, RUN), tides.clearance_tide(*SEATTLE, RUN)
    assert (d.height_ft, c.height_ft) == (pytest.approx(under_keel), pytest.approx(under_bridge))
    assert (d.forecast_ft, c.forecast_ft) == (min(0, ft), max(0, ft - 3))


def test_canadian_heights_stay_as_predicted(water):
    for ft in (3.5, -0.7):
        water(ft, "chart datum (LLWLT)")
        assert tides.depth_tide(49.2, -123.9, RUN).height_ft == tides.clearance_tide(49.2, -123.9, RUN).height_ft == 5.0


def test_no_tide_stays_no_tide(monkeypatch):
    monkeypatch.setattr(tides, "tide_at", lambda la, lo, t: None)
    assert tides.depth_tide(*SEATTLE, RUN) is None and tides.clearance_tide(*SEATTLE, RUN) is None


@pytest.mark.parametrize("agency, ft, low", [("NOAA", -0.7, -1.7), ("NOAA", 1.5, -1.0), ("CHS", -0.7, -1.0)])
def test_low_waters_are_the_lower_of_both(monkeypatch, agency, ft, low):
    from tools import water as water_mod
    st = {"id": "1", "name": "S", "lat": 47.6, "lng": -122.3, "agency": agency, "harmonic": True}
    rows = [(RUN + timedelta(hours=h), v) for h, v in ((-30, 9), (-24, 0.5), (-18, 9), (3, 8.0), (9, -1.0), (15, 8.0), (40, 7))]
    monkeypatch.setattr(water_mod, "nearest", lambda *a, **k: (100.0, st, None))
    monkeypatch.setattr(tides, "tide_stations", lambda: [st])
    monkeypatch.setattr(tides, "_noaa", lambda *a: rows)
    monkeypatch.setattr(tides, "_chs", lambda *a: rows)
    monkeypatch.setattr(surge, "difference", lambda la, lo, t: ft)
    [s] = tides.low_waters([(47.6, -122.3)], RUN, RUN + timedelta(hours=24))
    assert [(t, pytest.approx(h)) for t, h in s["lows"]] == [(RUN + timedelta(hours=9), low)]


def test_a_bridge_row_says_how_much_is_forecast(water, monkeypatch, the_boat):
    """75 ft above a high water of 10 ft, tide table 5 ft, less the 6 ft margin: 74 ft of room. Its 3 ft for
    water above the tables take the first 3 ft of the forecast."""
    at = (47.60, -122.45)
    c = {"type": "cable", "name": "Test", "category": None, "clearance_ft": 75, "clearance_m": None, "datum_code": None,
         "chart": "harbour", "lat": at[0], "lon": at[1]}
    a, b = route.Waypoint(47.59, -122.45, "A"), route.Waypoint(47.61, -122.45, "B")
    legs = [route.Leg(a, b, 0.0, 1.2, steps=[route.Step(*at, RUN, 1.2, dt_h=1.0)], crossings=[c])]
    monkeypatch.setattr(tides, "bridge_datum", lambda la, lo, ref: {ref: 10.0, "station": "S"})
    monkeypatch.setattr(route, "bridge_records", lambda: [])
    for ft, room, more in ((1.5, 74.0, 0.0), (3.5, 73.5, 0.5), (-0.7, 74.0, 0.0)):
        water(ft)
        [r] = route.bridge_table(the_boat, legs)
        assert (r["clearance_ft"], r["forecast_ft"]) == (room, more)
        assert any("0.5 ft added to the tide tables" in x for x in route.bridge_lines([r])) is (more > 0)
        assert route._bridges_low(the_boat, [r], legs) == []
    water(0.0)
    [r] = route.bridge_table(the_boat, legs)                       # the departures compared: each with its own forecast
    water(12.0)
    assert route._bridges_low(the_boat, [r], legs) == [f"Test at {route.clock(RUN)} (+0.0 ft)"]


def test_the_note_gives_the_range():
    rows = [{"forecast_ft": x} for x in (1.4, 0.0, 1.6, None)] + [{}]
    assert route.higher_water_note(rows).startswith("Tide: 1.4–1.6 ft added")
    assert route.higher_water_note(rows[1:2]) is None


def test_the_assumptions_name_the_forecast_only_when_used(monkeypatch, the_boat):
    for used in (True, False):
        monkeypatch.setattr(surge, "in_use", lambda: used)
        said = route.assumptions(Settings(the_boat))
        assert any("NOAA's water level forecast" in x for x in said) is used


# ================================================================ from NOAA's servers

@pytest.fixture
def noaa(monkeypatch, tmp_path):
    """NOAA's servers made up: the runs published, the model 5.7 ft below MLLW, water `above` ft over the
    tables from RUN on. asked: what was asked for; down: hosts or gauges that fail."""
    asked, down, above = [], set(), [1.5]
    runs = {RUN, RUN - surge.BACK, RUN - timedelta(hours=6), RUN - timedelta(hours=54)}
    ids = list(surge.GAUGES)

    def level(t):
        return tide((t - RUN) / timedelta(hours=1)) + (above[0] if t >= RUN else 0.0)

    def bytes_(url, *a, **k):
        asked.append(url)
        if "model" in down:
            raise OSError("504")
        name = url.rsplit("/", 1)[-1]
        run = datetime.strptime(name[len("sscofs.t21z."):][:8] + name[8:10], "%Y%m%d%H").replace(tzinfo=UTC)
        ts = [run + i * HALF for i in range(145)]
        cols = [("lon", [surge.GAUGES[g][2] + 360 for g in ids]), ("lat", [surge.GAUGES[g][1] for g in ids]),
                ("time", [(t - currents.EPOCH).total_seconds() for t in ts]),
                ("zeta", [(level(t) - 5.7) / 3.28084 for t in ts for _ in ids])]
        dims = {"lon": "[s = 7]", "lat": "[s = 7]", "time": "[t = 145]", "zeta": "[t = 145][s = 7]"}
        head = "Dataset {\n" + "".join(f"    Float64 {n}{dims[n]};\n" for n, _ in cols) + "} x;\n"
        return head.encode() + b"\nData:\n" + b"".join(struct.pack(">II", len(v), len(v)) + struct.pack(f">{len(v)}d", *v) for _, v in cols)

    def json_(url, p, *a, **k):
        asked.append((p["station"], p["product"]))
        if p["station"] in down or "api" in down:
            raise OSError("down")
        if p["product"] == "water_level":
            t0, n, step, f = datetime.strptime(p["begin_date"], "%Y%m%d %H:%M"), 481, 6, level
        else:
            t0, n, step, f = datetime.strptime(p["begin_date"], "%Y%m%d %H:%M"), 193, 30, lambda t: tide((t - RUN) / timedelta(hours=1))
        rows = [t0.replace(tzinfo=UTC) + timedelta(minutes=step * i) for i in range(n)]
        return {"data" if p["product"] == "water_level" else "predictions": [{"t": f"{t:%Y-%m-%d %H:%M}", "v": f"{f(t):.3f}"} for t in rows] + [{"t": "2027-01-01 00:00", "v": ""}]}
    monkeypatch.setattr(currents, "_day_files", lambda d: {f"sscofs.t{r:%H}z.{r:%Y%m%d}.stations.forecast.nc" for r in runs if r.date() == d.date()})
    monkeypatch.setattr(surge, "http_bytes", bytes_)
    monkeypatch.setattr(surge, "http_json", json_)
    monkeypatch.setattr(surge, "prediction_json", json_)
    monkeypatch.setattr(surge, "now_utc", lambda: RUN + timedelta(hours=3))
    monkeypatch.setattr(surge, "FILE", tmp_path / "surge.json")
    monkeypatch.setattr(surge, "_plan", None)
    return type("N", (), dict(asked=asked, down=down, above=above, runs=runs))


def test_the_whole_way_from_noaas_answers(noaa):
    kept = surge.fetch()
    assert kept["run"] == RUN.isoformat() and set(kept["ft"]) == set(surge.GAUGES)
    assert all(x == pytest.approx(1.5, abs=0.02) for v in kept["ft"].values() for x in v)
    assert json.loads(surge.FILE.read_text()) == kept and len(noaa.asked) == 2 + 2 * len(surge.GAUGES)


def test_a_run_without_the_one_two_days_before_is_passed_over(noaa):
    noaa.runs.discard(RUN - surge.BACK)
    assert surge.newest_run() == RUN - timedelta(hours=6)
    noaa.runs.clear()
    with pytest.raises(LookupError):
        surge.fetch()


def test_gauges_that_fail_are_left_out(noaa):
    noaa.down.update(["9447130", "9446484"])
    assert set(surge.fetch()["ft"]) == set(surge.GAUGES) - {"9447130", "9446484"}
    noaa.down.add("api")
    with pytest.raises(LookupError):
        surge.fetch()


def test_a_station_list_moved_about_is_no_gauge(noaa, monkeypatch):
    """The model's point must lie within 1 km of the gauge."""
    monkeypatch.setitem(surge.GAUGES, "9447130", ("Seattle", 47.62, -122.3393))
    real = surge.http_bytes
    shift = {"9447130": ("Seattle", 47.6026, -122.3393)}

    def at_the_old_place(url, *a, **k):
        now = surge.GAUGES["9447130"]
        surge.GAUGES["9447130"] = shift["9447130"]
        try:
            return real(url)
        finally:
            surge.GAUGES["9447130"] = now
    monkeypatch.setattr(surge, "http_bytes", at_the_old_place)
    assert "9447130" not in surge._model(RUN) and len(surge._model(RUN)) == 6


# ================================================================ in a plan

def test_without_a_plan_the_tables_alone(noaa):
    surge.fetch()
    assert surge.difference(*SEATTLE, RUN + timedelta(hours=5)) == 0.0


def keep(hours_old, ft=0.8):
    surge.FILE.write_text(json.dumps({"run": (RUN + timedelta(hours=3 - hours_old)).isoformat(), "ft": {"9447130": [ft] * 145}}))


def test_a_recent_forecast_kept_is_used_and_nothing_asked(noaa):
    keep(9)
    surge.start()
    assert surge.difference(*SEATTLE, RUN + timedelta(hours=5)) == 0.8 and surge._plan.thread is None


def test_an_older_one_serves_at_once_while_the_next_is_fetched(noaa, monkeypatch):
    keep(10)
    gate = threading.Event()
    real = surge.fetch
    monkeypatch.setattr(surge, "fetch", lambda: gate.wait(5) and real())
    surge.start()
    t0 = time.monotonic()
    assert surge.difference(*SEATTLE, RUN + timedelta(hours=5)) == 0.8 and time.monotonic() - t0 < 1
    gate.set()
    surge._plan.thread.join(10)
    assert surge.difference(*SEATTLE, RUN + timedelta(hours=5)) == 0.8              # one plan, one forecast
    surge.start()                                                                    # the next plan has the new one
    assert surge.difference(*SEATTLE, RUN + timedelta(hours=5)) == pytest.approx(1.5, abs=0.02)


@pytest.mark.parametrize("kept", [None, 25, "broken"])
def test_with_nothing_recent_the_plan_waits_for_the_fetch(noaa, kept):
    if kept == 25:
        keep(25)
    elif kept:
        surge.FILE.write_text("{")
    surge.start()
    assert surge.difference(*SEATTLE, RUN + timedelta(hours=5)) == pytest.approx(1.5, abs=0.02)


def test_a_slow_server_is_waited_for_once_then_the_tables(noaa, monkeypatch):
    gate = threading.Event()
    monkeypatch.setattr(surge, "fetch", lambda: gate.wait(10))
    monkeypatch.setattr(surge, "WAIT_S", 0.2)
    surge.start()
    t0 = time.monotonic()
    assert [surge.difference(*SEATTLE, RUN) for _ in range(20)] == [0.0] * 20 and 0.15 < time.monotonic() - t0 < 2
    gate.set()


def test_a_server_down_leaves_the_tables(noaa, capsys):
    noaa.down.add("model")
    surge.start()
    assert not surge.in_use()
    assert surge.difference(*SEATTLE, RUN) == 0.0 and "the tide tables" in capsys.readouterr().err


def test_kept_fresh_while_the_background_download_runs(noaa, monkeypatch):
    """Asked for when due only, a failure tried again at the next look, until asked to stop."""
    from tools import prime
    looks, lines = [], []
    monkeypatch.setattr(prime.BACKGROUND_JOB, "stop_asked", lambda: len(looks) >= 3)
    noaa.down.add("model")

    def wait(s):
        looks.append((s, len(noaa.asked)))
        noaa.down.clear()
    prime._levels_ahead(lines.append, wait)
    assert len(lines) == 2 and "not had" in lines[0] and "2027-01-01T21:00" in lines[1]
    assert looks[1][1] == looks[2][1] and looks[0][0] == 1800                         # the third look: kept, not due
