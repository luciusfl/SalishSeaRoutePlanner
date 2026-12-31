"""The path finder from the points given to the waypoints handed over: made-up water, the charts' reading left out
(test_chart_grid.py) and the leg check a plain rule, so every step between is the planner's own."""
import math

import numpy as np
import pytest

from tools import anchorages, chs, common, depth
from tools import pathfinder as pf
from tools.pathfinder import LAND, OPEN, SHOAL, Point

SOUTH, WEST = 47.60, -122.50                      # US waters: no Canadian chart is asked for names


@pytest.fixture
def sea(monkeypatch, the_boat):
    """sea.paint(rows, columns, class) in cells of the box searched first (0, 0: its north-west corner), sea.route(points)."""
    class Sea:
        painted, boxes, lines, checked, low, words = [], [], [], [], [], []
        rule = staticmethod(lambda *leg: "PASS")

        def __init__(self):
            for k in ("painted", "boxes", "lines", "checked", "low", "words"):
                setattr(self, k, [])

        def place(self, r, c):
            """The position of a cell, counted from the lattice's cell at SOUTH, WEST (rows toward the south)."""
            return self.origin.latlon(r, c)

        def paint(self, r0, r1, c0, c1, cls):
            self.painted.append((r0, r1, c0, c1, cls))

        def route(self, *points, **kw):
            pts = [Point(*self.place(r, c), name) for r, c, name in points]
            return pf.find_route(the_boat, pts, log=self.words.append, **kw)

    s = Sea()
    s.origin = pf.Grid(*pf.Grid(0, 0, *pf.lattice()[2:]).cell(SOUTH, WEST), 1, 1)

    def layer(grid, items, fill, dtype):
        out = np.full((grid.nrow, grid.ncol), fill, dtype=dtype)
        dr, dc = s.origin.r0 - grid.r0, s.origin.c0 - grid.c0
        for r0, r1, c0, c1, v in items:
            out[max(0, r0 + dr):max(0, r1 + dr), max(0, c0 + dc):max(0, c1 + dc)] = v
        return out

    def window(grid, min_m, pass_m, log):
        s.boxes.append(grid)
        assert (round(min_m * 3.28084, 1), round(pass_m * 3.28084, 1)) == (17, 12)
        return layer(grid, s.painted, OPEN, np.uint8), np.zeros((grid.nrow, grid.ncol), dtype=bool)

    def low_crossings(grid, air, log):
        assert air == 65
        items = []
        for r0, r1, c0, c1 in s.low:
            (n, w), (so, e) = s.place(r0 - 0.4, c0 - 0.4), s.place(r1 - 1.4, c1 - 1.4)
            items.append(("Low Bridge", "20 ft", {"type": "Polygon", "coordinates": [[[w, n], [e, n], [e, so], [w, so], [w, n]]]}, n, w))
        return layer(grid, [(*x, 1) for x in s.low], 0, np.uint8).astype(bool), items

    def check_leg(*leg, **k):
        *leg, boat = leg
        s.checked.append(leg)
        return depth.LegCheck(status=s.rule(*leg), reasons=[] if s.rule(*leg) == "PASS" else ["shoal"])
    monkeypatch.setattr(pf, "window", window)
    monkeypatch.setattr(pf, "low_crossings", low_crossings)
    monkeypatch.setattr(pf, "land_names", lambda grid: [])
    monkeypatch.setattr(pf, "_behind_bridge_fine", lambda *a: [])
    monkeypatch.setattr(anchorages, "named_waters", lambda: [])
    monkeypatch.setattr(depth, "check_leg", check_leg)
    monkeypatch.setattr(depth, "use_area", lambda *a: None)
    monkeypatch.setattr(common, "records", lambda name: s.lines if name == "passes" else [])
    return s


def cells(sea, r):
    g = sea.origin
    return [(math.floor((g.north - w.lat) / g.dlat), math.floor((w.lon - g.west) / g.dlon)) for w in r.waypoints]


def crosses(sea, r, box):
    """Whether a leg of the route enters the box (rows and columns of cells), looked at every 10 m."""
    r0, r1, c0, c1 = box
    pts = [p for a, b in zip(r.waypoints, r.waypoints[1:]) for p in common.points_along(a.lat, a.lon, b.lat, b.lon, 10)]
    g = sea.origin
    return any(r0 <= (g.north - la) / g.dlat < r1 and c0 <= (lo - g.west) / g.dlon < c1 for la, lo in pts)


# ---------------------------------------------------------------- the way

def test_open_water_is_one_straight_leg(sea):
    r = sea.route((0, 0, "Start"), (30, 70, "End"))
    assert [w.name for w in r.waypoints] == ["Start", "End"] and cells(sea, r) == [(0, 0), (30, 70)]
    assert r.legs[0]["status"] == "PASS" and not r.moved and not r.notes
    assert r.path_nm == pytest.approx(math.hypot(30 * 75, 70 * 75) / 1852, rel=0.03)


@pytest.mark.parametrize("cls", [SHOAL, LAND, pf.NODATA])
def test_round_what_is_closed(sea, cls):
    box = (-20, 20, 30, 36)
    sea.paint(*box, cls)
    r = sea.route((0, 0, "Start"), (0, 70, "End"))
    assert len(r.waypoints) > 2 and not crosses(sea, r, box) and len(sea.boxes) == 1


def test_by_way_of_the_points_given(sea):
    r = sea.route((0, 0, "Start"), (25, 35, "Via"), (0, 70, "End"))
    assert [w.name for w in r.waypoints] == ["Start", "Via", "End"]
    assert cells(sea, r)[1] == (25, 35)


def test_the_way_round_lies_outside_the_first_box(sea):
    """A wall across the whole first box: a larger one is searched before giving up."""
    wall = (-90, 90, 30, 33)
    sea.paint(*wall, LAND)
    r = sea.route((0, 0, "Start"), (0, 70, "End"))
    assert len(sea.boxes) == 2 and sea.boxes[1].nrow > sea.boxes[0].nrow and not crosses(sea, r, wall)


def test_no_way_at_all(sea):
    sea.paint(-2000, 2000, 30, 33, LAND)
    with pytest.raises(LookupError, match="no route by water|deep enough"):
        r = sea.route((0, 0, "Start"), (0, 70, "End"))
        raise LookupError(f"deep enough water {r.moved}") if r.moved else AssertionError(r.waypoints)


# ---------------------------------------------------------------- the ends

def test_a_start_on_a_shoal_moves_to_the_nearest_deep_water_and_says_so(sea):
    sea.paint(-3, 4, -3, 4, SHOAL)
    r = sea.route((0, 0, "Marina"), (0, 70, "End"))
    r0, c0 = cells(sea, r)[0]
    assert max(abs(r0), abs(c0)) == 4 and r.waypoints[0].name == "Off Marina" and "Marina is in water shallower than 17 ft" in r.moved[0]


def test_a_start_too_far_from_deep_water(sea):
    sea.paint(-60, 61, -60, 61, SHOAL)
    with pytest.raises(LookupError, match="Marina: no water of 17 ft within 2 nm"):
        sea.route((0, 0, "Marina"), (0, 150, "End"))


def test_a_deep_basin_behind_a_bar_starts_outside_the_bar(sea):
    sea.paint(-8, 9, -8, 9, SHOAL)
    sea.paint(-3, 4, -3, 4, OPEN)
    r = sea.route((0, 0, "Marina"), (0, 70, "End"))
    r0, c0 = cells(sea, r)[0]
    assert max(abs(r0), abs(c0)) == 9 and len(sea.boxes) == 2
    assert len(r.moved) == 1 and "closed off from the rest of the route" in r.moved[0]


# ---------------------------------------------------------------- a bridge too low

def test_a_low_bridge_is_gone_round(sea):
    sea.low.append((-20, 20, 34, 36))
    r = sea.route((0, 0, "Start"), (0, 70, "End"))
    assert not crosses(sea, r, (-20, 20, 34, 36))


def test_behind_a_low_bridge_there_is_no_route(sea):
    sea.paint(-10, 11, -10, 11, LAND)
    sea.paint(-4, 5, -4, 5, OPEN)
    sea.paint(0, 1, 4, 11, OPEN)                   # its only way out, under the bridge
    sea.low.append((-1, 2, 7, 9))
    with pytest.raises(pf.NoRoute, match="End lies in water cut off from Lagoon by.*Low Bridge.*20 ft"):
        sea.route((0, 0, "Lagoon"), (0, 70, "End"))


def test_a_point_moved_out_from_behind_a_bridge_is_no_route(sea, monkeypatch):
    sea.low.append((40, 42, 40, 42))
    sea.paint(-3, 4, -3, 4, SHOAL)
    monkeypatch.setattr(pf, "_behind_bridge_fine", lambda p, target, items: [("Low Bridge", "20 ft", (47.6, -122.5))])
    with pytest.raises(pf.NoRoute, match="Marina lies in water cut off"):
        sea.route((0, 0, "Marina"), (0, 70, "End"))
    monkeypatch.setattr(pf, "_behind_bridge_fine", lambda *a: (_ for _ in ()).throw(RuntimeError("down")))
    assert sea.route((0, 0, "Marina"), (0, 70, "End")).moved and any("could not be checked" in x for x in sea.words)


# ---------------------------------------------------------------- the check of the legs

def test_a_leg_that_fails_is_split_until_it_follows_the_water_searched(sea):
    """The leg check sees a rock the grid did not: a leg may pass it only where the path did."""
    sea.paint(-15, 12, 30, 36, SHOAL)
    sea.rule = lambda la1, lo1, la2, lo2: "PASS" if common.distance_m(la1, lo1, la2, lo2) < 1500 else "UNDECIDED"
    r = sea.route((0, 0, "Start"), (0, 70, "End"))
    assert all(l["status"] == "PASS" and l["nm"] <= 0.81 for l in r.legs) and len(r.legs) > 3 and not r.notes
    assert not crosses(sea, r, (-15, 12, 30, 36))


def test_a_leg_that_fails_however_short_is_told(sea):
    sea.rule = lambda *leg: "FAIL"
    r = sea.route((0, 0, "Start"), (0, 6, "End"))
    assert r.notes and "depth check FAIL: shoal" in r.notes[0] and {l["status"] for l in r.legs} == {"FAIL"}
    n = len(sea.checked)
    r = sea.route((0, 0, "Start"), (0, 6, "End"), check=False)
    assert len(sea.checked) == n and {l["status"] for l in r.legs} == {"not checked"}


# ---------------------------------------------------------------- a pass line drawn by hand

@pytest.fixture
def narrows(sea):
    """Land across everything but a gap too narrow for a cell, with a line through it of 4 points, bent."""
    sea.paint(-2000, 2000, 30, 41, LAND)
    pts = [sea.place(*p) for p in ((0, 26), (0, 32), (2, 38), (2, 45))]
    sea.lines.append({"name": "Narrows", "line": pts, "line_depth_ft": 20})
    west, east = sea.place(0, 30)[1], sea.place(0, 40)[1]
    sea.rule = lambda la1, lo1, la2, lo2: "FAIL" if max(lo1, lo2) > west and min(lo1, lo2) < east else "PASS"     # across the land
    return [tuple(round(x, 5) for x in p) for p in pts]


@pytest.mark.parametrize("back", [False, True])
def test_the_stored_line_is_the_way_through(sea, narrows, back):
    ends = [(0, 0, "Start"), (2, 70, "End")]
    r = sea.route(*(ends[::-1] if back else ends))
    got = [(round(w.lat, 5), round(w.lon, 5)) for w in r.waypoints]
    inner = narrows[1:3][::-1] if back else narrows[1:3]
    k = got.index(inner[0])
    assert got[k + 1] == inner[1] and r.legs[k]["status"] == "stored line"
    assert all(not 30 <= c < 41 for i, (_, c) in enumerate(cells(sea, r)) if i not in (k, k + 1))


def test_where_the_water_lets_her_go_straight_the_line_is_not_followed(sea, narrows):
    sea.rule = lambda *leg: "PASS"
    assert not set(narrows[1:3]) & {(round(w.lat, 5), round(w.lon, 5)) for w in sea.route((0, 0, "Start"), (2, 70, "End")).waypoints}


def test_a_line_kept_too_shallow_for_this_boat_does_not_open(sea, narrows):
    sea.lines[0]["line_depth_ft"] = 11
    with pytest.raises(LookupError):
        r = sea.route((0, 0, "Start"), (2, 70, "End"))
        raise LookupError if r.moved else AssertionError
    sea.lines[0]["least_depth_ft"] = 5             # a shallow pass: its tide is checked at passing instead
    assert any(l["status"] == "stored line" for l in sea.route((0, 0, "Start"), (2, 70, "End")).legs)


def test_a_line_is_joined_at_its_ends_not_from_the_side(sea, narrows):
    """A pocket of deep water beside the line, a shorter way onto it: the chart's shoal lies between, less than a cell wide."""
    pocket = (2, 60, 30, 37)
    sea.paint(*pocket, OPEN)
    r = sea.route((40, 28, "Start"), (2, 70, "End"))
    assert any(l["status"] == "stored line" for l in r.legs) and not crosses(sea, r, (2, 25, 31, 37))


def test_a_line_does_not_open_a_bridge_too_low(sea, narrows):
    sea.low.append((-2, 5, 34, 36))
    with pytest.raises(LookupError):
        r = sea.route((0, 0, "Start"), (2, 70, "End"))
        raise LookupError if r.moved else AssertionError


def test_bends_a_straight_leg_can_skip_are_skipped_only_where_the_check_passes(monkeypatch):
    wps = [Point(47.6 + 0.01 * i, -122.5, str(i)) for i in range(6)]
    asked = []

    def check(la1, lo1, la2, lo2):
        asked.append((round((la1 - 47.6) * 100), round((la2 - 47.6) * 100)))
        return depth.LegCheck(status="PASS" if asked[-1] in ((1, 3),) else "FAIL")
    out, status = pf._skip_line_points(wps, ["a", "b", "c", "d", "e", None], {1, 2, 3, 4}, check)
    assert [w.name for w in out] == ["0", "1", "3", "4", "5"] and asked == [(1, 3), (1, 4)]
    assert [s if isinstance(s, (str, type(None))) else s.status for s in status] == ["a", "PASS", "d", "e", None]


def test_in_along_a_line_and_back_out_is_two_stretches():
    pts = [(0.0, 0.0), (0.0, 10.0), (0.0, 20.0)]
    on = {(0, c): ("Narrows", pts, c / 10) for c in range(21)}
    path = [(0, c) for c in range(0, 16)] + [(0, c) for c in range(14, -1, -1)]
    runs = pf._line_runs(path, on)
    assert [(i, j) for i, j, *_ in runs] == [(0, 15), (15, 30)]
    assert runs[0][3] == [(0.0, 0.0), (0.0, 10.0), (0.0, 15.0)] and runs[1][3] == runs[0][3][::-1]
    assert pf._line_runs([(5, c) for c in range(9)], on) == [] and pf._line_runs([(5, 0), (0, 4), (5, 9)], on) == []


def test_a_step_beside_the_line_still_follows_it():
    pts = [(0.0, 0.0), (0.0, 10.0), (0.0, 20.0)]
    on = {(0, c): ("Narrows", pts, c / 10) for c in range(21)}
    path = [(0, c) if c not in (7, 8) else (1, c) for c in range(21)]
    assert [(i, j, n) for i, j, n, _ in pf._line_runs(path, on)] == [(0, 20, "Narrows")]


# ---------------------------------------------------------------- names

def test_waypoints_are_named_after_land_near_them_or_the_water(sea, monkeypatch):
    sea.paint(-20, 20, 30, 36, LAND)
    la, lo = sea.place(20, 33)
    monkeypatch.setattr(pf, "land_names", lambda grid: [("Test Point", [[lo, la]], 1.0)])
    r = sea.route((0, 0, "Start"), (0, 70, "End"))
    inner = [w.name for w in r.waypoints[1:-1]]
    assert inner[0] == "Off Test Point" and inner[1:] == [f"Off Test Point {k + 2}" for k in range(len(inner) - 1)]
    monkeypatch.setattr(pf, "land_names", lambda grid: [])
    big, small = ([[lo - d, la - d], [lo - d, la + d], [lo + d, la + d], [lo + d, la - d], [lo - d, la - d]] for d in (0.5, 0.1))
    waters = [{"name": "Big Sound", "rings": [big]}, {"name": "Small Bay", "rings": [small]}, {"name": "Salish Sea", "rings": [small]}]
    monkeypatch.setattr(anchorages, "named_waters", lambda: waters)
    assert sea.route((0, 0, "Start"), (0, 70, "End")).waypoints[1].name == "In Small Bay"


def test_the_points_given_keep_their_names_though_the_same(sea):
    assert [w.name for w in sea.route((0, 0, "Home"), (20, 35, "Buoy"), (0, 5, "Home")).waypoints] == ["Home", "Buoy", "Home"]


def test_the_nearest_land_gives_the_name():
    def land(name, north_nm, size=1.0):
        return name, [[-122.5, 47.6 + north_nm / 60]], size
    assert pf._land_name(47.6, -122.5, [land("Far", 0.9), land("Near", 0.3)]) == "Near"
    assert pf._land_name(47.6, -122.5, [land("Island", 0.30, 9.0), land("Point", 0.35, 0.1)]) == "Point"     # as good as equal: the smaller
    assert pf._land_name(47.6, -122.5, [land("Too far", 1.1)]) == ""


def test_in_canadian_waters_the_canadian_charts_name_it(monkeypatch):
    monkeypatch.setattr(chs, "land_name_near", lambda la, lo, m: "Helen Point")
    waters = [("Active Pass", 48.8, -123.4, 48.9, -123.2)]
    monkeypatch.setattr(pf, "_water_name", lambda la, lo, w: w[0][0] if w else "")
    assert pf._place_name(48.86, -123.35, [], waters) == "Off Helen Point"
    assert pf._place_name(47.60, -122.45, [], waters) == "In Active Pass" and pf._place_name(47.60, -122.45, [], []) == ""

    def down(*a):
        raise RuntimeError("down")
    monkeypatch.setattr(chs, "land_name_near", down)
    assert pf._place_name(48.86, -123.35, [], waters) == "In Active Pass"


@pytest.mark.parametrize("attributes, cable, bridge", [({"VERCLR": 30.0}, 30.0, 30.0), ({"VERCLR": 30.0, "VERCCL": 25.0}, 25.0, 30.0), ({}, None, None)])
def test_under_a_cable_the_safe_clearance_counts(attributes, cable, bridge):
    assert (depth.charted_clearance("cable", attributes), depth.charted_clearance("bridge_line", attributes)) == (cable, bridge)


def test_the_first_box_reaches_beyond_the_points():
    near, far = [Point(47.6, -122.5), Point(47.61, -122.5)], [Point(47.0, -122.5), Point(48.0, -122.5)]
    assert pf._first_margin(near) == pf.MARGIN_NM and pf._first_margin(far) == pytest.approx(60 * pf.MARGIN_FRAC)
    e = pf._box_around(near, 3, pf.CELL_M).envelope()
    assert e["ymin"] == pytest.approx(47.55, abs=0.002) and e["ymax"] == pytest.approx(47.66, abs=0.002)
    assert e["xmin"] == pytest.approx(-122.574, abs=0.002) and e["xmax"] == pytest.approx(-122.426, abs=0.002)


def test_the_lands_of_the_box(monkeypatch):
    lands = [{"attributes": {"OBJNAM": n}, "geometry": {"rings": [[[x, 47.61], [x + 0.01, 47.62]]]}} for n, x in (("Here", -122.49), ("Away", -121.0), (None, -122.49))]
    monkeypatch.setattr(anchorages, "_enc_query", lambda svc, *a: lands if svc == "enc_harbour" else [])
    got = pf.land_names(pf.Grid.around(47.6, -122.5, 47.7, -122.4))
    assert [(n, len(p)) for n, p, _ in got] == [("Here", 2)] and got[0][2] == pytest.approx(0.0001)


# ---------------------------------------------------------------- points from the command line

def test_points_as_typed(tmp_path):
    f = tmp_path / "wps.json"
    f.write_text('{"waypoints": [{"lat": 48, "lon": -123, "name": "C"}, {"lat": 48.1, "lon": -123}]}', encoding="utf-8")
    assert pf.parse_points(["47.6,-122.5,Echo Bay, Sucia", "47.7,-122.4", str(f)]) == [
        Point(47.6, -122.5, "Echo Bay, Sucia"), Point(47.7, -122.4, ""), Point(48.0, -123.0, "C"), Point(48.1, -123.0, "")]
