"""Whether a leg is deep enough: the chart's areas, soundings and rocks, then the depth grid."""
import pytest

from tools import depth
from tools.units import metres_from_feet

LEG = (47.60, -122.45, 47.61, -122.45)          # US waters, south of the Canadian charts' region
H, C = "enc_harbour", "enc_coastal"


@pytest.fixture
def chart(monkeypatch, the_boat):
    """chart(answers): check LEG on a chart that answers so. A scale with a "coverage" answer covers the leg."""
    def check(answers):
        monkeypatch.setattr(depth, "_area", None)
        monkeypatch.setattr(depth, "_in_salish_box", lambda *a: False)
        monkeypatch.setattr(depth, "_query_all", lambda *a, **k: answers)
        monkeypatch.setattr(depth, "_covers", lambda feats, pts: bool(feats))
        return depth.chart_check(*LEG, metres_from_feet(the_boat.min_depth_ft))
    return check


def area(least, most):
    return [{"DRVAL1": least, "DRVAL2": most}]


@pytest.mark.parametrize("least, most, status", [
    (10.0, 20.0, "PASS"),
    (5.4, 9.1, "PASS"),                          # 18 ft, one more than needed
    (3.6, 9.1, "UNDECIDED"),                     # 12 to 30 ft: 17 ft somewhere between
    (1.8, 3.6, "FAIL"),
    (-3.0, 0.0, "FAIL"),                         # dries
])
def test_depth_area(chart, least, most, status):
    assert chart({(H, "coverage"): [1], (H, "depth"): area(least, most)}).status == status


@pytest.mark.parametrize("most, status", [(9.1, "UNDECIDED"), (0.0, "FAIL"), (None, "FAIL")])
def test_an_area_without_a_least_depth_may_be_dry(chart, most, status):
    r = chart({(H, "coverage"): [1], (H, "depth"): area(20, 50) + area(None, most)})
    assert (r.status, r.shallowest_chart_m) == (status, 0.0)


def test_one_shallow_area_among_deep_ones_fails(chart):
    assert chart({(H, "coverage"): [1], (H, "depth"): area(20, 50) + area(0, 1.8)}).status == "FAIL"


def test_land_fails_even_where_the_water_is_deep(chart):
    r = chart({(H, "coverage"): [1], (H, "depth"): area(20, 50), (H, "land"): [{}]})
    assert r.status == "FAIL" and r.land


def test_the_most_detailed_chart_decides(chart):
    deep, shallow = area(20, 50), area(0, 1.8)
    both = {(H, "coverage"): [1], (C, "coverage"): [1]}
    assert chart({**both, (H, "depth"): deep, (C, "depth"): shallow}).status == "PASS"
    assert chart({**both, (H, "depth"): shallow, (C, "depth"): deep}).status == "FAIL"


@pytest.mark.parametrize("hazard", depth.HAZARDS)
@pytest.mark.parametrize("scale", [H, C])        # a rock counts whichever chart shows it
@pytest.mark.parametrize("over_it, status", [(None, "FAIL"), (2.0, "FAIL"), (-1.0, "FAIL"), (15.0, "PASS")])
def test_rocks_wrecks_and_obstructions(chart, hazard, scale, over_it, status):
    r = chart({(H, "coverage"): [1], (H, "depth"): area(20, 50), (scale, hazard): [{"VALSOU": over_it}]})
    assert r.status == status


@pytest.mark.parametrize("sounding, status", [(3.0, "FAIL"), (0.0, "FAIL"), (12.0, "PASS")])
def test_a_shoal_sounding_fails(chart, sounding, status):
    assert chart({(H, "coverage"): [1], (H, "depth"): area(20, 50), (C, "sounding"): [{"Z": sounding}]}).status == status


def test_no_chart_is_never_a_pass(chart):
    assert chart({}).status == "NO CHART DATA"


@pytest.fixture
def grid(monkeypatch, the_boat):
    """grid(ncei, bluetopo): settle an undecided leg with these heights (m above NAVD88, negative under
    water), one repeated along the leg or a function of the point's number."""
    def check(ncei, bluetopo=None, navd88=0.0, status="UNDECIDED"):
        def series(v):
            return lambda pts: [v(i) if callable(v) else v for i in range(len(pts))]
        monkeypatch.setattr(depth, "datums", lambda *a, **k: {"NAVD88": navd88, "station": "Test", "distance_km": 1})
        monkeypatch.setattr(depth, "_ncei_guarded", series(ncei))
        monkeypatch.setattr(depth, "bluetopo_elevations", series(bluetopo))
        monkeypatch.setattr(depth, "_bt_gaps_ok", True)
        r = depth.LegCheck(status=status)
        depth.grid_check(r, *LEG, metres_from_feet(the_boat.min_depth_ft))
        return r.status
    return check


def test_grid_settles_an_undecided_leg(grid):
    assert grid(-10.0) == "PASS"
    assert grid(-4.0) == "FAIL"


def test_one_shallow_point_on_the_grid_fails(grid):
    assert grid(lambda i: -4.0 if i == 7 else -10.0) == "FAIL"


def test_a_gap_in_the_grid_is_not_taken_as_deep(grid):
    gap = lambda i: None if i == 7 else -10.0
    assert grid(gap) == "UNDECIDED"
    assert grid(gap, bluetopo=-10.0) == "PASS"   # the second grid knows the depth there
    assert grid(gap, bluetopo=-4.0) == "FAIL"
    assert grid(None) == "UNDECIDED"


def test_the_grid_is_brought_to_the_charts_datum(grid):
    """17.4 ft under NAVD88. With NAVD88 1 ft above MLLW only 16.4 ft are left at MLLW, with it 1 ft below, 18.4."""
    assert grid(-5.3) == "PASS"
    assert grid(-5.3, navd88=1.0) == "FAIL"
    assert grid(-5.3, navd88=-1.0) == "PASS"


def test_a_deep_grid_does_not_overrule_a_failed_chart(grid):
    assert grid(-50.0, status="FAIL") == "FAIL"


def test_the_depths_asked_for_follow_the_draft(the_boat):
    from dataclasses import replace
    deeper = replace(the_boat, draft_ft=7.5)
    assert (deeper.min_depth_ft, deeper.anchor_depth_ft, deeper.pass_depth_ft) == (18.5, 11.5, 13.5)
