"""The one rule for safe water (tools/safewater.py), and that all four of its users keep to it: a leg and the
path finder's grid, on US and on Canadian charts, given the same made-up chart."""
import itertools

import numpy as np
import pytest

from tools import chs, depth, safewater as sw
from tools import pathfinder as pf

MIN_M = 5.1                                      # 17 ft as a chart writes it
DEPTHS = [None, -2.0, 0.0, 1.8, 3.6, 5.0, 5.1, 5.2, 9.1, 20.0, 400.0]


@pytest.mark.parametrize("least, most, cls", [
    (5.1, 9.1, sw.OPEN), (20, None, sw.OPEN), (5.0, 9.1, sw.BAND), (3.6, None, sw.BAND), (None, 9.1, sw.BAND),
    (3.6, 5.1, sw.SHOAL), (0, 1.8, sw.SHOAL), (-2, 0, sw.SHOAL), (None, 0.0, sw.SHOAL), (None, None, sw.SHOAL),
])
def test_a_depth_area(least, most, cls):
    assert sw.depth_class(least, most, MIN_M) == cls


def test_unknown_is_never_open():
    for d in DEPTHS:
        assert sw.depth_class(None, d, MIN_M) != sw.OPEN
    assert sw.danger_blocks(None, 0.1)


def test_a_deeper_boat_never_finds_more_water():
    for least, most in itertools.product(DEPTHS, DEPTHS):
        cls = [sw.depth_class(least, most, m / 10) for m in range(1, 150)]
        assert cls == sorted(cls)


def test_the_painted_grid_gives_the_same_class_as_the_leg():
    """For every pair of depths and every minimum depth a chart can write."""
    for least, most in itertools.product(DEPTHS, DEPTHS):
        band, shoal = (np.array([sw.cm(v)]) for v in sw.limits(least, most))
        for m in range(1, 150):
            assert sw.classes(band, shoal, m / 10)[0] == sw.depth_class(least, most, m / 10), (least, most, m)
    for d in DEPTHS:
        for m in range(1, 150):
            assert sw.dangers_block(np.array([sw.danger_cm(d)]), m / 10)[0] == sw.danger_blocks(d, m / 10)


def test_a_danger_area_among_the_depth_areas():
    """Its limit closes the cell for every minimum depth deeper than it, and for no other."""
    for d in DEPTHS:
        for m in range(1, 150):
            assert (sw.class_of(sw.limits(20, 500)[0], sw.danger_limit(d), m / 10) == sw.SHOAL) == sw.danger_blocks(d, m / 10)


def test_a_grid_of_limits_is_kept_as_one_limit_is():
    many = np.array([-np.inf, -900.0, -2.0, 0.0, 5.1, 5.11, 319.99, 400.0, 11000.0, np.inf])
    assert sw.cms(many).tolist() == [sw.cm(float(v)) for v in many]
    assert sw.cms(many)[0] == sw.ALWAYS and sw.cms(many)[-1] == sw.NO_LIMIT
    assert sw.cm(11000.0) < sw.NO_LIMIT and sw.cm(-900.0) > sw.ALWAYS


# ---------------------------------------------------------------- the four users

M = 1 / 111_320


def box(lat, lon, half=0.004):
    return [[lon - half, lat - half], [lon - half, lat + half], [lon + half, lat + half], [lon + half, lat - half], [lon - half, lat - half]]


def shape(kind, lat, lon):
    return {"point": {"x": lon, "y": lat}, "area": {"rings": [box(lat, lon, 0.002)]},
            "line": {"paths": [[[lon - 0.003, lat], [lon + 0.003, lat]]]}}[kind]


def put(monkeypatch, country, areas, dangers):
    """The same chart for both ways to read it. areas: [(least, most)]; dangers: [(kind, shape, depth)].
    Returns (status of a leg across the middle, whether the grid's cell in the middle is closed, open or a band)."""
    lat, lon = (47.60, -122.45) if country == "US" else (49.0, -123.5)
    leg = (lat - 0.006, lon, lat + 0.006, lon)
    wide = [box(lat, lon, 0.1)]
    dlat, dlon, _, _ = pf.lattice()
    grid = pf.Grid(int((pf.LAT_N - lat) / dlat) - 15, int((lon - pf.LON_W) / dlon) - 15, 30, 30)
    polys = {(s, x): [] for s in pf.SCALES for x in ("Coverage_area", "Depth_Area", "Dredged_Area", "Land_Area")}
    layers = {}
    if country == "US":
        def feature(attrs, g):
            return {"attributes": attrs, "geometry": g}
        polys[("enc_harbour", "Coverage_area")] = [feature({"CATCOV": "coverage available"}, {"rings": wide})]
        polys[("enc_harbour", "Depth_Area")] = [feature({"DRVAL1": a, "DRVAL2": b}, {"rings": wide}) for a, b in areas]
        layers = {("enc_harbour", "coverage"): polys[("enc_harbour", "Coverage_area")], ("enc_harbour", "depth"): polys[("enc_harbour", "Depth_Area")]}
        for kind, form, d in dangers:
            key = "sounding" if kind == "sounding" else "rock" if kind == "rock" else f"{kind}_{'pt' if form == 'point' else form}"
            layers.setdefault(("enc_harbour", key), []).append(feature({"Z" if kind == "sounding" else "VALSOU": d}, shape(form, lat, lon)))
        monkeypatch.setattr(depth, "_area", None)
        monkeypatch.setattr(depth, "_in_salish_box", lambda *a: False)
        monkeypatch.setattr(depth, "_query_all", lambda *a, **k: {
            key: v if key[1] == "coverage" else depth._near([depth._prep(f) for f in v], *leg, 100 if key[1] in depth.HAZARD_LAYERS else 0)
            for key, v in layers.items()})
        status = depth.chart_check(*leg).status
    else:
        text = lambda v: "" if v is None else str(v)
        def obj(kind, g, n=itertools.count(), **attrs):
            return {"attributes": {"objectType": kind, "OBJECTID": str(next(n)), "compilationScale": "12000", **attrs}, "geometry": g}
        depths = [obj("DEPARE", {"rings": wide}, DRVAL1=text(a), DRVAL2=text(b)) for a, b in areas]
        name = {"rock": "UWTROC", "wreck": "WRECKS", "obstruction": "OBSTRN"}
        for kind, form, d in dangers:
            if kind == "sounding":
                depths.append(obj("SOUNDG", shape(form, lat, lon), Depth=text(d)))
        risks = [obj(name[k], shape(f, lat, lon), VALSOU=text(d)) for k, f, d in dangers if k != "sounding"]
        monkeypatch.setattr(chs, "_tile_depth", {})
        monkeypatch.setattr(chs, "_tile_answer_times", lambda k: None)
        monkeypatch.setattr(chs, "tiles_for_box", lambda *a: [(8, 33)])
        monkeypatch.setattr(chs, "tile_objects", lambda i, j, layer: depths if layer == chs.LAYER_DEPTHS else risks)
        monkeypatch.setattr(chs, "classes", lambda la, lo: np.full(la.shape, chs.WATER))
        monkeypatch.setattr(chs, "nonna_depths", lambda pts, radius_m=0: [None] * len(pts))
        status = chs.leg_check(*leg, MIN_M)["status"]
    monkeypatch.setattr(pf, "noaa_polygons", lambda g: polys)
    monkeypatch.setattr(depth, "hazards_in", lambda b, keys: {k: v for k, v in layers.items() if k[1] in keys})
    cls, hazard = pf.classify(pf.chart_depths(grid), MIN_M)
    at = grid.cell(lat, lon)
    return status, "closed" if hazard[at] or cls[at] not in (pf.OPEN, pf.BAND) else "band" if cls[at] == pf.BAND else "open"


SAME = {sw.OPEN: ("PASS", "open"), sw.BAND: ("UNDECIDED", "band"), sw.SHOAL: ("FAIL", "closed")}


@pytest.mark.parametrize("country", ["US", "Canada"])
@pytest.mark.parametrize("least, most", [(20.0, 50.0), (5.1, 9.1), (3.6, 9.1), (1.8, 3.6), (-2.0, 0.0), (None, 0.0), (None, 9.1), (None, None)])
def test_a_leg_and_the_grid_judge_a_depth_area_alike(monkeypatch, country, least, most):
    assert put(monkeypatch, country, [(least, most)], []) == SAME[sw.depth_class(least, most, MIN_M)]


DANGERS = [("rock", "point"), ("wreck", "point"), ("wreck", "area"), ("obstruction", "point"), ("obstruction", "area"), ("obstruction", "line")]


@pytest.mark.parametrize("country", ["US", "Canada"])
@pytest.mark.parametrize("kind, form", DANGERS)
@pytest.mark.parametrize("over_it", [None, -0.5, 0.0, 5.0, 5.1, 15.0])
def test_every_danger_counts_for_a_leg_and_for_the_grid(monkeypatch, country, kind, form, over_it):
    want = ("FAIL", "closed") if sw.danger_blocks(over_it, MIN_M) else ("PASS", "open")
    assert put(monkeypatch, country, [(20.0, 50.0)], [(kind, form, over_it)]) == want


@pytest.mark.parametrize("country", ["US", "Canada"])
@pytest.mark.parametrize("z", [-0.5, 0.0, 5.0, 5.1, 15.0])
def test_every_sounding_counts_for_a_leg_and_for_the_grid(monkeypatch, country, z):
    want = ("FAIL", "closed") if z < MIN_M else ("PASS", "open")
    assert put(monkeypatch, country, [(20.0, 50.0)], [("sounding", "point", z)]) == want
