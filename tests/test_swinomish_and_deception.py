"""Swinomish Channel and Deception Pass, the two ways round Fidalgo Island's south end, on their stored records
(.cache/passes.json, bridges.json) and NOAA's charted bridges. What is expected comes from elsewhere: the NOAA harbour
chart and US Coast Pilot 7, chapter 7 (edition 13 DEC 2026, the paragraph named in each case), and NOAA's own tables."""
import dataclasses
from datetime import UTC, datetime, timedelta

import pytest

from tools import common, currents, depth, gates, route, water
from tools.common import distance_m
from tools.units import nm_from_metres
from tools.tides import Tide

NOON = datetime(2027, 3, 2, 20, tzinfo=UTC)            # 12:00 PST
MHW_LA_CONNER = 9.43                                   # NOAA 9448558: MHW 13.93 less MLLW 4.50 ft
MHHW_LA_CONNER = 10.35                                 # 14.85 less 4.50: the higher high water of an ordinary day


def record(name):
    return next(p for p in common.records("passes") if p["name"] == name)


def legs_along(points, kn=6.0, start=NOON):
    """The track through these points as the plan has it: a step every 0.1 nm."""
    out, t = [], start
    for a, b in zip(points, points[1:]):
        nm = nm_from_metres(distance_m(*a, *b))
        n = max(1, round(nm / 0.1))
        steps = []
        for k in range(n):
            steps.append(route.Step(a[0] + (b[0] - a[0]) * k / n, a[1] + (b[1] - a[1]) * k / n, t, nm / n, dt_h=nm / n / kn))
            t += timedelta(hours=nm / n / kn)
        out.append(route.Leg(route.Waypoint(*a), route.Waypoint(*b), common.bearing_deg(*a, *b), nm, steps=steps))
    return out


@pytest.fixture
def crossed(monkeypatch, the_boat):
    """crossed(points, tide, boat): the bridge table of a track, from NOAA's charted bridges and cables and the pilot's."""
    def table(points, tide=MHW_LA_CONNER, boat=the_boat):
        monkeypatch.setattr(depth, "_area", None)
        monkeypatch.setattr(depth, "_query_all", lambda *a, **k: {})
        monkeypatch.setattr(depth, "hazard_layers", lambda: {})
        monkeypatch.setattr(route.tide_mod, "tide_at", lambda la, lo, t: Tide(t, tide, "MLLW", "Test"))
        monkeypatch.setattr(route.tide_mod, "depth_tide", lambda la, lo, t: Tide(t, tide, "MLLW", "Test"))
        monkeypatch.setattr(route.tide_mod, "bridge_datum", lambda la, lo, ref: {ref: MHW_LA_CONNER, "station": "La Conner"})
        legs = legs_along(points)
        for l in legs:
            for c in depth.chart_check(l.a.lat, l.a.lon, l.b.lat, l.b.lon, 3.0).clearances:
                f = 0.5 if c.get("frac") is None else c["frac"]
                l.crossings.append({**c, "lat": l.a.lat + f * (l.b.lat - l.a.lat), "lon": l.a.lon + f * (l.b.lon - l.a.lon)})
        return sorted(route.bridge_table(boat, legs), key=lambda r: r["time"])
    return table


SWINOMISH, DECEPTION = record("Swinomish Channel"), record("Deception Pass")
CHANNEL, PASS = [tuple(p) for p in SWINOMISH["line"]], [tuple(p) for p in DECEPTION["line"]]


# ================================================================ Swinomish Channel: bridges and cables

def test_every_bridge_and_the_lowest_cable_of_the_channel(crossed):
    """¶389: the highway bridge south of La Conner and the twin bridges 75 ft, the railroad swing bridge 8 ft, no cable under 72 ft."""
    rows = crossed(CHANNEL)
    bridges = [(r["name"], round(r["charted_ft"])) for r in rows if r["type"] == "bridge"]
    assert bridges == [("La Conner highway bridge (Swinomish Channel)", 75), ("Swinomish Channel twin highway bridges", 75), ("Swinomish Channel railroad swing bridge", 8)]
    cables = [r["charted_ft"] for r in rows if r["type"] == "cable"]
    assert cables and round(min(cables)) == 72


def test_the_same_bridges_the_other_way(crossed):
    north, south = crossed(CHANNEL), crossed(CHANNEL[::-1])
    assert sorted((r["type"], r["charted_ft"]) for r in north) == sorted((r["type"], r["charted_ft"]) for r in south)
    assert "swing" in next(r["name"] for r in south if r["type"] == "bridge")


@pytest.mark.parametrize("tide, mast, status", [
    (MHW_LA_CONNER, 65, "OK"),                         # 71.9 ft less the 6 ft margin: 0.9 ft over a 65 ft mast
    (MHHW_LA_CONNER, 65, "TOO LOW"),                   # the higher high water of an ordinary day closes it
    (0.0, 65, "OK"), (0.0, 75, "OK"), (0.0, 75.5, "TOO LOW"), (MHW_LA_CONNER, 66, "TOO LOW"), (MHW_LA_CONNER, 50, "OK")])
def test_the_lowest_cable_rules_the_mast(crossed, the_boat, tide, mast, status):
    rows = crossed(CHANNEL, tide, dataclasses.replace(the_boat, air_draft_ft=mast))
    low = min((r for r in rows if r["type"] == "cable"), key=lambda r: r["charted_ft"])
    assert low["status"] == status


@pytest.mark.parametrize("tide", [-3.0, 0.0, MHHW_LA_CONNER])
def test_the_swing_bridge_must_be_open_at_any_tide(crossed, tide):
    """Closed it leaves 8 ft; it stands open until a train approaches (¶389)."""
    row = next(r for r in crossed(CHANNEL, tide) if "swing" in (r["name"] or ""))
    assert row["gap_ft"] < 0 and "open" in row["remark"] and "until a train approaches" in row["remark"]


# ================================================================ Swinomish Channel: water

@pytest.fixture
def water_in(monkeypatch, the_boat):
    """water_in(points, tide(hours after the start)): the shallow passes of the track."""
    def check(points, tide, boat=the_boat, f=route.shallow_pass_check):
        monkeypatch.setattr(route, "_pass_tides", {})
        monkeypatch.setattr(route.tide_mod, "depth_tide", lambda la, lo, t: Tide(t, tide((t - NOON) / timedelta(hours=1)), "MLLW", "La Conner"))
        return f(boat, legs_along(points))
    return check


@pytest.mark.parametrize("line", [CHANNEL, CHANNEL[::-1]], ids=["north", "south"])
@pytest.mark.parametrize("tide, ok", [(1.5, True), (1.4, False), (-3.0, False), (9.0, True)])
def test_the_tide_the_channel_needs(water_in, line, tide, ok):
    """Dredged to 8.5 ft at MLLW (NOAA chart); 6 ft of draft and 4 ft under the keel need 10."""
    [c] = water_in(line, lambda h: tide)
    assert (c["name"], c["least"], c["ok"]) == ("Swinomish Channel", 8.5, ok)
    assert c["tide_need"] == pytest.approx(1.5)


@pytest.mark.parametrize("from_h, to_h, ok", [
    (-2.0, -1.2, True), (-2.0, -0.8, False),           # too low until 48 min before the entrance
    (1.4, 1.6, False),                                 # at the far end only
    (2.3, 2.5, False), (2.8, 4.0, True)])
def test_the_whole_length_of_the_channel_counts(water_in, from_h, to_h, ok):
    """The dredged part ends 9.6 nm on: 1 h 36 min at 6 kn, and an hour's margin at either end. The tide at the entrance is not enough."""
    [c] = water_in(CHANNEL, lambda h: 0.0 if from_h <= h <= to_h else 6.0)
    assert c["ok"] is ok


def test_a_deeper_keel_needs_more_tide(water_in, the_boat):
    [c] = water_in(CHANNEL, lambda h: 2.0, dataclasses.replace(the_boat, draft_ft=7.0))
    assert not c["ok"] and c["tide_need"] == pytest.approx(2.5)


def test_what_the_plan_warns_of(water_in):
    [w] = water_in(CHANNEL, lambda h: 0.5, f=route.shallow_pass_warnings)
    assert "Swinomish Channel" in w and "8.5 ft" in w and "10 ft" in w


@pytest.mark.parametrize("points", [
    [(48.3000, -122.5300), (48.3531, -122.5665), (48.3923, -122.5796)],         # up Skagit Bay to Deception Pass
    PASS, [(48.5300, -122.6000), (48.5300, -122.5200)]], ids=["Skagit Bay", "Deception Pass", "north of Padilla Bay"])
def test_past_the_channel_is_not_through_it(water_in, points):
    assert "Swinomish Channel" not in [c["name"] for c in water_in(points, lambda h: -3.0)]


def test_in_the_channel_she_motors():
    """No room to tack in a dredged channel about 30 m wide."""
    inside = [route.narrow_pass_at(s.lat, s.lon) for l in legs_along(CHANNEL[3:26]) for s in l.steps]
    assert set(inside) == {"Swinomish Channel"}


# ================================================================ Deception Pass: bridge and cables

@pytest.mark.parametrize("tide, mast, ok", [(MHHW_LA_CONNER, 65, True), (13.0, 65, True), (MHW_LA_CONNER, 97, True), (MHW_LA_CONNER, 98, False)])
def test_the_high_bridge(crossed, the_boat, tide, mast, ok):
    """¶343: 144 ft at the centre, 104 ft elsewhere: the lower counts; the cables east of it 150 and 220 ft."""
    rows = crossed(PASS, tide, dataclasses.replace(the_boat, air_draft_ft=mast))
    [bridge] = [r for r in rows if r["type"] == "bridge"]
    assert bridge["name"] == "Deception Pass bridge" and round(bridge["charted_ft"]) == 104
    assert (bridge["status"] == "OK") is ok
    assert sorted(round(r["charted_ft"]) for r in rows if r["type"] == "cable") == [150, 220]


# ================================================================ Deception Pass: the current

# NOAA's half-hourly prediction for PUG1701 on 2027-03-02 UTC, and its own table of slack and maximum for that day
HALF_HOURS = [-1.61, -0.47, 0.65, 1.62, 2.34, 2.8, 3.06, 3.25, 3.45, 3.63, 3.7, 3.51, 2.94, 2.01, 0.85, -0.34, -1.4, -2.25, -2.93, -3.5, -4, -4.41,
              -4.61, -4.51, -4, -3.12, -1.96, -0.72, 0.42, 1.3, 1.88, 2.2, 2.35, 2.4, 2.32, 2.03, 1.41, 0.41, -0.86, -2.21, -3.38, -4.21, -4.65, -4.75,
              -4.65, -4.44, -4.14, -3.7]
TABLE = [("00:42", 0), ("04:55", 3.71), ("07:21", 0), ("11:06", -4.62), ("13:48", 0), ("16:29", 2.4), ("18:40", 0), ("21:27", -4.75)]
FLOOD, EBB = 108.0, 277.0
DAY = datetime(2027, 3, 2, tzinfo=UTC)


@pytest.fixture
def noaa(monkeypatch):
    series = [(DAY + timedelta(minutes=30 * k), v, FLOOD, EBB) for k, v in enumerate(HALF_HOURS)]
    monkeypatch.setattr(currents, "_noaa_series", lambda sid, block, table=False: series if sid == DECEPTION["gate"]["station"] else [])
    monkeypatch.setattr(water, "distance", lambda la, lo, la2, lo2, most=None: distance_m(la, lo, la2, lo2))


def steps(points, hour, course):
    """Along the points, at the middle one at this hour of the day (UTC)."""
    ls = [s for l in legs_along(points) for s in l.steps]
    return [{"lat": s.lat, "lon": s.lon, "course": course, "t": DAY + timedelta(hours=hour, minutes=k - len(ls) // 2)} for k, s in enumerate(ls)]


def clock_h(text):
    return int(text[:2]) + int(text[3:]) / 60


def test_slack_and_maximum_as_noaas_table_has_them(noaa):
    """Within 6 minutes and 0.1 kn, from the half-hourly values."""
    st = gates.station_of("Deception Pass")
    ev = gates.events(currents.station_series(st, DAY, DAY + timedelta(hours=23)), True)
    got = [((e.t - DAY) / timedelta(hours=1), e.kn) for e in ev]
    for when, kn in TABLE:
        t, v = min(got, key=lambda g: abs(g[0] - clock_h(when)))
        assert abs(t - clock_h(when)) * 60 <= (6 if kn == 0 else 20) and v == pytest.approx(abs(kn), abs=0.1)


@pytest.mark.parametrize("hour, course, phase, fair", [
    (5.0, 90, "flood", True), (5.0, 270, "flood", False),      # the flood sets east (108°), into Skagit Bay (¶383)
    (11.0, 90, "ebb", False), (11.0, 270, "ebb", True)])       # the ebb west (277°)
def test_which_way_the_pass_runs(noaa, hour, course, phase, fair):
    [g] = gates.along_route(steps(PASS if course == 90 else PASS[::-1], hour, course))
    assert (g["name"], g["narrow"], g["current"]["phase"], g["current"]["fair"]) == ("Deception Pass", True, phase, fair)
    assert abs(g["current"]["along"]) > 3


def test_the_slacks_either_side(noaa):
    [g] = gates.along_route(steps(PASS, 5.0, 90))
    for got, want in ((g["slack_before"], "00:42"), (g["slack_after"], "07:21")):
        assert abs((datetime.fromisoformat(got) - DAY) / timedelta(hours=1) - clock_h(want)) * 60 <= 6
    assert g["max"]["kind"] == "max flood" and g["max"]["kn"] == pytest.approx(3.7)


SOUTH_PASSAGE = [tuple(p) for p in record("Deception Island south passage")["line"]]


@pytest.mark.parametrize("points, through", [
    (PASS, True), (PASS[::-1], True), (SOUTH_PASSAGE, True),     # its line ends off Gun Point, 0.2 nm from the bridge
    (SOUTH_PASSAGE[:3], False),
    ([(48.38, -122.72), (48.45, -122.72)], False),             # past it in Rosario Strait
    ([(48.3923, -122.5796), (48.3985, -122.5807)], False),     # past its east end, off Ben Ure Spit
], ids=["east", "west", "by the passage south of Deception Island", "only south of Deception Island", "Rosario Strait", "Skagit Bay"])
def test_what_goes_through_the_pass(noaa, points, through):
    assert ("Deception Pass" in [g["name"] for g in gates.along_route(steps(points, 5.0, 90))]) is through


@pytest.mark.parametrize("hour", [0.7, 5.0, 11.0])
def test_every_caution_of_the_pilot_at_any_current(noaa, the_boat, hour):
    gs = gates.along_route(steps(PASS, hour, 90))
    w = next(w for w in route.pass_warnings(the_boat, gs, legs_along(PASS)) if w.startswith("Deception Pass"))
    for quote in ("negotiated at the time of slack", "in excess of 8 knots", "dangerous to all small craft", "favor slightly the north shore", "Canoe Pass, north of Pass Island, is not recommended"):
        assert quote in w


def test_the_passage_south_of_deception_island_has_its_own_caution(the_boat):
    [w] = route.pass_warnings(the_boat, [], legs_along(SOUTH_PASSAGE))
    assert "Northwest Pass, north of Deception Island, is the preferred route" in w


def test_the_current_there_is_the_stations_all_through_the_narrows():
    """The model's mesh is too coarse for the jet: within the gate's half mile the station in the pass times it."""
    name, st, radius = next(g for g in gates.narrow_stations() if g[0] == "Deception Pass")
    assert distance_m(st["lat"], st["lng"], 48.4062, -122.6446) < 200          # NOAA's station lies at the bridge
    narrows = [(48.4062, -122.6499), (48.4062, -122.6446), (48.4059, -122.6400)]
    assert all(distance_m(st["lat"], st["lng"], *p) < radius for p in narrows)
