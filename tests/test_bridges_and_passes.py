"""Room under a bridge or cable, and water in a shallow pass, at the time the boat is there."""
from datetime import UTC, datetime, timedelta

import pytest

from tools import route
from tools.tides import Tide

NOON = datetime(2027, 3, 1, 20, tzinfo=UTC)      # 12:00 PST
AT = (47.60, -122.45)


def leg(crossings=(), hours=1.0):
    a, b = route.Waypoint(47.59, -122.45, "A"), route.Waypoint(47.61, -122.45, "B")
    step = route.Step(*AT, NOON, 1.2, dt_h=hours)
    return route.Leg(a, b, 0.0, 1.2, steps=[step], crossings=list(crossings))


def crossing(feet, kind="cable", **more):
    return {"type": kind, "name": "Test", "category": None, "clearance_ft": feet, "clearance_m": None, "datum_code": None,
            "chart": "harbour", "lat": AT[0], "lon": AT[1], **more}


@pytest.fixture
def under(monkeypatch, the_boat):
    """under(charted, tide): the bridge table's row for one crossing; the high water it is charted
    from is 10 ft above the datum."""
    def row(charted, tide, datum="MLLW", record=None, blocked=None, kind="cable", **more):
        monkeypatch.setattr(route.tide_mod, "tide_at",
                            lambda la, lo, t: None if tide is None else Tide(t, tide, datum, "Test"))
        monkeypatch.setattr(route.tide_mod, "bridge_datum", lambda la, lo, ref: {ref: 10.0, "station": "Test"})
        monkeypatch.setattr(route, "bridge_records", lambda: [])
        monkeypatch.setattr(route, "_bridge_record", lambda records, g: record)
        monkeypatch.setattr(route, "_no_passage_record", lambda records, g: blocked)
        return route.bridge_table(the_boat, [leg([crossing(c, kind, **more) for c in (charted if isinstance(charted, list) else [charted])])])[0]
    return row


@pytest.mark.parametrize("charted, tide, room, status", [
    (75, 10.0, 69.0, "OK"),                      # at the high water it is charted from: only the 6 ft margin off
    (75, 2.0, 77.0, "OK"),                       # lower water, more room
    (75, 13.0, 66.0, "OK"),
    (75, 14.0, 65.0, "TOO LOW"),                 # exactly the air draft is not enough
    (75, 15.0, 64.0, "TOO LOW"),                 # higher water, less room
    (65, 10.0, 59.0, "TOO LOW"),                 # charted as high as the mast: the margin is missing
])
def test_room_at_the_tide_of_passing(under, charted, tide, room, status):
    r = under(charted, tide)
    assert (r["clearance_ft"], r["status"]) == (room, status)
    assert r["gap_ft"] == room - 65


def test_canadian_clearance_counts_from_the_highest_tides(under):
    r = under(75, 13.0, datum="chart datum (LLWLT)")
    assert (r["ref"], r["clearance_ft"], r["status"]) == ("HHWLT", 66.0, "OK")


def test_without_a_tide_it_is_never_ok(under):
    assert under(75, None)["status"] == "BY HAND"
    assert under(200, None)["status"] == "BY HAND"


def test_without_a_clearance_it_is_never_ok(under):
    assert under(None, 2.0)["status"] == "NOT CHARTED"


def test_the_lower_of_chart_and_pilot(under):
    assert under(75, 10.0, kind="bridge", record={"closed_ft": 70, "reference": "MHW"})["clearance_ft"] == 64.0
    assert under(70, 10.0, kind="bridge", record={"closed_ft": 75, "reference": "MHW"})["clearance_ft"] == 64.0


def test_the_lower_of_two_charts(under):
    assert under([80, 72], 10.0)["clearance_ft"] == 66.0


def test_no_tide_on_the_lakes_nor_under_a_floating_bridge(under):
    assert under(75, 14.0, kind="bridge", record={"closed_ft": 75, "reference": "lake"})["clearance_ft"] == 69.0
    assert under(75, 14.0, kind="bridge", record={"closed_ft": 75, "reference": "floating"})["clearance_ft"] == 72.0


def test_a_bridge_without_a_way_under_it(under):
    r = under(200, 2.0, kind="bridge", blocked={"no_passage": "pontoons"})
    assert r["status"] == "NO PASSAGE"


# ---------------------------------------------------------------- a shallow pass

SQUARE = [[[[-122.46, 47.59], [-122.44, 47.59], [-122.44, 47.61], [-122.46, 47.61], [-122.46, 47.59]]]]


@pytest.fixture
def through(monkeypatch, the_boat):
    """through(tide): the check of a pass 8.5 ft deep at the datum; the boat wants 10 ft, so 1.5 ft of tide."""
    def check(tide):
        monkeypatch.setattr(route, "pass_records", lambda: [{"name": "Test Pass", "least_depth_ft": 8.5, "areas": SQUARE}])
        monkeypatch.setattr(route, "_pass_tides", {})
        monkeypatch.setattr(route.tide_mod, "tide_at", lambda la, lo, t: None if tide(t) is None else Tide(t, tide(t), "MLLW", "Test"))
        return route.shallow_pass_check(the_boat, [leg()])[0]
    return check


@pytest.mark.parametrize("feet, ok", [(5.0, True), (1.5, True), (1.4, False), (-2.0, False)])
def test_water_in_a_shallow_pass(through, feet, ok):
    assert through(lambda t: feet)["ok"] is ok


@pytest.mark.parametrize("minutes, ok", [(30, False), (50, False), (90, True)])
def test_water_must_last_an_hour_either_side(through, minutes, ok):
    """The arrival is not that exact, so too little water within an hour of passing rules it out."""
    assert through(lambda t: 5.0 if t >= NOON - timedelta(minutes=minutes) else 0.0)["ok"] is ok
    assert through(lambda t: 5.0 if t <= NOON + timedelta(minutes=minutes) else 0.0)["ok"] is ok


def test_a_pass_with_unknown_tide_is_marked(through):
    assert through(lambda t: None)["no_tide"] is True
