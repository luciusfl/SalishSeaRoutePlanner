"""The path finder's grid painted from a chart (pathfinder.chart_depths): made-up charts in the form the
NOAA server answers in, on 40 x 40 cells of 75 m in US waters, read back at the boat's 17 ft."""
import math

import numpy as np
import pytest

from tools import depth
from tools import pathfinder as pf

MIN_M = 17 / 3.280839895
OPEN, BAND, SHOAL, LAND, NODATA = pf.OPEN, pf.BAND, pf.SHOAL, pf.LAND, pf.NODATA
GENERAL, COASTAL, APPROACH, HARBOUR = pf.SCALES
N = 40


@pytest.fixture
def grid():
    dlat, dlon, _, _ = pf.lattice()
    return pf.Grid(int((pf.LAT_N - 47.6) / dlat), int((-122.45 - pf.LON_W) / dlon), N, N)


def ring(grid, r0, c0, r1, c1, hole=False):
    """The outline of rows r0..r1, columns c0..c1 (cell edges, fractions allowed): clockwise, a hole the other way."""
    y = lambda r: grid.north - r * grid.dlat
    x = lambda c: grid.west + c * grid.dlon
    out = [[x(c0), y(r0)], [x(c1), y(r0)], [x(c1), y(r1)], [x(c0), y(r1)], [x(c0), y(r0)]]
    return out[::-1] if hole else out


@pytest.fixture
def paint(grid, monkeypatch):
    """paint(areas, hazards): the (class, hazard) grids. areas: (scale, layer, outline(s), attributes);
    hazards: (layer, place, attributes), a place being (row, column) or an outline."""
    def run(areas, hazards=(), min_m=MIN_M, **kw):
        polys = {(s, x): [] for s in pf.SCALES for x in ("Coverage_area", "Depth_Area", "Dredged_Area", "Land_Area")}
        for scale, layer, boxes, attrs in areas:
            boxes = boxes if isinstance(boxes, list) else [boxes]
            rings = [ring(grid, *b) for b in boxes]
            polys[(scale, layer)].append({"attributes": attrs, "geometry": {"rings": rings}})
        haz = {}
        for layer, place, attrs in hazards:
            if layer.endswith("_line"):
                g = {"paths": [ring(grid, *place)[:2]]}          # its north edge
            elif len(place) == 2:
                g = {"x": grid.west + (place[1] + 0.5) * grid.dlon, "y": grid.north - (place[0] + 0.5) * grid.dlat}
            else:
                g = {"rings": [ring(grid, *place)]}
            haz.setdefault((COASTAL, layer), []).append({"attributes": attrs, "geometry": g})
        monkeypatch.setattr(pf, "noaa_polygons", lambda g: polys)
        monkeypatch.setattr(depth, "hazards_in", lambda box, keys: {k: v for k, v in haz.items() if k[1] in keys})
        return pf.classify(pf.chart_depths(grid, **kw), min_m)
    return run


ALL = (-1, -1, N + 1, N + 1)


def cover(scale, box=ALL):
    return (scale, "Coverage_area", box, {"CATCOV": "coverage available"})


def area(scale, box, least, most, layer="Depth_Area"):
    return (scale, layer, box, {"DRVAL1": least, "DRVAL2": most})


DEEP = [cover(HARBOUR), area(HARBOUR, ALL, 20, 50)]


@pytest.mark.parametrize("least, most, cls", [
    (20, 50, OPEN), (5.1, 9.1, OPEN),            # 17 ft as a chart writes it: 5.1 m
    (3.6, 9.1, BAND), (5.0, 9.1, BAND),
    (1.8, 3.6, SHOAL), (0, 5.1, SHOAL), (-3, 0, SHOAL),
])
def test_a_depth_area_closes_the_water_under_the_minimum(paint, least, most, cls):
    assert (paint([cover(HARBOUR), area(HARBOUR, ALL, least, most)])[0] == cls).all()


def test_a_shoal_closes_every_cell_it_touches(paint):
    """A quarter of a cell is enough: rows 10-12, columns 20-23 are touched, none beyond."""
    cls, _ = paint(DEEP + [area(HARBOUR, (10.8, 20.8, 12.2, 23.2), 0, 1.8)])
    want = np.full((N, N), OPEN)
    want[10:13, 20:24] = SHOAL
    assert (cls == want).all()


def test_land_closes_every_cell_it_touches_whatever_the_depth(paint):
    cls, _ = paint(DEEP + [(HARBOUR, "Land_Area", (10.8, 20.8, 12.2, 23.2), {})])
    want = np.full((N, N), OPEN)
    want[10:13, 20:24] = LAND
    assert (cls == want).all()


def test_no_chart_is_not_open_water(paint):
    cls, _ = paint([cover(HARBOUR, (-1, -1, N + 1, 20)), area(HARBOUR, ALL, 20, 50)])
    assert (cls[:, :20] == OPEN).all() and (cls[:, 20:] == NODATA).all()
    assert (paint([])[0] == NODATA).all()


def test_an_area_marked_no_coverage_does_not_count_as_charted(paint):
    cls, _ = paint([(HARBOUR, "Coverage_area", ALL, {"CATCOV": "no coverage available"}), area(HARBOUR, ALL, 20, 50)])
    assert (cls == NODATA).all()


def test_the_most_detailed_chart_decides(paint):
    """The harbour chart covers the left half only: there it rules, both ways; the rest is the coastal chart's."""
    left = (-1, -1, N + 1, 20)
    cls, _ = paint([cover(COASTAL), area(COASTAL, ALL, 0, 1.8), cover(HARBOUR, left), area(HARBOUR, left, 20, 50)])
    assert (cls[:, :19] == OPEN).all() and (cls[:, 20:] == SHOAL).all()
    cls, _ = paint([cover(COASTAL), area(COASTAL, ALL, 20, 50), cover(HARBOUR, left), area(HARBOUR, left, 0, 1.8)])
    assert (cls[:, :20] == SHOAL).all() and (cls[:, 20:] == OPEN).all()


def test_an_islet_only_on_the_detailed_chart_is_land(paint):
    cls, _ = paint([cover(COASTAL), area(COASTAL, ALL, 20, 50)] + DEEP + [(HARBOUR, "Land_Area", (15.4, 15.4, 15.6, 15.6), {})])
    assert cls[15, 15] == LAND and (cls == LAND).sum() == 1


def test_a_deep_basin_inside_a_shoal_stays_open(paint, grid, monkeypatch):
    """A shoal's outline with a hole in it: the hole is not shoal, the ring round it is."""
    shoal = {"attributes": {"DRVAL1": 0, "DRVAL2": 1.8},
             "geometry": {"rings": [ring(grid, 5, 5, 30, 30), ring(grid, 15, 15, 20, 20, hole=True)]}}
    polys = pf._polygons(shoal)
    assert len(polys) == 1 and len(polys[0]["coordinates"]) == 2
    painted = pf._paint(grid, polys, False)
    assert painted[10, 10] and not painted[17, 17] and painted[25, 25]


def test_a_shoal_inside_the_hole_of_another_area_is_still_painted(grid):
    f = {"geometry": {"rings": [ring(grid, 5, 5, 30, 30), ring(grid, 10, 10, 25, 25, hole=True), ring(grid, 15, 15, 20, 20)]}}
    painted = pf._paint(grid, pf._polygons(f), False)
    assert painted[7, 7] and not painted[12, 12] and painted[17, 17]


def test_a_dredged_channel_through_a_shoal_is_open_at_its_maintained_depth(paint):
    """Where it touches the shoal's cells the shoal still counts; the channel's own cells are open."""
    chart = [cover(HARBOUR), area(HARBOUR, (-1, -1, 18, N + 1), 0, 1.8), area(HARBOUR, (22, -1, N + 1, N + 1), 0, 1.8)]
    assert (paint(chart + [area(HARBOUR, (18, -1, 22, N + 1), 9, None, "Dredged_Area")])[0][19:21] == OPEN).all()
    assert (paint(chart + [area(HARBOUR, (18, -1, 22, N + 1), 3, None, "Dredged_Area")])[0][19:21] != OPEN).all()


def test_an_area_without_a_depth_does_not_open_water(paint):
    assert (paint([cover(HARBOUR), area(HARBOUR, ALL, None, None)])[0] == SHOAL).all()


@pytest.mark.parametrize("layer, attrs, blocks", [
    ("rock", {}, True), ("rock", {"VALSOU": 2.0}, True), ("rock", {"VALSOU": 0.0}, True), ("rock", {"VALSOU": 15.0}, False),
    ("wreck_pt", {}, True), ("wreck_pt", {"VALSOU": 15.0}, False), ("obstruction_pt", {}, True),
    ("sounding", {"Z": 3.0}, True), ("sounding", {"Z": 0.0}, True), ("sounding", {"Z": -1.0}, True), ("sounding", {"Z": 12.0}, False),
])
def test_a_rock_blocks_the_water_within_100_m(paint, grid, layer, attrs, blocks):
    _, hazard = paint(DEEP, [(layer, (20, 20), attrs)])
    if not blocks:
        assert not hazard.any()
        return
    dy = grid.dlat * 111_120
    dx = grid.dlon * 111_120 * math.cos(math.radians(47.6))
    rr, cc = np.mgrid[0:N, 0:N]
    off = np.hypot((rr - 20) * dy, (cc - 20) * dx)
    assert hazard[off <= 100].all()              # everything within 100 m ...
    assert not hazard[off > 160].any()           # ... and not far more


def test_a_rock_just_outside_the_grid_reaches_in(paint):
    _, hazard = paint(DEEP, [("rock", (-1, 20), {})])
    assert hazard[0, 20]


def test_two_soundings_near_each_other_the_shallower_counts(paint):
    for order in ((3.0, 12.0), (12.0, 3.0)):
        _, hazard = paint(DEEP, [("sounding", (20, 20), {"Z": z}) for z in order])
        assert hazard[20, 20]


@pytest.mark.parametrize("layer", ["obstruction_area", "wreck_area"])
@pytest.mark.parametrize("attrs, blocks", [({}, True), ({"VALSOU": 2.0}, True), ({"VALSOU": 15.0}, False)])
def test_a_foul_area_blocks_itself_and_100_m_around(paint, layer, attrs, blocks):
    cls, hazard = paint(DEEP, [(layer, (18.0, 18.0, 22.0, 22.0), attrs)])
    shut = (cls == SHOAL) | hazard
    assert shut[18:22, 18:22].all() == blocks and shut[17, 20] == blocks and shut[20, 22] == blocks
    assert not shut[14, 20] and not shut[20, 26]


@pytest.mark.parametrize("attrs, blocks", [({}, True), ({"CATOBS": "boom", "WATLEV": "7"}, True), ({"VALSOU": 2.0}, True), ({"VALSOU": 15.0}, False)])
def test_a_boom_blocks_itself_and_100_m_around(paint, attrs, blocks):
    _, hazard = paint(DEEP, [("obstruction_line", (20.5, 10, 20.5, 30), attrs)])
    assert hazard[20, 10:30].all() == blocks and hazard[19, 20] == blocks and hazard[21, 20] == blocks
    assert not hazard[16, 20] and not hazard[25, 20] and not hazard[20, 35]


def test_the_narrower_radius_of_a_pass_channel(paint):
    _, wide = paint(DEEP, [("rock", (20, 20), {})])
    _, narrow = paint(DEEP, [("rock", (20, 20), {})], hazard_m=depth.PASS_BUFFER_M)
    assert narrow[20, 20] and narrow.sum() < wide.sum()


def test_the_same_painting_serves_a_deeper_boat(paint):
    chart = [cover(HARBOUR), area(HARBOUR, ALL, 5.4, 9.1)]
    assert (paint(chart)[0] == OPEN).all()
    assert (paint(chart, min_m=20 / 3.280839895)[0] == BAND).all()
    assert (paint(chart, min_m=31 / 3.280839895)[0] == SHOAL).all()


def test_random_shoals_are_never_left_open(paint, grid):
    """Every cell a shoal reaches into is closed, wherever its edges fall in the cell."""
    rng = np.random.default_rng(1)
    boxes = []
    for _ in range(60):
        r, c = rng.uniform(1, N - 6, 2)
        h, w = rng.uniform(0.05, 4, 2)
        boxes.append((r, c, r + h, c + w))
    cls, _ = paint(DEEP + [area(HARBOUR, b, 0, 1.8) for b in boxes])
    for r0, c0, r1, c1 in boxes:
        assert (cls[int(r0 + 1e-3):math.ceil(r1 - 1e-3), int(c0 + 1e-3):math.ceil(c1 - 1e-3)] == SHOAL).all()


# ---------------------------------------------------------------- when a tile is painted again

@pytest.fixture
def tile(monkeypatch, tmp_path):
    """tile(has_lines): the tile painted now, from a hazard list with or without the obstruction lines."""
    from tools import common, encupdates
    monkeypatch.setattr(pf, "GRID_CACHE", tmp_path)
    monkeypatch.setattr(common, "PLAN", False)
    monkeypatch.setattr(encupdates, "due_since", lambda *a, **k: None)
    def run(has_lines=True, painted=1):
        monkeypatch.setattr(depth, "hazards_whole", lambda: has_lines)
        monkeypatch.setattr(pf, "chart_depths", lambda g: {k: np.full((2, 2), painted) for k in pf.DEPTH_KEYS})
        return pf.tile(3, 5, pf.CELL_M, log=lambda m: None)
    return run


def test_a_tile_of_an_older_painting_is_used_in_a_plan_and_painted_again_after(tile, monkeypatch):
    from tools import common
    now = pf.GRID_PAINT
    monkeypatch.setattr(pf, "GRID_PAINT", now - 1)
    tile(painted=1)
    assert not pf.tile_due(3, 5)
    monkeypatch.setattr(pf, "GRID_PAINT", now)
    assert pf.tile_due(3, 5)
    monkeypatch.setattr(common, "PLAN", True)
    monkeypatch.setattr(common, "want_refresh", lambda *a: None)
    monkeypatch.setattr(common, "used_due", lambda *a: None)
    assert (pf.tile(3, 5, pf.CELL_M)["base"] == 1).all()       # no waiting for the painting
    monkeypatch.setattr(common, "PLAN", False)
    assert (tile(painted=2)["base"] == 2).all()
    assert not pf.tile_due(3, 5)


def test_a_tile_painted_without_the_obstruction_lines_stays_due(tile):
    tile(has_lines=False)
    assert pf.tile_due(3, 5)
    tile(has_lines=True, painted=2)
    assert not pf.tile_due(3, 5)


# ---------------------------------------------------------------- a real chart, saved

@pytest.fixture
def blakely_rock(monkeypatch):
    """The server's own answers around Blakely Rock, cut to 30 x 30 cells (tests/data/blakely_rock.json)."""
    import json
    from pathlib import Path
    d = json.loads((Path(__file__).parent / "data" / "blakely_rock.json").read_text(encoding="utf-8"))
    polys = {(s, x): d["polygons"].get(f"{s}|{x}", []) for s in pf.SCALES for x in ("Coverage_area", "Depth_Area", "Dredged_Area", "Land_Area")}
    haz = {tuple(k.split("|")): v for k, v in d["hazards"].items()}
    monkeypatch.setattr(pf, "noaa_polygons", lambda g: polys)
    monkeypatch.setattr(depth, "hazards_in", lambda box, keys: {k: v for k, v in haz.items() if k[1] in keys})
    grid = pf.Grid(*d["grid"])
    cls, hazard = pf.classify(pf.chart_depths(grid), MIN_M)
    return grid, cls, (cls != OPEN) & (cls != BAND) | hazard, d


def test_a_real_chart_reads_as_the_sailor_sees_it(blakely_rock):
    grid, cls, shut, _ = blakely_rock
    at = lambda la, lo: grid.cell(la, lo)
    assert cls[at(47.5946, -122.4806)] == LAND                 # Blakely Rock
    assert cls[at(47.5855, -122.4960)] == LAND                 # Restoration Point, Bainbridge Island
    assert shut[at(47.5968, -122.4803)]                        # the shoal running north from the rock
    r, c = at(47.5946, -122.4806)
    assert cls[r, c + 8] == OPEN and cls[r, c - 8] == OPEN     # deep water 600 m to either side
    assert 0.6 < (~shut).mean() < 0.9


def test_on_a_real_chart_no_open_cell_has_a_shoal_sounding_or_rock_in_it(blakely_rock):
    grid, _, shut, d = blakely_rock
    n = 0
    for layer, feats in d["hazards"].items():
        for f in feats:
            a, g = f["attributes"], f["geometry"]
            z = a.get("Z") if "sounding" in layer else a.get("VALSOU")
            if "x" in g and (z is None or z < 5.1):
                cell = grid.cell(g["y"], g["x"])
                if g["y"] < grid.north and g["x"] > grid.west and grid.inside(*cell):
                    n += 1
                    assert shut[cell], (layer, f)
    assert n >= 13                               # as many as the excerpt holds


@pytest.mark.parametrize("band_cm, feet", [(540, 5.4 * 3.280839895), (-200, -2 * 3.280839895), (pf.safewater.ALWAYS, 0.0), (pf.safewater.NO_LIMIT, None)])
def test_the_charted_depth_at_a_point_is_a_depth_never_a_marker(monkeypatch, band_cm, feet):
    """An area without a least depth may be dry (0 ft); a cell only a danger reaches has no charted depth."""
    monkeypatch.setattr(pf, "tile", lambda *a, **k: {"base": np.full((pf.TILE, pf.TILE), pf.WATER), "band": np.full((pf.TILE, pf.TILE), band_cm)})
    assert pf.charted_depths_ft([(47.60, -122.45)]) == [None if feet is None else pytest.approx(feet)]
