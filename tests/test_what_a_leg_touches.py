"""What a leg crosses or passes near (depth._near), where along it, and the channel of a pass: against the same
question worked out here the slow, plain way. A shoal or rock missed here is missed by every depth check."""
import json
import math
import random

import pytest

from tools import depth
from tools.common import M_PER_DEG_LAT

LAT, LON = 47.60, -122.45
KX, KY = M_PER_DEG_LAT * math.cos(math.radians(LAT)), M_PER_DEG_LAT


def at(x, y):
    """[lon, lat] of a place x m east and y m north of the corner."""
    return [LON + x / KX, LAT + y / KY]


def feature(name, **geometry):
    """points=, paths=, rings= in metres, or a single point=."""
    if "point" in geometry:
        x, y = at(*geometry["point"])
        g = {"x": x, "y": y}
    else:
        g = {k: [at(*p) for p in v] if k == "points" else [[at(*p) for p in part] for part in v] for k, v in geometry.items()}
    return {"attributes": {"id": name}, "geometry": g}


def box(x0, y0, x1, y1):
    return [(x0, y0), (x0, y1), (x1, y1), (x1, y0), (x0, y0)]


def touched(features, a, b, buf=0, make=lambda fs: [depth._prep(f) for f in fs]):
    (lo1, la1), (lo2, la2) = at(*a), at(*b)
    return [f["id"] for f in depth._near(make(features), la1, lo1, la2, lo2, buf)]


# ---------------------------------------------------------------- the slow, plain way

def point_to_line(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    n = dx * dx + dy * dy
    t = 0 if n == 0 else min(1, max(0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / n))
    return math.hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy)


def line_to_line(a, b, c, d):
    side = lambda p, q, r: (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    if side(a, b, c) * side(a, b, d) < 0 and side(c, d, a) * side(c, d, b) < 0:
        return 0.0
    return min(point_to_line(a, c, d), point_to_line(b, c, d), point_to_line(c, a, b), point_to_line(d, a, b))


def within(p, rings):
    inside = False
    for r in rings:
        for (x1, y1), (x2, y2) in zip(r, r[1:]):
            if (y1 > p[1]) != (y2 > p[1]) and p[0] < (x2 - x1) * (p[1] - y1) / (y2 - y1) + x1:
                inside = not inside
    return inside


def distance(geometry, a, b):
    (kind, parts), = geometry.items()
    if kind in ("point", "points"):
        return min(point_to_line(p, a, b) for p in ([parts] if kind == "point" else parts))
    if kind == "rings" and (within(a, parts) or within(b, parts)):
        return 0.0
    return min(line_to_line(a, b, p, q) for part in parts for p, q in zip(part, part[1:]))


@pytest.mark.parametrize("seed", range(25))
def test_random_charts_against_the_plain_way(seed):
    """Points, lines and areas (some with a hole) scattered over 3 km, legs of every length and direction."""
    rnd = random.Random(seed)
    spot = lambda s=3000: (rnd.uniform(0, s), rnd.uniform(0, s))
    made = {}
    for i in range(60):
        x, y = spot()
        w, h = rnd.uniform(10, 900), rnd.uniform(10, 900)
        made[f"f{i}"] = rnd.choice([
            {"point": (x, y)}, {"points": [spot() for _ in range(3)]}, {"paths": [[(x, y), spot(), spot()], [spot(), spot()]]},
            {"rings": [box(x, y, x + w, y + h)]},
            {"rings": [box(x, y, x + w, y + h), box(x + w / 4, y + h / 4, x + w / 2, y + h / 2)[::-1]]}])
    chart = [feature(k, **g) for k, g in made.items()]
    for _ in range(12):
        a, b = spot(), spot()
        for buf in (0, 100):
            d = {k: distance(g, a, b) for k, g in made.items()}
            if any(abs(x - buf) < 1 and x for x in d.values()):          # too near the limit to tell on a rounded position
                continue
            assert sorted(touched(chart, a, b, buf)) == sorted(k for k, x in d.items() if x <= buf)


def test_a_leg_wholly_inside_a_shoal_touches_it():
    shoal = [feature("shoal", rings=[box(0, 0, 2000, 2000)])]
    assert touched(shoal, (900, 900), (1100, 900)) == ["shoal"]
    assert touched(shoal, (900, 900), (900, 900)) == ["shoal"]                # no length at all


def test_a_leg_in_the_hole_of_an_area_is_not_in_it():
    ringed = [feature("shoal", rings=[box(0, 0, 2000, 2000), box(500, 500, 1500, 1500)[::-1]])]
    assert touched(ringed, (900, 900), (1100, 1100)) == []
    assert touched(ringed, (900, 900), (1700, 900)) == ["shoal"]


def test_nothing_near():
    assert touched([], (0, 0), (100, 0)) == []
    assert touched([feature("rock", point=(5000, 5000)), feature("empty", rings=[])], (0, 0), (100, 0), 100) == []


def test_a_layer_of_points_made_at_once_answers_the_same():
    rnd = random.Random(7)
    rocks = [feature(str(i), point=(rnd.uniform(0, 3000), rnd.uniform(0, 3000))) for i in range(300)]
    for a, b in (((0, 0), (3000, 3000)), ((1500, 0), (1500, 2500))):
        got = touched(rocks, a, b, 100)
        assert got and touched(rocks, a, b, 100, make=depth._Layer.of_points) == got


# ---------------------------------------------------------------- the ready-to-use form kept on disk

SHAPES = [feature("rock", point=(10, 20)), feature("rocks", points=[(0, 0), (5, 5)]), feature("cable", paths=[[(0, 0), (9, 9)], [(20, 0), (30, 9), (40, 0)]]),
          feature("shoal", rings=[box(0, 0, 90, 90), box(30, 30, 60, 60)[::-1]]), {"attributes": {"id": "nowhere"}, "geometry": None}]


def test_the_kept_form_gives_the_same_features_back():
    back = depth._unpack(depth._pack(SHAPES), geometry=True)
    for f, old in zip(back, map(depth._prep, SHAPES)):
        assert (f["kind"], f["raw"]["attributes"]) == (old["kind"], old["raw"]["attributes"])
        assert f["bbox"] == pytest.approx(old["bbox"]) and len(f["parts"]) == len(old["parts"])
        assert all((p == q).all() for p, q in zip(f["parts"], old["parts"]))
    assert len(back) == 5 and back[3]["raw"]["geometry"] == json.loads(json.dumps(SHAPES[3]["geometry"]))
    assert "geometry" not in depth._unpack(depth._pack(SHAPES))[3]["raw"]


@pytest.mark.parametrize("shapes", [[], [SHAPES[4]], [SHAPES[4], SHAPES[0]]])
def test_the_kept_form_of_little_or_nothing(shapes):
    assert [f["raw"]["attributes"] for f in depth._unpack(depth._pack(shapes))] == [f["attributes"] for f in shapes]


# ---------------------------------------------------------------- where along the leg a bridge is

def frac(a, b, **geometry):
    (lo1, la1), (lo2, la2) = at(*a), at(*b)
    return depth._frac_along(feature("bridge", **geometry), la1, lo1, la2, lo2)


@pytest.mark.parametrize("geometry, share", [
    ({"paths": [[(250, -50), (250, 50)]]}, 0.25),                               # a cable straight across
    ({"paths": [[(700, -50), (700, 50)], [(200, -50), (200, 50)]]}, 0.2),       # met twice: the first
    ({"rings": [box(400, -50, 600, 50)]}, 0.5),                                 # an area: its middle
    ({"paths": [[(1100, -50), (1100, 50)]]}, 1.0),                              # just beyond the end
    ({"paths": [[(-30, -50), (-30, 50)]]}, 0.0),                                # just before the start
    ({"paths": [[(300, 40), (300, 90)]]}, 0.3),                                 # ends short of the leg
    ({"paths": [[(200, 0), (300, 0)]]}, 0.2),                                   # along the leg itself
])
def test_where_a_crossing_lies_along_the_leg(geometry, share):
    assert frac((0, 0), (1000, 0), **geometry) == pytest.approx(share, abs=0.001)


def test_a_crossing_without_a_shape_or_a_leg_without_length():
    assert frac((0, 0), (1000, 0), paths=[]) is None
    assert frac((0, 0), (0, 0), paths=[[(5, -5), (5, 5)]]) == 0.0


# ---------------------------------------------------------------- a chart that covers the leg

def test_two_overlapping_charts_cover_what_lies_in_both():
    charts = [feature("A", rings=[box(0, 0, 1000, 1000)]), feature("B", rings=[box(800, 0, 2000, 1000)])]
    pts = lambda *xs: [(at(x, 500)[1], at(x, 500)[0]) for x in xs]
    assert depth._covers(charts, pts(100, 900, 1900))
    assert not depth._covers(charts, pts(100, 900, 2100))
    assert not depth._covers([], pts(100)) and not depth._covers([{"geometry": None}], pts(100))


# ---------------------------------------------------------------- the channel of a pass

@pytest.fixture
def a_pass(monkeypatch):
    """A line of 2 km toward the east; the water within 300 m of it is the channel."""
    from tools import common
    here = lambda x, y: at(x, y)[::-1]
    monkeypatch.setattr(depth, "_corridors", None)
    monkeypatch.setattr(common, "records", lambda name: [{"name": "No line"}, {"name": "One point", "line": [here(0, 0)]},
                                                         {"name": "Narrows", "line": [here(0, 0), here(1000, 0), here(2000, 0)]}])
    return here


@pytest.mark.parametrize("a, b, name", [
    ((0, 0), (2000, 0), "Narrows"), ((0, 280), (2000, -280), "Narrows"), ((0, 0), (2000, 350), None), ((0, 0), (2400, 0), None),
    ((-600, 280), (2600, 280), None), ((900, 290), None, "Narrows"), ((900, 310), None, None)])
def test_a_leg_is_in_the_channel_only_with_all_of_it(a_pass, a, b, name):
    """Else open water's rule holds: 17 ft and 100 m from rocks, not 12 ft and 50 m."""
    assert depth.in_pass_channel(*a_pass(*a), *(a_pass(*b) if b else ())) == name


# ---------------------------------------------------------------- said in one line

def test_a_failed_leg_in_words():
    r = depth.LegCheck(buffer_m=50, need_ft=17, land=True, shoal_area_m=1.8, shoal_sounding_m=2.1, hazards=["rock", "wreck", "rock"], grid_min_ft_mllw=9.2)
    assert r.summary() == ("crosses land; crosses charted depths from 6 ft; sounding 7 ft within 50 m; "
                           "3 hazard(s) within 50 m (rock, wreck); grid minimum 9 ft MLLW")
    assert depth.LegCheck(reasons=["grid to MLLW", "no chart"]).summary() == "no chart"
    r.fail("twice"), r.fail("twice")
    assert (r.status, r.reasons) == ("FAIL", ["twice"]) and depth._ft(None) == "?"
