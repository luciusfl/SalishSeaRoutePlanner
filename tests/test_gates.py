"""The tidal gates: which ones a track goes through, the slack either side and the strongest current between, and what
the plan says of them. The made-up current is 4 kn x sin: slack every 6 h from midnight UTC, flood first, its maximum
3 h after each slack; so every expected value follows from the clock."""
import math
from datetime import UTC, datetime, timedelta

import pytest

from tools import currents, gates, route, water
from tools.common import LOCAL_TZ, distance_m

DAY = datetime(2027, 3, 2, tzinfo=UTC)
AT = (48.40, -122.64)
FLOOD = 90.0


def h(x):
    return DAY + timedelta(hours=x)


@pytest.fixture
def sea(monkeypatch):
    """sea(gates, rows, agency): passes at AT (or given) of a radius in nm, with the made-up current unless rows is given."""
    def use(gs=(("The Narrows", AT, 0.5),), rows=None, agency="NOAA", top=4.0, late=0.0):
        sts = {n: {"id": n, "name": n, "agency": agency, "lat": at[0], "lng": at[1]} for n, at, _ in gs}
        speed = lambda t: top * math.sin(2 * math.pi * (t - DAY - timedelta(hours=late)) / timedelta(hours=12))

        def noaa(sid, block, table=False):
            t0 = currents._BLOCK_EPOCH + timedelta(days=block * currents.BLOCK_DAYS)
            ts = [t0 + timedelta(minutes=30 * k) for k in range(currents.BLOCK_DAYS * 48 + 3)]
            return rows if rows is not None else [(t, round(speed(t), 6), FLOOD, FLOOD + 180) for t in ts]
        monkeypatch.setattr(currents, "_noaa_series", noaa)
        monkeypatch.setattr(currents, "_chs_series", lambda sid, b: [(t, abs(v), f if v >= 0 else e) for t, v, f, e in noaa(sid, b)])
        monkeypatch.setattr(gates, "GATES", [(n, n, r) for n, _, r in gs])
        monkeypatch.setattr(gates, "_station", sts.get)
        monkeypatch.setattr(water, "distance", lambda la, lo, la2, lo2, most=None: distance_m(la, lo, la2, lo2))
    return use


def track(at_station=7.0, lat=AT[0], lon=AT[1], course=FLOOD, n=5):
    """Eastward past the station, one step an hour, there at h(at_station)."""
    return [{"lat": lat, "lon": lon + 0.05 * (k - n // 2), "t": h(at_station + k - n // 2), "course": course} for k in range(n)]


def iso(s):
    return datetime.fromisoformat(s)


# ================================================================ through the gate

@pytest.mark.parametrize("hour, before, after, top, kind", [(1, 0, 6, 3, "max flood"), (5, 0, 6, 3, "max flood"), (7, 6, 12, 9, "max ebb"), (11.5, 6, 12, 9, "max ebb")])
def test_the_slacks_either_side_and_the_maximum_between(sea, hour, before, after, top, kind):
    sea()
    [g] = gates.along_route(track(hour))
    near = lambda s, x: abs(iso(s) - h(x)) <= timedelta(minutes=2)
    assert near(g["slack_before"], before) and near(g["slack_after"], after) and near(g["max"]["t"], top)
    assert (g["max"]["kind"], g["max"]["kn"], g["narrow"]) == (kind, 4.0, True) and iso(g["t"]) == h(hour)


@pytest.mark.parametrize("hour, course, kn, phase, along", [
    (1, FLOOD, 2.0, "flood", 2.0), (1, FLOOD + 180, 2.0, "flood", -2.0),             # sin 30 degrees: half of 4 kn
    (7, FLOOD, 2.0, "ebb", -2.0), (7, FLOOD + 180, 2.0, "ebb", 2.0), (3, FLOOD + 90, 4.0, "flood", 0.0)])
def test_the_current_at_passing(sea, hour, course, kn, phase, along):
    sea()
    c = gates.along_route(track(hour, course=course))[0]["current"]
    assert (c["kn"], c["phase"], c["along"] + 0.0) == (kn, phase, along) and (c["fair"] is (along >= 0) or along == 0)


def test_a_canadian_station_names_no_flood_or_ebb(sea):
    sea(agency="CHS")
    [g] = gates.along_route(track(7))
    assert g["max"]["kind"] == "max" and g["current"]["phase"] == "" and g["current"]["kn"] == 2.0


def test_the_slacks_of_the_local_day_are_for_a_narrow_pass_only(sea):
    """In March midnight UTC is 16:00 PST: the slacks of a local day are at 04:00, 10:00, 16:00 and 22:00."""
    sea((("The Narrows", AT, 0.5), ("The Strait", AT, 1.5)))
    narrow, wide = gates.along_route(track(7))
    assert [f"{iso(s).astimezone(LOCAL_TZ):%d %H:%M}" for s in narrow["slacks"]] == ["01 04:00", "01 10:00", "01 16:00", "01 22:00"]
    assert wide["slacks"] is None and not wide["narrow"]
    sea(late=2.5)                                                 # slack at 00:30, and at 00:30 of the next day: not listed
    assert [f"{iso(s).astimezone(LOCAL_TZ):%d %H:%M}" for s in gates.along_route(track(7))[0]["slacks"]] == ["01 00:30", "01 06:30", "01 12:30", "01 18:30"]


# ================================================================ which gates

@pytest.mark.parametrize("off_nm, through", [(0.0, True), (0.45, True), (0.55, False), (3.0, False)])
def test_only_within_its_radius(sea, off_nm, through):
    sea()
    assert bool(gates.along_route(track(7, lat=AT[0] + off_nm / 60))) is through


def test_not_from_the_far_side_of_a_point(sea, monkeypatch):
    """Within the radius as the crow flies, but not by water."""
    sea()
    monkeypatch.setattr(water, "distance", lambda *a: None)
    assert gates.along_route(track(7)) == []


def test_in_the_order_of_passing(sea):
    sea((("Last", (AT[0], AT[1] + 0.10), 0.5), ("First", (AT[0], AT[1] - 0.10), 0.5), ("Second", AT, 0.5)))
    got = gates.along_route(track(7))
    assert [g["name"] for g in got] == ["First", "Second", "Last"] and [iso(g["t"]) for g in got] == [h(5), h(7), h(9)]
    assert gates.along_route([]) == [] and not any("_i" in g for g in got)


def test_a_gate_whose_station_gives_nothing_stays_in_the_plan(sea, the_boat, monkeypatch):
    """It was left out, and with it the pilots' cautions for the pass (Deception Pass: at the time of slack)."""
    sea(rows=[])
    [g] = gates.along_route(track(7))
    assert g["current"] is g["max"] is g["slack_before"] is g["slack_after"] is g["slacks"] is None and iso(g["t"]) == h(7)
    assert gates.lines([g])[4].count("–") == 4
    monkeypatch.setattr(route, "pass_records", lambda: [{"name": "The Narrows", "gate": {}, "cautions": [CAUTION("always"), CAUTION("strong", "Strong it is")]}])
    [w] = route.pass_warnings(the_boat, [g], [])
    assert "current not known, taken as 0 in the times of this plan; no prediction of its slack" in w and "Mind it" in w and "Strong it is" in w


def test_a_pass_without_a_prediction_never_shows_the_models_current(sea, the_boat, monkeypatch):
    """With the CHS server down a plan told 0.4 kn in Dodd Narrows, SSCOFS's, for the 3.8 kn of the CHS's own prediction:
    its mesh is too coarse for the jet (the user's decision of 2026-12-20), so there it is no stand-in for the station."""
    sea(rows=[])
    model = lambda qs: [currents.Current(t, 0.4, 90.0, "SSCOFS run") for _, _, t in qs]
    monkeypatch.setattr(currents, "currents_at", model)
    st = {"id": "The Narrows", "name": "The Narrows", "agency": "NOAA", "lat": AT[0], "lng": AT[1]}
    monkeypatch.setattr(currents, "pass_station", lambda la, lo: (st, 0.0) if abs(lo - AT[1]) < 0.01 else None)
    ts = track(7)
    got = route.plan_currents([(s["lat"], s["lon"], s["t"]) for s in ts])
    assert [c and c.speed_kn for c in got] == [0.4, 0.4, None, 0.4, 0.4]
    leg = route.Leg(route.Waypoint(*AT, "A"), route.Waypoint(AT[0], AT[1] + 0.1, "B"), 90, 5, steps=[
        route.Step(s["lat"], s["lon"], s["t"], 1.0, dt_h=1.0, cur_speed=c and c.speed_kn, cur_set=c and c.set_deg, cur_along=0.4 if c else 0.0,
                   cur_source=c.source if c else "none") for s, c in zip(ts, got)])
    [g] = route.tidal_gates([leg])
    assert g["current"] is None and gates.current_text(g) == "–"
    monkeypatch.setattr(route, "pass_records", lambda: [])                          # said even where the pilots give no caution
    [w] = route.pass_warnings(the_boat, [g], [leg])
    assert w.startswith("The Narrows (") and w.endswith("current not known, taken as 0 in the times of this plan; no prediction of its slack: look it up before leaving.")
    assert route.no_current_note([leg]) == []                                       # once is enough
    assert route.tidal_gates(legs(speed=0.4))[0]["current"] is None                 # passed just outside the station's radius


def test_a_wide_gate_keeps_the_models_current(sea, monkeypatch):
    sea((("The Strait", AT, 2.0),), rows=[])
    steps = [route.Step(s["lat"], s["lon"], s["t"], 1.0, cur_speed=1.4, cur_set=90.0, cur_along=1.4, cur_source="SSCOFS run") for s in track(7)]
    [g] = route.tidal_gates([route.Leg(route.Waypoint(*AT), route.Waypoint(AT[0], AT[1] + 0.1), 90, 5, steps=steps)])
    assert g["current"]["kn"] == 1.4


# ================================================================ in words

def gate(kn=1.2, along=1.1, phase="flood", **more):
    return {"name": "The Narrows", "t": h(7).isoformat(), "slack_before": h(6).isoformat(), "slack_after": h(12).isoformat(),
            "current": {"kn": kn, "set": 90, "along": along, "phase": phase, "fair": along >= 0},
            "max": {"kind": "max flood", "t": h(9).isoformat(), "kn": 3.9}, **more}


@pytest.mark.parametrize("g, text", [
    (gate(), "flood 1.2 kn, fair (+1.1 kn along)"), (gate(along=-1.1, phase="ebb"), "ebb 1.2 kn, foul (-1.1 kn along)"),
    (gate(phase=""), "1.2 kn, fair (+1.1 kn along)"), (gate(kn=0.2, along=0.2), "slack (0.2 kn)"), (gate(kn=0.3, along=-0.3), "flood 0.3 kn, foul (-0.3 kn along)"),
    (gate(current=None), "–")])
def test_the_current_in_words(g, text):
    assert gates.current_text(g) == text


def test_the_table(sea):
    assert gates.lines([]) == []
    row = gates.lines([gate()])[-1]
    assert row == "| The Narrows | 22:00 PST | 23:00 PST | flood 1.2 kn, fair (+1.1 kn along) | flood 3.9 kn at 01:00 PST | 04:00 PST |"
    assert gates.max_text(gate(max={"kind": "max", "t": h(9).isoformat(), "kn": 3.9})) == "3.9 kn at 01:00 PST" and gates.max_text(gate(max=None)) == "–"


# ================================================================ in the plan

def CAUTION(when, quote="Mind it", **more):
    return {"when": when, "quote": quote, "source": {"doc": "CP7", "chapter": "7", "para": 344}, **more}


def legs(speed=1.9, sets=80.0, along=1.8, hour=7):
    a, b = route.Waypoint(*AT, "A"), route.Waypoint(AT[0], AT[1] + 0.1, "B")
    return [route.Leg(a, b, FLOOD, 4.0, steps=[route.Step(s["lat"], s["lon"], s["t"], 1.0, dt_h=1.0, cur_speed=speed, cur_set=sets, cur_along=along)
                                               for s in track(hour)])]


def test_one_figure_for_the_current_throughout_the_plan(sea):
    """The user's rule: the gate gives the current the plan was timed with, flood or ebb by the station."""
    sea()
    c = route.tidal_gates(legs())[0]["current"]
    assert (c["kn"], c["set"], c["along"], c["phase"], c["fair"]) == (1.9, 80, 1.8, "flood", True)
    assert route.tidal_gates(legs(sets=260.0, along=-1.8))[0]["current"]["phase"] == "ebb"
    sea(agency="CHS")
    assert route.tidal_gates(legs())[0]["current"]["phase"] == ""
    assert route.tidal_gates(legs(speed=None))[0]["current"]["kn"] == 2.0         # timed without a current: the station's


@pytest.mark.parametrize("top, radius, critical", [(4.0, 0.5, True), (3.1, 0.5, True), (2.9, 0.5, False), (4.0, 1.5, False)])
def test_a_critical_pass_is_narrow_and_runs_3_kn(sea, top, radius, critical):
    sea((("The Narrows", AT, radius),), top=top)
    assert bool(route.critical_passes(legs())) is critical


@pytest.mark.parametrize("hour, miss, slack", [(7, 60, 6), (8.9, 174, 6), (9.1, 174, 12), (11.5, 30, 12)])
def test_the_minutes_from_the_nearer_slack(sea, hour, miss, slack):
    sea()
    [g] = route.critical_passes(legs(hour=hour))
    assert g["miss"] == pytest.approx(miss, abs=2) and abs(iso(g["slack"]) - h(slack)) <= timedelta(minutes=2)
    assert g["kn"] == pytest.approx(4 * abs(math.sin(math.radians(30 * hour))), abs=0.1)


def test_a_current_not_known_is_never_near_slack():
    assert route.over_slack_kn([{"kn": 0.9}, {"kn": 1.0}]) == 0 and route.over_slack_kn([{"kn": 0.5}, {"kn": 2.5}]) == 1.5
    assert route.over_slack_kn([{"kn": None}]) > 50 and route.over_slack_kn([]) == 0


# ================================================================ the pilots' cautions

@pytest.mark.parametrize("when, current, said", [
    ("always", gate(kn=0.0)["current"], True), ("always", None, True),
    ("strong", gate(kn=2.0)["current"], True), ("strong", gate(kn=1.9)["current"], False), ("strong", None, True),
    ("ebb", gate(kn=1.0, phase="ebb")["current"], True), ("ebb", gate(kn=0.9, phase="ebb")["current"], False),
    ("ebb", gate(kn=3.0, phase="flood")["current"], False), ("flood", gate(kn=3.0, phase="flood")["current"], True),
    ("ebb", gate(kn=2.0, phase="")["current"], True), ("ebb", gate(kn=1.9, phase="")["current"], False), ("flood", None, True)])
def test_when_a_caution_applies(the_boat, monkeypatch, when, current, said):
    """A Canadian station names no phase: there an ebb or flood counts as a strong current does."""
    monkeypatch.setattr(route, "pass_records", lambda: [{"name": "The Narrows", "gate": {}, "cautions": [CAUTION(when)]}])
    assert bool(route.pass_warnings(the_boat, [gate(current=current)], [])) is said


def test_a_caution_reads_against_this_passage(the_boat, monkeypatch):
    monkeypatch.setattr(route, "pass_records", lambda: [{"name": "The Narrows", "gate": {}, "cautions": [CAUTION("always")]}])
    assert route.pass_warnings(the_boat, [gate()], []) == [
        "The Narrows (23:00 PST): flood 1.2 kn, fair (+1.1 kn along); slack 22:00 PST and 04:00 PST. “Mind it.” (Coast Pilot 7, chapter 7, ¶344)"]
    assert route.pass_warnings(the_boat, [gate(name="Elsewhere")], []) == [] == route.pass_warnings(the_boat, None, [])


def test_a_caution_for_sailing_is_not_for_a_powerboat(the_boat, monkeypatch):
    from dataclasses import replace
    monkeypatch.setattr(route, "pass_records", lambda: [{"name": "The Narrows", "gate": {}, "cautions": [CAUTION("always", sail_only=True)]}])
    power = replace(the_boat, boat_type="powerboat")
    assert power.power and route.pass_warnings(the_boat, [gate()], []) and not route.pass_warnings(power, [gate()], [])


@pytest.mark.parametrize("where, said", [({"in_pass": "The Gut"}, True), ({}, True), ({"lat": 48.5}, False)])
def test_a_pass_without_a_station_by_its_line_or_its_area(the_boat, monkeypatch, where, said):
    ring = [[-122.645, 48.395], [-122.635, 48.395], [-122.635, 48.405], [-122.645, 48.405], [-122.645, 48.395]]
    rec = {"name": "The Gut", "cautions": [CAUTION("always"), CAUTION("strong", "Not said")]} | ({} if "in_pass" in where else {"areas": [[ring]]})
    monkeypatch.setattr(route, "pass_records", lambda: [rec])
    step = route.Step(*AT, h(7), 1.0, dt_h=1.0)
    for k, v in where.items():
        setattr(step, k, v)
    got = route.pass_warnings(the_boat, [], [route.Leg(route.Waypoint(*AT), route.Waypoint(*AT), 0, 1, steps=[step])])
    assert got == (["The Gut (23:00): “Mind it.” (Coast Pilot 7, chapter 7, ¶344)"] if said else [])


def test_where_a_quote_stands():
    src = lambda doc, ch, p: {"when": "always", "quote": f"Say {p}.", "source": {"doc": doc, "chapter": ch, "para": p}}
    assert route._quotes([src("CP7", "7", 344), src("CP7", "7", 345)]).endswith("(Coast Pilot 7, chapter 7, ¶344–345)")
    assert route._quotes([src("CP7", "7", 344), src("CP7", "7", 351)]).endswith("¶344, 351)")
    assert route._quotes([src("local", "", 0), src("PAC 201", "PAC201-10", 5)]) == "Say 0. (planner's note) “Say 5.” (PAC 201, chapter 10, ¶5)"
