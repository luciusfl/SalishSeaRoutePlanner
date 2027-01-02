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


# ---------------------------------------------------------------- a pass reached near midnight

def late_leg(hour, hours=0.5):
    """Passing at this hour of 1 March, local time (24.5: half past midnight on the 2nd)."""
    l = leg()
    l.steps[0].t = datetime(2027, 3, 1, 8, tzinfo=UTC) + timedelta(hours=hour)
    l.steps[0].dt_h = hours
    return l


@pytest.fixture
def at_night(monkeypatch, the_boat):
    def check(hour, tide, f=route.shallow_pass_check):
        monkeypatch.setattr(route, "pass_records", lambda: [{"name": "Test Pass", "least_depth_ft": 8.5, "areas": SQUARE}])
        monkeypatch.setattr(route, "_pass_tides", {})
        local = lambda t: (t - datetime(2027, 3, 1, 8, tzinfo=UTC)) / timedelta(hours=1)
        monkeypatch.setattr(route.tide_mod, "tide_at", lambda la, lo, t: None if tide(local(t)) is None else Tide(t, tide(local(t)), "MLLW", "Test"))
        return f(the_boat, [late_leg(hour)])
    return check


@pytest.mark.parametrize("hour, low_from, low_to, ok", [
    (23.5, 24.25, 30, False),                    # too low a quarter past midnight: the check ended at midnight
    (23.5, 24.75, 30, True), (24.5, 20, 23.75, False), (24.5, 20, 23.25, True), (23.0, 0, 21.5, True)])
def test_the_hour_either_side_reaches_past_midnight(at_night, hour, low_from, low_to, ok):
    [c] = at_night(hour, lambda h: 0.0 if low_from <= h <= low_to else 5.0)
    assert c["ok"] is ok and not c["no_tide"]


def test_past_midnight_the_warning_says_when(at_night):
    [w] = at_night(23.5, lambda h: 0.0 if h >= 24.25 else 5.0, route.shallow_pass_warnings)
    assert "not passable at low water" in w and "Too shallow on that day: 00:20" in w


def test_a_tide_known_for_part_of_the_day_only_is_not_known(at_night):
    """It counted as deep enough when the predictions ended before the passing."""
    [c] = at_night(20, lambda h: 5.0 if h < 15 else None)
    assert c["no_tide"]
    [w] = at_night(20, lambda h: 5.0 if h < 15 else None, route.shallow_pass_warnings)
    assert "no tide prediction here: check the tide before passing" in w and "needs 10 ft" in w


@pytest.mark.parametrize("line_depth, exception, least", [(15.0, None, 12.0), (11.0, None, 11.0), (None, None, 12.0), (15.0, 7.5, 7.5), (11.0, 14.0, 11.0)])
def test_the_depth_a_drawn_line_counts_with(monkeypatch, the_boat, line_depth, exception, least):
    """The line's own depth or the 12 ft of a narrow pass, the lower; the skipper's exception where it is lower still."""
    rec = {"name": "Test Pass", "line": [[47.59, -122.45], [47.61, -122.45]], "line_depth_ft": line_depth}
    if exception:
        rec["line_exception"] = {"least_ft": exception}
    monkeypatch.setattr(route, "pass_records", lambda: [rec])
    monkeypatch.setattr(route, "_pass_tides", {})
    monkeypatch.setattr(route.tide_mod, "tide_at", lambda la, lo, t: Tide(t, 0.0, "MLLW", "Test"))
    [c] = route.shallow_pass_check(the_boat, [leg()])
    assert (c["least"], c["tide_need"], c["ok"]) == (least, 10 - least, least >= 10)


def test_notes_and_box_of_a_pass_deep_enough(monkeypatch, the_boat, at_night):
    """Water 1.5 ft above the datum needed: enough from 06:00 to 18:00, high water at noon."""
    tide = lambda h: 5.0 - abs(h % 24 - 12) * 3.5 / 6
    [n] = at_night(10, tide, route.shallow_pass_notes)
    assert "the tide at least +3.7 ft: 12.2 ft of water, 6.2 ft under the keel" in n
    assert "Enough water 06:00–18:00 (tide above +1.5 ft); high water 12:00, +5.0 ft." in n
    [b] = at_night(10, tide, lambda b, l: route.pass_boxes(b, l, None))
    assert b["lines"] == ["Test Pass · passing at 10:00", "Enough water (tide ≥+1.5 ft): 06:00–18:00"]
    assert at_night(10, lambda h: -3.0, route.shallow_pass_notes) == [] == at_night(10, lambda h: None, route.shallow_pass_notes)


H = lambda x: NOON + timedelta(hours=x - 12)


@pytest.mark.parametrize("spans, text", [
    ([], "none"), ([(0, 24)], "all day"), ([(0, 10)], "–10:00"), ([(10, 24)], "10:00–"), ([(9, 11)], "09:00–11:00"),
    ([(0, 10), (15, 21), (22.5, 24)], "–10:00, 15:00–21:00, 22:30–"), ([(0, 10), (11, 24)], "all day except 10:00–11:00")])
def test_times_of_a_day_in_words(spans, text):
    assert route._spans_text([(H(a), H(b)) for a, b in spans], H(0), H(24)) == text


# ---------------------------------------------------------------- bridges the record knows more of

@pytest.mark.parametrize("gap, charted, status, shown", [(15.0, 90, "OK", True), (15.1, 95, "OK", False), (-3.0, 60, "TOO LOW", True),
                                                          (None, None, "NOT CHARTED", True), (None, 93, "BY HAND", True), (None, 94, "BY HAND", False)])
def test_only_the_crossings_worth_knowing_are_listed(gap, charted, status, shown):
    """By hand: left out only when 10 ft of water and 3 ft for the chart still leave more than 15 ft over the 65 ft mast."""
    assert bool(route.shown_bridges([{"gap_ft": gap, "charted_ft": charted, "status": status, "air_ft": 65}])) is shown


def test_an_opening_span_says_how_it_opens(under):
    rec = {"name": "Test Bridge", "closed_ft": 20, "reference": "MHW", "kind": "bascule", "normally": "closed", "at": [AT],
           "cfr": {"rule": "on signal", "section": "33 CFR 117.1", "url": "https://x.gov"}, "tender": {"vhf": ["13"], "call_sign": "KXX"},
           "sources": [{"doc": "CP7", "chapter": "7", "para": 12}]}
    r = under(20, 10.0, kind="bridge", record=rec)
    assert r["status"] == "TOO LOW" and r["remark"] == (
        "Test Bridge, A → B: Bascule span, 20 ft closed, closed. On signal ([33 CFR 117.1](https://x.gov)). Bridge tender: call sign KXX, VHF 13."
        " (Coast Pilot 7, chapter 7, paragraph 12)")
    assert "see the Coast Pilot for its opening rules" in under(20, 10.0, kind="bridge", category="swing bridge")["remark"]
    assert under(20, 10.0, kind="cable")["remark"] is None


def test_a_coarse_charts_copy_out_of_place_is_the_same_bridge(monkeypatch, the_boat):
    """The Tacoma Narrows Bridge on the general chart, 460 m off and without its clearance, is no second bridge."""
    far = lambda m: {"lat": AT[0] + m / 111_120, "chart": "enc_general"}
    monkeypatch.setattr(route, "bridge_records", lambda: [])
    monkeypatch.setattr(route.tide_mod, "tide_at", lambda la, lo, t: Tide(t, 10.0, "MLLW", "Test"))
    monkeypatch.setattr(route.tide_mod, "bridge_datum", lambda la, lo, ref: {ref: 10.0, "station": "Test"})
    table = lambda c: len(route.bridge_table(the_boat, [leg([crossing(180), c])]))
    assert [table(crossing(None, **far(m))) for m in (460, 990, 1010)] == [1, 1, 2]
    assert table(crossing(None, lat=AT[0] + 460 / 111_120)) == 2 and table(crossing(150, **far(460))) == 2


@pytest.mark.parametrize("tide, status", [(13.9, []), (14.1, ["Test"])])
def test_another_departure_meets_the_bridge_at_another_tide(under, monkeypatch, the_boat, tide, status):
    """75 ft charted, 10 ft of high water: 69 ft of room at a 10 ft tide, 65 ft at 14."""
    row = under(75, 10.0)
    monkeypatch.setattr(route.tide_mod, "tide_at", lambda la, lo, t: Tide(t, tide, "MLLW", "Test"))
    assert [x.split(" at ")[0] for x in route._bridges_low(the_boat, [row], [leg()])] == status
    assert route._bridges_low(the_boat, [{**row, "remark": "opens"}], [leg()]) == [] == route._bridges_low(the_boat, None, [leg()])
