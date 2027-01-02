"""The warnings and notes a plan finds itself, and how a passage is timed: speed over ground, the motor where she makes
less than 2 kn good, tacks counted. Expected values: the written rules (instructions/Planning.md) and plain arithmetic."""
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS

import pytest

from tools import common, currents, depth, gates, pathfinder, route, settings
from tools.common import LOCAL_TZ

NOON = datetime(2027, 3, 1, 20, tzinfo=UTC)     # 12:00 PST; sunrise 06:49, sunset 17:57
A, B, C = route.Waypoint(47.60, -122.45, "A"), route.Waypoint(47.70, -122.45, "B"), route.Waypoint(47.80, -122.45, "C")


@pytest.fixture
def cfg(the_boat):
    return settings.Settings(the_boat)


def leg(a=A, b=B, t=NOON, n=4, depth=None, crossings=(), **each):
    """n steps of an hour; each: a value for all, or a list of one for each step."""
    steps = []
    for i in range(n):
        s = route.Step(a.lat + (b.lat - a.lat) * i / n, a.lon, t + timedelta(hours=i), 6.0 / n, dt_h=1.0, sog=5.0, wind_model="HRRR", cur_source="SSCOFS run x")
        for k, v in each.items():
            setattr(s, k, v[i] if isinstance(v, list) else v)
        steps.append(s)
    return route.Leg(a, b, 0.0, 6.0, steps=steps, depth=depth, crossings=list(crossings))


@pytest.fixture
def said(monkeypatch, cfg):
    """said(legs, ...): the plan's own warnings; the keel, survey and pass checks have cases of their own."""
    def use(legs, change=None, bridges=None, extra=None, passes=(), shallow=()):
        monkeypatch.setattr(route, "pass_records", lambda: list(passes))
        for f, v in (("keel_warnings", []), ("survey_warnings", []), ("shallow_pass_check", list(shallow))):
            monkeypatch.setattr(route, f, lambda *a, v=v: v)
        return route.warnings(replace(cfg, **(change or {})), [A, B], legs, legs[0].start, extra, bridges)
    return use


# ================================================================ dark, wind and gusts

def test_a_quiet_day_has_no_warning(said):
    assert said([leg(tws=20.0, gust=24.9, depth={"status": "PASS"})]) == [] and said([leg()], extra=["First"]) == ["First"]


@pytest.mark.parametrize("hh, mm, end", [(6, 30, ", in twilight."), (5, 0, "PST).")])
def test_leaving_before_sunrise(said, hh, mm, end):
    l = [leg(t=datetime(2027, 3, 1, hh, mm, tzinfo=LOCAL_TZ).astimezone(UTC))]
    [w] = said(l)
    assert w.startswith("Departure is before sunrise (2027-03-01 06:") and w.endswith(end)
    assert said(l, {"night_ok": True}) == []


def test_wind_past_the_polar_where_and_how_much(said):
    [w] = said([leg(tws=[10.0, 21.0, 27.0, 15.0])])
    assert w == "Wind above 20 kn for 3.0 nm from 13:00 to 15:00, up to 27 kn (HRRR) at 14:00 on A → B. Boat speed there is held at the polar's 20 kn values; reef."


@pytest.mark.parametrize("gust, warned", [(24.9, False), (25.0, True), (None, False)])
def test_gusts(said, gust, warned):
    got = said([leg(gust=[12.0, gust, 11.0, None])])
    assert got == (["Gusts of 25 kn or more from 13:00 to 14:00, up to 25 kn (HRRR) at 13:00 on A → B."] if warned else [])


def test_a_current_she_cannot_stem(said):
    assert said([leg(sog=[5.0, route.MIN_SOG, 5.0, 5.0])]) == ["A → B: current stronger than boat speed on part of the leg."]


# ================================================================ depth not shown

@pytest.mark.parametrize("status, warned", [("FAIL", True), ("UNDECIDED", True), ("PASS", False)])
def test_a_leg_not_shown_deep_enough(said, status, warned):
    got = said([leg(depth={"status": status, "summary": "12 ft area"})])
    assert got == (["A → B: not shown to keep 17 ft (12 ft area). Add waypoints or check the leg on the chart."] if warned else [])


def test_legs_through_a_shallow_pass_get_one_warning(said):
    ring = [[-122.46, 47.59], [-122.44, 47.59], [-122.44, 47.81], [-122.46, 47.81], [-122.46, 47.59]]
    p = {"name": "The Gut", "least_depth_ft": 8.5, "areas": [[ring]], "datum": "MLLW"}
    bad = {"status": "FAIL", "summary": "x"}
    [w] = said([leg(depth=bad), leg(B, C, depth=bad)], passes=[p])
    assert w.startswith("The Gut: 2 legs (A to C) shallower than the 17 ft kept elsewhere: the channel's charted depth is 8.5 ft at MLLW.")


def test_a_line_the_skipper_accepted_names_what_was_found(said):
    e = {"findings": [{"what": "FAIL: 6.0 ft at MLLW at 47.6, -122.4", "leg": 2, "at": [47.6, -122.4]}, {"what": "land near"}]}
    [w] = said([leg()], shallow=[{"name": "The Gut", "exception": e}, {"name": "Other", "exception": None}])
    assert w.startswith("The Gut: its line was drawn by the skipper and accepted though the chart check found 6.0 ft at MLLW ([leg 2](https://deepzoom")
    assert w.endswith("; land near. Keep to the chart there.")


def test_no_chart_is_said(the_boat):
    none = {"status": "NO CHART DATA", "reasons": ["no Canadian chart there"]}
    assert route.no_chart_note([leg(depth={"status": "PASS"}), leg()]) is None
    assert route.no_chart_note([leg(depth=none), leg(B, C, depth=none)]).startswith(
        "Depth not checked on 2 legs (A → C): the Canadian chart service (CHS) did not answer.")
    assert "on 1 leg (A → B): no NOAA or Canadian chart covers them." in route.no_chart_note([leg(depth={"status": "NO CHART DATA"})])


# ================================================================ bridges

def bridge(status, **more):
    return {"type": "bridge", "name": "Test Bridge", "category": None, "leg": "A → B", "time": NOON, "status": status, "clearance_ft": 60.0, "air_ft": 65.0,
            "gap_ft": -5.0, "charted_ft": 66.0, **more}


@pytest.mark.parametrize("row, words", [
    (bridge("OK"), None), (bridge("TOO LOW"), "clearance 60.0 ft at passage time, 5.0 ft less than the 65 ft air draft. Do not pass"),
    (bridge("TOO LOW", remark="opens"), "60.0 ft closed at passage time, under the 65 ft air draft: the span must be open"),
    (bridge("NO PASSAGE", why="pontoons"), "no way under it (pontoons). Do not pass"),
    (bridge("NOT CHARTED", remark="opens"), None), (bridge("NOT CHARTED", category="fixed bridge"), "taken as not passable. Do not pass"),
    (bridge("NOT CHARTED"), "no clearance charted (opening span?): check the Coast Pilot"),
    (bridge("BY HAND", charted_ft=77.9), "compute the clearance by hand"), (bridge("BY HAND", charted_ft=78.0), None)])
def test_what_is_said_of_a_bridge(said, row, words):
    """By hand: 13 ft above the 65 ft mast is enough in the worst water (10 ft) and swell (3 ft)."""
    got = said([leg()], bridges=[row])
    assert (len(got) == 1 and words in got[0] and got[0].startswith("Test Bridge (A → B, 2027-03-01 12:00 PST)")) if words else got == []


# ================================================================ poorly surveyed water

@pytest.fixture
def surveyed(monkeypatch, the_boat):
    """surveyed(grade, feet): every leg in water of this grade (0: none given) and charted depth."""
    def use(grade, feet, legs=None):
        area = None if grade is None else {"grade": grade, "from": "1938", "to": "1942"} if grade else depth.UNGRADED
        monkeypatch.setattr(depth, "poor_surveys", lambda pts: [area] * len(pts))
        monkeypatch.setattr(pathfinder, "charted_depths_ft", lambda pts: [feet] * len(pts))
        return route.survey_warnings(the_boat, legs or [leg(depth={"status": "PASS"})])
    return use


@pytest.mark.parametrize("grade, feet, warned", [(4, 20.5, True), (4, 20.7, False), (5, 29.0, True), (5, 29.1, False), (6, 29.0, True), (0, 29.0, True), (0, 29.1, False),
                                                 (None, 5.0, False), (4, None, False)])
def test_where_the_surveys_error_eats_the_margin(surveyed, grade, feet, warned):
    """The IHO's zone C: 2 m + 5 % of the depth; D and ungraded twice that. 17 ft less the 4 ft of a good survey: 13 ft must
    be left. C: d - 6.56 - 0.05 d < 13 below 20.59 ft; D: d - 13.12 - 0.1 d < 13 below 29.03 ft."""
    assert bool(surveyed(grade, feet)) is warned


def test_the_words_for_a_poor_survey(surveyed):
    [w] = surveyed(4, 20.0)
    assert w.startswith("Poorly surveyed shallow water, A → B: surveyed 1938–1942, depths may be off by 8 ft and shoals 0.3 nm out of place (grade C, ")
    assert surveyed(0, 20.0)[0].startswith("Survey quality not stated on the chart for shallow water, A → B: allow extra depth")


def test_one_warning_for_legs_in_a_row(surveyed):
    ok = {"status": "PASS"}
    row = [leg(depth=ok), leg(B, C, depth=ok), leg(C, A), leg(A, B, depth=ok)]                     # the third was not checked
    assert [w.split(", ", 1)[1].split(":")[0] for w in surveyed(5, 20.0, row)] == ["A → C", "A → B"]


def test_survey_grades_that_cannot_be_had(monkeypatch, the_boat):
    told = []
    monkeypatch.setattr(depth, "poor_surveys", lambda pts: (_ for _ in ()).throw(OSError("down")))
    monkeypatch.setattr(common, "data_missing", lambda what, url: told.append(what))
    assert route.survey_warnings(the_boat, [leg(depth={"status": "PASS"})]) == [] and told == ["the survey grades of the US charts"]


# ================================================================ speed over ground and the motor

@pytest.mark.parametrize("kn, set_deg, sog", [(0, 0, 5.0), (2, 0, 7.0), (2, 180, 3.0), (3, 90, 4.0), (3, 270, 4.0), (5, 90, 0.2), (6, 90, 0.2), (4.9, 180, 0.2)])
def test_speed_over_ground_holding_the_line(kn, set_deg, sog):
    """5 kn through the water on a course north: 3 kn across leaves the 4 of a 3-4-5 triangle."""
    assert route.over_ground(5.0, currents.Current(NOON, kn, set_deg, "x"), 0.0) == pytest.approx(sog)
    assert route.over_ground(5.0, None, 0.0) == 5.0


@pytest.fixture
def sailing(monkeypatch, cfg):
    """sailing(nm, tws, from, current): a passage due north timed in this wind and current; None for no wind data."""
    def use(nm=12.0, tws=12.0, twd=90.0, cur=None, depart=NOON, change=None, in_pass="", run=route.time_legs, gust=None):
        monkeypatch.setattr(route.wind_mod, "fetch", lambda pts: None)
        monkeypatch.setattr(route.wind_mod, "wind_at", lambda la, lo, t: None if tws is None else NS(speed_kn=tws, dir_from=twd, gust_kn=gust, model="HRRR"))
        monkeypatch.setattr(route, "plan_currents", lambda q: [cur and currents.Current(t, *cur, "SSCOFS") for _, _, t in q])
        legs = [route.Leg(A, B, 0.0, nm, steps=[route.Step(47.6 + nm / 60 * k / 24, -122.45, depart, nm / 24, in_pass=in_pass) for k in range(24)])]
        run(replace(cfg, **(change or {})), legs, depart)
        return legs
    return use


def hours(legs):
    return (legs[-1].end - legs[0].start) / timedelta(hours=1)


def test_the_time_is_distance_over_speed(sailing, the_boat):
    plain = sailing()[0]
    s = plain.steps[0]
    assert s.mode == "sail" and hours([plain]) == pytest.approx(12 / s.boat_kn, rel=1e-6) and s.twa == 90
    assert hours(sailing(cur=(1.0, 0.0))) == pytest.approx(12 / (s.boat_kn + 1), rel=1e-6)
    assert hours(sailing(change={"time_overhead": 0.1})) == pytest.approx(hours([plain]) * 1.1, rel=1e-6)
    assert all(a.t + timedelta(hours=a.dt_h) == b.t for a, b in zip(plain.steps, plain.steps[1:]))


def test_in_a_narrow_pass_she_motors_straight_into_the_wind(sailing, cfg):
    s = sailing(twd=0.0, in_pass="The Gut")[0].steps[0]
    assert (s.mode, s.factor, s.turns) == ("motor", 1.0, 0) and 0 < s.boat_kn <= cfg.motor_speed_kn
    assert sailing(twd=0.0)[0].steps[0].mode == "tack" and sailing(twd=180.0)[0].steps[0].mode == "gybe"


def test_without_wind_data_her_average(sailing, cfg):
    s = sailing(tws=None)[0].steps[0]
    assert (s.wind_model, s.boat_kn, s.gust) == (route.NO_WIND, route.no_wind_kn(cfg.boat), None)


def test_the_motor_only_to_beat_sunset_and_only_below_2_kn(sailing):
    """In 3 kn of wind from ahead she makes little good: 1 nm is done long before sunset under sail, 12 nm need the motor."""
    slow = lambda legs: any(s.slow for s in legs[0].steps)
    near, far = sailing(nm=1.0, tws=3.0, twd=0.0), sailing(nm=12.0, tws=3.0, twd=0.0)
    assert not slow(near) and near[-1].end < datetime(2027, 3, 2, 1, 57, tzinfo=UTC)
    assert slow(far) and hours(far) < 3
    assert not slow(sailing(nm=12.0, tws=3.0, twd=0.0, change={"night_ok": True}))
    assert not slow(sailing(nm=60.0))                              # late, but sailing well: 2 kn is made good
    assert slow(sailing(nm=1.0, tws=3.0, twd=0.0, change={"motor_sog": 2.0}))                        # asked for: also by day


def test_the_least_motoring_that_beats_sunset(sailing, cfg):
    """25 nm in light air: under sail after sunset, and the threshold found brings her in before it; 90 nm are too far."""
    sset = route.sun_times(B.lat, B.lon, NOON.astimezone(LOCAL_TZ).date()).sunset
    legs = sailing(nm=12.0, tws=4.0, twd=90.0, run=route.simulate)
    assert route.sunset_motoring(cfg, [A, B], legs, NOON) is None or legs[-1].end > sset
    far = route.Waypoint(A.lat + 25 / 60, A.lon, "Far")
    wps = [A, far]
    legs = route.build_legs(wps)
    sailing(tws=4.0, twd=0.0)                                       # the wind for what follows
    route.simulate(cfg, legs, NOON)
    r = route.sunset_motoring(cfg, wps, legs, NOON)
    assert legs[-1].end > sset and r["arrive"] <= sset and 0 < r["sog"] < 3        # she makes less than 3 kn good: no more is needed
    [n] = route.sunset_motoring_note(r)
    assert n.startswith("Arriving before sunset (17:5") and f"falls below {r['sog']:g} kn" in n
    too_far = [A, route.Waypoint(A.lat + 1.5, A.lon, "Too Far")]
    legs = route.build_legs(too_far)
    route.simulate(cfg, legs, NOON)
    r = route.sunset_motoring(cfg, too_far, legs, NOON)
    assert r["possible"] is False and "Even motoring wherever sailing is slower, the boat arrives at" in route.sunset_motoring_note(r)[0]
    assert route.sunset_motoring_note(None) == []


def test_speed_made_good_counts_the_turns():
    s = NS(dist_nm=1.0, sog=3.0, mode="sail", twa=90.0, sail_twa=90.0)
    assert route.made_good_kn(s) == pytest.approx(3.0)
    t = NS(dist_nm=1.0, sog=3.0, mode="tack", twa=0.0, sail_twa=45.0)
    n = route.turns_per_nm("tack", 0.0, 45.0)
    assert n > 0 and route.made_good_kn(t) == pytest.approx(1 / (1 / 3 + n / 60))                    # a minute each


@pytest.mark.parametrize("modes, nm, turns, count", [
    (["tack"] * 4, 1.0, 1.0, (4, 0)), (["gybe"] * 4, 1.0, 0.3, (0, 1)), (["tack"] * 4, 1.0, 0.05, (1, 0)),         # at least one
    (["sail"] * 4, 1.0, 0.0, (0, 0)), (["tack", "sail", "sail", "sail"], 0.4, 2.0, (0, 0)),                        # too short a stretch
    (["tack", "sail", "tack", "sail"], 0.3, 1.0, (2, 0)), (["tack", "gybe", "tack", "gybe"], 1.0, 1.0, (2, 2))])
def test_tacks_and_gybes_counted(modes, nm, turns, count):
    l = leg(mode=modes, dist_nm=nm, turns=[turns if m != "sail" else 0.0 for m in modes])
    assert tuple(route.turn_count([l]).values()) == count


# ================================================================ the notes

def test_which_forecasts_reach_the_day(monkeypatch):
    monkeypatch.setattr(gates, "narrow_stations", lambda: [("The Narrows", {"agency": "NOAA", "name": "The Narrows"}, 500.0)])
    monkeypatch.setattr(currents, "SSCOFS_FAILED", set())
    monkeypatch.setattr(route.wind_mod, "OFF", False)
    monkeypatch.setattr(route.wind_mod, "UNAVAILABLE", None)
    f = lambda **k: route.forecast_reach_note([leg(**k)])
    assert f() is None and f(cur_source="NOAA The Narrows") is None and f(cur_source="none") is None
    assert f(cur_source="NOAA Elsewhere (1.0 km by water)").startswith("Tidal currents for the whole passage: NOAA/CHS station predictions")
    assert f(wind_model=["HRRR", "HRRR", "RRFS", "GFS"]).startswith("Wind: RRFS (3 km) for 1.5 of 6.0 nm and GFS (25 km grid, 3-hourly beyond 5 days) for 1.5 of 6.0 nm")
    l = [leg(wind_model=route.NO_WIND)]
    assert route.forecast_reach_note(l) is None and "the passage lies beyond the wind forecasts (16 days)" in route.no_wind_note(l)
    monkeypatch.setattr(route.wind_mod, "UNAVAILABLE", "Open-Meteo refuses requests")
    assert "refused more requests, and no wind is kept" in route.no_wind_note(l) and route.no_wind_note([leg()]) is None


def test_no_current_data_is_said():
    assert route.no_current_note([leg()]) == []
    got = route.no_current_note([leg(cur_source=["x", "none", "none", "x"]), leg(B, C, cur_source="none")])
    assert "for 9.0 of 12.0 nm (between A and C): current taken as 0 there" in got[0]


@pytest.mark.parametrize("reason, text", [
    ("22 kn SE: 4.5 nm fetch", "Not advised: 22 kn from SE blows over 4.5 nm of open water into the anchorage: a chop"),
    ("22 kn SE g30: pilot says exposed to SE", "Not advised: open to the SE, as the pilot says, and 22 kn from SE, gusts 30 is forecast: waves run straight in."),
    ("22 kn SE: only fair protection", "Not advised: the pilot gives only fair protection from the SE, and 22 kn from SE is forecast."),
    ("22 kn SE: fair-weather anchorage", "Not advised: a fair-weather anchorage only, and 22 kn from SE is forecast."),
    ("22 kn SE: 4.5 nm fetch; buoy does not help", "A park buoy doesn't help"), ("no idea", "Not advised: no idea.")])
def test_why_an_anchorage_is_not_advised(reason, text):
    assert text in route.not_advised_text({"rating": "not advised", "reason": reason}) and route.not_advised_text({"rating": "good", "reason": reason}) == ""


@pytest.mark.parametrize("cur, set_deg, off", [(0.0, 0, 0), (2.5, 90, -30), (2.5, 270, 30), (2.5, 0, 0)])
def test_the_heading_allows_for_the_cross_current(monkeypatch, cur, set_deg, off):
    """2.5 kn across at 5 kn through the water: sine 1/2, 30 degrees up into it; magnetic with 15 E variation."""
    from tools import magvar
    monkeypatch.setattr(magvar, "variation", lambda *a: 15.0)
    l = leg(cur_speed=cur, cur_set=set_deg, boat_kn=5.0)
    assert route.heading_text(l) == f"{(0 + off - 15) % 360:03.0f}°M"
    for s in l.steps:
        s.mode = "tack"
    assert route.heading_text(l) == "345°M"


def test_the_report_holds_it_all(monkeypatch, cfg):
    monkeypatch.setattr(route, "LEAD_NOTES", ["Lead"])
    l = leg(tws=10.0, twd=270.0, boat_kn=5.0, vmg=5.0)
    l.notes.append("Mind the ferry.")
    text = route.report(cfg, [A, B], [l], NOON, warns=["Gale"], extra_notes=["Extra"], prompt="Go", show_legs=True, assum=["As told"],
                        ntm={"lines": ["Buoy out"], "failed": []}, marine=[{"zone": "PZZ135", "name": "Sound", "url": "https://x"}])
    order = ["Prompt: “Go”", "**Depart: Mon 01 Mar, 12:00 PST**     **ETA: Mon 01 Mar, 16:00 PST**, 4 h 00 min underway", "- ⚠ Gale", "- [PZZ135 Sound](https://x)",
             "- Lead", "- A → B: Mind the ferry.", "- Extra", "- Buoy out", "**Leg Details:**", "**Assumptions:**", "- As told"]
    at = [text.find(x) for x in order]
    assert -1 not in at and at == sorted(at)
    late = leg(t=NOON + timedelta(hours=4))
    assert "(sunset at 17:5" in route.report(cfg, [A, B], [late], late.start)
