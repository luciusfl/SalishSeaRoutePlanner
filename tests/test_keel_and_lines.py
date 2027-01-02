"""Little water under the keel on a leg, and the pass lines drawn by hand: checked, then written."""
import json
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from tools import chs, common, depth, lineeditor, route, tides
from tools.units import feet_from_metres, metres_from_feet

NOON = datetime(2027, 6, 21, 19, tzinfo=timezone.utc)
FROM, TO = route.Waypoint(47.60, -122.45, "Alki"), route.Waypoint(47.62, -122.45, "West Point")


def leg(grid_min_ft=None, status="PASS", narrow="", at=None, hours=3):
    steps = [route.Step(47.60 + i * 0.005, -122.45, NOON + timedelta(hours=i), 0.3, dt_h=1) for i in range(hours)]
    return route.Leg(FROM, TO, 0.0, 1.2, steps=steps, narrow=narrow, depth={"status": status, "grid_min_ft": grid_min_ft, "grid_min_at": at})


@pytest.fixture
def tide(monkeypatch):
    """tide([ft, ft, ...]): the height at each hour from NOON."""
    monkeypatch.setattr(depth, "in_pass_channel", lambda *a: False)

    def set_to(heights, datum="MLLW"):
        monkeypatch.setattr(tides, "tide_at", lambda la, lo, t: tides.Tide(t, heights[round((t - NOON) / timedelta(hours=1))], datum, "made up"))
    return set_to


# draft 6 ft, warned under 4 ft below the keel: less than 10 ft of water
@pytest.mark.parametrize("least, height, warned", [(12.0, -1.9, False), (12.0, -2.0, False), (12.0, -2.1, True), (9.9, 0.0, True), (10.0, 0.0, False), (17.0, -3.0, False)])
def test_warned_when_less_than_4_ft_is_left_under_the_keel(tide, the_boat, least, height, warned):
    tide([height] * 3)
    assert bool(route.keel_warnings(the_boat, [leg(least)])) == warned


@pytest.mark.parametrize("hour", [0, 1, 2])
def test_the_lowest_tide_while_on_the_leg_counts(tide, the_boat, hour):
    heights = [5.0, 5.0, 5.0]
    heights[hour] = -2.5
    tide(heights)
    text, = route.keel_warnings(the_boat, [leg(12.0)])
    assert "only 3.5 ft under the keel" in text and "9.5 ft of water" in text
    assert "an extreme minus tide (-2.5 ft" in text and "a shallow spot of 12.0 ft" in text


def test_the_warning_points_to_the_shallow_spot(tide, the_boat):
    tide([-2.5] * 3)
    assert "lat=47.6111&lng=-122.4444" in route.keel_warnings(the_boat, [leg(12.0, at=(47.6111, -122.4444))])[0]


def test_legs_with_a_check_of_their_own_are_left_to_it(tide, the_boat, monkeypatch):
    tide([-5.0] * 3)
    assert route.keel_warnings(the_boat, [leg(9.0, status="FAIL"), leg(9.0, narrow="Pole Pass")]) == []
    monkeypatch.setattr(depth, "in_pass_channel", lambda *a: True)
    assert route.keel_warnings(the_boat, [leg(9.0)]) == []


LLWLT = "chart datum (LLWLT)"


def at_sea(l, lat, lon):
    for i, st in enumerate(l.steps):
        st.lat, st.lon = lat + i * 0.005, lon
    return l


@pytest.mark.parametrize("height, warned", [(-2.0, False), (-2.1, True)])
def test_a_canadian_tide_counts_in_canadian_water(tide, the_boat, height, warned):
    """Chart and tide are both above LLWLT there (Trincomali Channel)."""
    tide([height] * 3, LLWLT)
    found = route.keel_warnings(the_boat, [at_sea(leg(12.0), 48.95, -123.55)])
    assert bool(found) == warned
    assert all("12.0 ft at chart datum" in text and "MLLW" not in text for text in found)


def test_a_canadian_tide_is_not_added_to_a_us_depth(tide, the_boat):
    """Two datums: the depth is above MLLW, the height above the lower LLWLT, so the sum would be too deep."""
    tide([-2.5] * 3, LLWLT)
    assert route.keel_warnings(the_boat, [leg(12.0)]) == []


# ---------------------------------------------------------------- pass lines drawn by hand

LINE = [[48.0, -123.0], [48.01, -123.0], [48.02, -123.0]]


@pytest.fixture
def editor(monkeypatch, tmp_path, the_boat):
    """editor(record, answers) -> (check's results, function writing them and reading the record back). answers:
    the depth at which each leg passes; the path finder goes through the line unless through is False."""
    path = tmp_path / "passes.json"

    def run(record, passes_at, through=True, depths=None):
        path.write_text(json.dumps({"passes": [{"name": "Test Pass", "line": LINE[:1] + LINE[2:], **record},
                                               {"name": "Other Pass", "line": LINE}]}), encoding="utf-8")
        monkeypatch.setitem(common._record_paths, "passes", path)
        monkeypatch.setattr(depth, "prepare_area", lambda *a, **k: None)
        asked = []

        def check_at(la1, lo1, la2, lo2, min_m, buffer_m):
            ft = round(feet_from_metres(min_m), 1)
            k = LINE.index([la1, lo1])
            asked.append((ft, buffer_m))
            r = depth.LegCheck()
            r.grid_min_ft_mllw = passes_at[k]
            if ft > passes_at[k]:
                r.fail(f"depth grid (NCEI) {passes_at[k]} ft")
            else:
                r.status = "PASS"
            return r
        monkeypatch.setattr(depth, "check_at", check_at)
        monkeypatch.setattr(lineeditor, "_route_through", lambda *a: (through, "route through it" if through else "the route goes round"))
        res = lineeditor.check(the_boat, {"Test Pass": LINE}, depths, log=lambda *_: None)

        def write(accept=None):
            done = lineeditor.apply({"Test Pass": LINE}, res, accept, log=lambda *_: None)
            test, other = json.loads(path.read_text(encoding="utf-8"))["passes"]
            assert other == {"name": "Other Pass", "line": LINE}
            return done, test
        return res["Test Pass"], write, asked
    return run


def test_a_good_line_is_written(editor):
    res, write, asked = editor({"line_depth_ft": 17}, [25.0, 19.0])
    assert res["ok"] and res["keep_ft"] == 17 and res["least_grid_ft"] == 19.0
    done, rec = write()
    assert done == ["Test Pass"] and rec["line"] == LINE and rec["hand_drawn"] and "line_exception" not in rec


def test_a_line_with_one_leg_too_shallow_is_not_written(editor):
    res, write, _ = editor({}, [25.0, 11.0])       # 12 ft: draft + pass margin
    assert not res["ok"] and [l[1] for l in res["legs"]] == ["PASS", "FAIL"]
    done, rec = write()
    assert done == [] and rec["line"] != LINE


def test_a_line_the_path_finder_goes_round_is_not_written(editor):
    res, write, _ = editor({}, [25.0, 25.0], through=False)
    assert not res["ok"] and write()[0] == []


def test_a_shallower_line_is_kept_with_the_depth_it_has(editor):
    """Not deep enough for the stored 20 ft: checked again at the boat's 12, and the record says so."""
    res, write, asked = editor({"line_depth_ft": 20}, [25.0, 15.0])
    assert res["ok"] and res["keep_ft"] == 12 and write()[1]["line_depth_ft"] == 12
    assert {ft for ft, _ in asked} == {20.0, 12.0}


def test_a_shallow_pass_is_checked_at_its_own_depth(editor):
    res, _, asked = editor({"least_depth_ft": 8}, [9.0, 9.0])
    assert res["ok"] and set(asked) == {(8.0, lineeditor.SHALLOW_BUFFER_M)}


def test_the_skippers_exception_keeps_what_was_found(editor):
    _, write, _ = editor({}, [25.0, 7.5])
    done, rec = write(["Test Pass"])
    e = rec["line_exception"]
    assert done == ["Test Pass"] and rec["margin_exempt"] and e["least_ft"] == 7.5 and [f["leg"] for f in e["findings"]] == [2]


def test_a_good_line_drawn_later_ends_the_exception(editor):
    _, write, _ = editor({"margin_exempt": True, "line_exception": {"least_ft": 3}}, [25.0, 25.0])
    rec = write()[1]
    assert "line_exception" not in rec and "margin_exempt" not in rec


def finding(reasons):
    return [{"leg": 1, "what": "FAIL: " + "; ".join(reasons), "at": None}]


def us_reasons(monkeypatch, answers):
    monkeypatch.setattr(depth, "_area", None)
    monkeypatch.setattr(depth, "_in_salish_box", lambda *a: False)
    monkeypatch.setattr(depth, "_query_all", lambda *a, **k: {("enc_harbour", "coverage"): [1], **{("enc_harbour", k): v for k, v in answers.items()}})
    monkeypatch.setattr(depth, "_covers", lambda feats, pts: bool(feats))
    return depth.chart_check(*LINE[0], *LINE[1], metres_from_feet(17)).reasons


def canadian_reasons(monkeypatch, areas, points, nonna=None):
    ring = {"rings": [[[-123.6, 48.9], [-123.6, 49.1], [-123.4, 49.1], [-123.4, 48.9], [-123.6, 48.9]]]}
    monkeypatch.setattr(chs, "depth_objects", lambda *a: ([{"d1": a, "d2": b, "scale": 1, "geometry": ring} for a, b in areas],
                                                          [{"x": -123.5, "y": 49.0, "name": "", **p} for p in points]))
    monkeypatch.setattr(chs, "classes", lambda la, lo: np.full(la.shape, chs.WATER))
    monkeypatch.setattr(chs, "nonna_depths", lambda pts, radius_m=0: [nonna] * len(pts))
    return chs.leg_check(48.999, -123.5, 49.001, -123.5, metres_from_feet(12), 30)["reasons"]


# read from what the checks really write: the skipper's exception is warned of, and its tide checked, on this depth
@pytest.mark.parametrize("answers, least", [
    ({"depth": [{"DRVAL1": 0.9, "DRVAL2": 1.8}]}, 3), ({"depth": [{"DRVAL1": -0.6, "DRVAL2": 0.0}]}, -2), ({"depth": [{"DRVAL1": None, "DRVAL2": 0.0}]}, 0),
    ({"rock": [{"VALSOU": 0.9}]}, 3), ({"rock": [{"VALSOU": -0.6, "OBJNAM": "Bell 7"}]}, -2), ({"wreck_pt": [{"VALSOU": 0.9}]}, 3),
    ({"obstruction_area": [{"VALSOU": 0.9}]}, 3), ({"sounding": [{"Z": 0.9}]}, 3), ({"rock": [{"VALSOU": None}]}, None), ({"land": [{}]}, None),
])
def test_the_shallowest_depth_a_us_check_found(monkeypatch, answers, least):
    reasons = us_reasons(monkeypatch, answers)
    assert reasons and lineeditor.exception_least(finding(reasons), {"keep_ft": 12, "least_grid_ft": None}) == least


@pytest.mark.parametrize("areas, points, nonna, least", [
    ([(0.9, 1.8)], [], None, 3), ([(20, 50)], [{"kind": "rock", "depth": 0.9}], None, 3), ([(20, 50)], [{"kind": "wreck", "depth": 0.9}], None, 3),
    ([(20, 50)], [{"kind": "obstruction", "depth": -0.6}], None, -2), ([(20, 50)], [{"kind": "sounding", "depth": 0.9}], None, 3),
    ([(20, 50)], [{"kind": "rock", "depth": None}], None, None), ([(1.8, 9.1)], [], 0.9, 3),
])
def test_the_shallowest_depth_a_canadian_check_found(monkeypatch, areas, points, nonna, least):
    reasons = canadian_reasons(monkeypatch, areas, points, nonna)
    assert reasons and lineeditor.exception_least(finding(reasons), {"keep_ft": 12, "least_grid_ft": None}) == least


def test_the_us_depth_grids_least_and_the_shallowest_of_several():
    r = {"keep_ft": 12, "least_grid_ft": 4.5}
    assert lineeditor.exception_least(finding(["crosses depth area 6 ft–12 ft (harbour chart)"]), r) == 4.5
    assert lineeditor.exception_least(finding(["rock within 30 m, depth 3 ft (harbour chart)", "sounding 9 ft within 30 m (harbour chart)"]), r) == 3
    assert lineeditor.exception_least(finding(["sounding 14 ft within 30 m (harbour chart)"]), {"keep_ft": 12, "least_grid_ft": None}) is None
