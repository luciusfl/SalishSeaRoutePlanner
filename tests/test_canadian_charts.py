"""The Canadian charts: the server's objects read (chs._parse_tile_depth), painted for the path finder and
checked along a leg. Made-up objects with the fields and text values the service really sends."""
import math

import numpy as np
import pytest

from tools import chs, depth
from tools import pathfinder as pf

LEG = (49.000, -123.500, 49.010, -123.500)       # due north, 1.1 km
M = 1 / 111_120                                  # a metre in degrees of latitude
MX = M / math.cos(math.radians(49.005))          # and of longitude


def box(s, w, n, e, hole=False):
    r = [[w, s], [w, n], [e, n], [e, s], [w, s]]
    return r[::-1] if hole else r


WIDE = box(48.9, -123.7, 49.1, -123.3)


def obj(kind, geometry, scale="12000", n=[0], **attrs):
    n[0] += 1
    return {"attributes": {"objectType": kind, "cellName": "CA570000", "OBJECTID": str(n[0]), "compilationScale": scale, **attrs},
            "geometry": geometry}


def area(ring, least, most, scale="12000", **more):
    return obj("DEPARE", {"rings": ring if isinstance(ring[0][0], list) else [ring]}, scale, DRVAL1=least, DRVAL2=most, **more)


DEEP = area(WIDE, "20", "50")


@pytest.fixture
def chart(monkeypatch):
    """chart(depths, dangers): the objects the service answers with, in one tile, all of it charted water."""
    def use(depths, dangers=(), classes=lambda la, lo: np.full(la.shape, chs.WATER)):
        monkeypatch.setattr(chs, "_tile_depth", {})
        monkeypatch.setattr(chs, "_tile_answer_times", lambda k: None)       # nothing kept
        monkeypatch.setattr(chs, "tiles_for_box", lambda *a: [(8, 33)])
        monkeypatch.setattr(chs, "tile_objects", lambda i, j, layer: list(depths if layer == chs.LAYER_DEPTHS else dangers))
        monkeypatch.setattr(chs, "classes", classes)
        monkeypatch.setattr(chs, "nonna_depths", lambda pts, radius_m=0: [None] * len(pts))
    return use


def leg(buffer_m=100):
    return chs.leg_check(*LEG, 17 / 3.280839895, buffer_m)


@pytest.mark.parametrize("least, most, status", [
    ("20", "50", "PASS"), ("5.1", "9.1", "PASS"), ("2", "10", "UNDECIDED"), ("2", "5", "FAIL"),
    ("0", "2", "FAIL"), ("-1.5", "0", "FAIL"),
    ("", "0", "FAIL"),                           # a drying area: the service sends no least depth
])
def test_depth_area(chart, least, most, status):
    chart([area(WIDE, least, most)])
    assert leg()["status"] == status


def test_a_shoal_across_the_leg_fails(chart):
    chart([area([WIDE, box(49.004, -123.51, 49.006, -123.49, hole=True)], "20", "50"),
           area(box(49.004, -123.51, 49.006, -123.49), "0", "2")])
    assert leg()["status"] == "FAIL"


def test_the_most_detailed_chart_decides(chart):
    chart([area(WIDE, "20", "50", "12000"), area(WIDE, "0", "2", "45000")])
    assert leg()["status"] == "PASS"
    chart([area(WIDE, "20", "50", "45000"), area(WIDE, "0", "2", "12000")])
    assert leg()["status"] == "FAIL"


def test_land_fails(chart):
    chart([DEEP], classes=lambda la, lo: np.where(abs(la - 49.005) < 0.001, chs.LAND, chs.WATER))
    assert leg()["status"] == "FAIL"


def test_water_without_a_depth_is_not_deep(chart):
    chart([area(box(48.9, -123.7, 49.005, -123.3), "20", "50")])
    assert leg()["status"] == "FAIL"


@pytest.mark.parametrize("none", [chs.NO_CHART, chs.UNKNOWN])
def test_a_leg_running_off_the_chart_does_not_pass(chart, none):
    """Half of it was looked at, no more."""
    chart([area(box(48.9, -123.7, 49.005, -123.3), "20", "50")], classes=lambda la, lo: np.where(la > 49.005, none, chs.WATER))
    r = leg()
    assert r["status"] == "UNDECIDED" and any("no Canadian chart" in x for x in r["reasons"])
    chart([area(box(48.9, -123.7, 49.005, -123.3), "0", "2")], classes=lambda la, lo: np.where(la > 49.005, none, chs.WATER))
    assert leg()["status"] == "FAIL"


def test_no_canadian_chart_at_all(chart):
    chart([], classes=lambda la, lo: np.full(la.shape, chs.NO_CHART))
    assert leg()["status"] == "NO CHART DATA"


def off(east_m):
    return {"x": -123.5 + east_m * MX, "y": 49.005}


@pytest.mark.parametrize("kind", ["UWTROC", "WRECKS", "OBSTRN"])
@pytest.mark.parametrize("attrs, status", [({}, "FAIL"), ({"VALSOU": ""}, "FAIL"), ({"VALSOU": "2.1"}, "FAIL"),
                                           ({"VALSOU": "0"}, "FAIL"), ({"VALSOU": "15"}, "PASS")])
def test_rocks_wrecks_and_obstructions(chart, kind, attrs, status):
    chart([DEEP], [obj(kind, off(90), **attrs)])
    assert leg()["status"] == status
    chart([DEEP], [obj(kind, off(130), **attrs)])
    assert leg()["status"] == "PASS"


@pytest.mark.parametrize("z, status", [("3", "FAIL"), ("0", "FAIL"), ("-0.6", "FAIL"), ("12", "PASS")])
def test_soundings(chart, z, status):
    chart([DEEP, obj("SOUNDG", off(50), Depth=z)])
    assert leg()["status"] == status


LINE = [[-123.5 - 300 * MX, 49.005], [-123.5 + 300 * MX, 49.005]]
ACROSS = {"foul area": {"rings": [box(49.004, -123.51, 49.006, -123.49)]}, "boom": {"paths": [LINE]}}


@pytest.mark.parametrize("shape", ACROSS)
@pytest.mark.parametrize("kind", ["OBSTRN", "WRECKS"])
@pytest.mark.parametrize("attrs, status", [({}, "FAIL"), ({"VALSOU": ""}, "FAIL"), ({"VALSOU": "1.9"}, "FAIL"), ({"VALSOU": "57"}, "PASS")])
def test_a_foul_area_or_a_boom_across_the_leg(chart, shape, kind, attrs, status):
    chart([DEEP], [obj(kind, ACROSS[shape], **attrs)])
    assert leg()["status"] == status


def test_a_foul_area_beside_the_leg_counts_within_the_buffer(chart):
    beside = {"rings": [box(49.004, -123.5 + 80 * MX, 49.006, -123.49)]}
    chart([DEEP], [obj("OBSTRN", beside)])
    assert leg(100)["status"] == "FAIL" and leg(50)["status"] == "PASS"


def test_a_leg_inside_a_foul_area_fails(chart):
    chart([DEEP], [obj("OBSTRN", {"rings": [WIDE]})])
    assert leg()["status"] == "FAIL"


def test_kept_chart_answers_still_serve_when_the_server_is_down(monkeypatch, tmp_path):
    from tools import common, services
    monkeypatch.setattr(chs, "OBJ_CACHE", tmp_path)
    monkeypatch.setattr(services.CHS_CHART, "down", "")
    monkeypatch.setattr(common, "http_json", lambda *a, **k: {"results": [DEEP]})
    box_ = chs._tile_box(8, 33)
    assert chs._objects_box(box_, chs.LAYER_DEPTHS, 4000) == [DEEP]
    def refuse(*a, **k):
        raise AssertionError("asked again")
    monkeypatch.setattr(common, "http_json", refuse)
    services.CHS_CHART.give_up("503")
    assert chs._objects_box(box_, chs.LAYER_DEPTHS, 4000) == [DEEP]
    with pytest.raises(RuntimeError):
        chs._objects_box(chs._tile_box(8, 34), chs.LAYER_DEPTHS, 4000)     # not kept: said so, not empty water


# ---------------------------------------------------------------- the path finder's grid

@pytest.fixture
def painted(chart, monkeypatch):
    """painted(depths, dangers): (class, hazard) of 40 x 40 cells around 49 N where no NOAA chart reaches."""
    dlat, dlon, _, _ = pf.lattice()
    grid = pf.Grid(int((pf.LAT_N - 49.02) / dlat), int((-123.52 - pf.LON_W) / dlon), 40, 40)
    def run(depths, dangers=(), **kw):
        chart(depths, dangers, **kw)
        monkeypatch.setattr(pf, "noaa_polygons", lambda g: {(s, x): [] for s in pf.SCALES for x in
                                                            ("Coverage_area", "Depth_Area", "Dredged_Area", "Land_Area")})
        monkeypatch.setattr(depth, "hazards_in", lambda *a: {})
        return grid, *pf.classify(pf.chart_depths(grid), 17 / 3.280839895)
    return run


def test_grid_depth_areas(painted):
    for least, most, cls in (("20", "50", pf.OPEN), ("2", "10", pf.BAND), ("0", "2", pf.SHOAL), ("", "0", pf.SHOAL)):
        assert (painted([area(WIDE, least, most)])[1] == cls).all()


def test_grid_the_most_detailed_chart_decides(painted):
    assert (painted([area(WIDE, "20", "50", "12000"), area(WIDE, "0", "2", "45000")])[1] == pf.OPEN).all()
    assert (painted([area(WIDE, "20", "50", "45000"), area(WIDE, "0", "2", "12000")])[1] == pf.SHOAL).all()


def test_grid_no_canadian_chart_or_land_is_closed(painted):
    west = lambda other: lambda la, lo: np.where(lo < -123.5, chs.WATER, other)
    grid, cls, _ = painted([DEEP], classes=west(chs.LAND))
    c = grid.cell(49.0, -123.5)[1]
    assert (cls[:, :c - 1] == pf.OPEN).all() and (cls[:, c + 1:] == pf.LAND).all()
    _, cls, _ = painted([DEEP], classes=west(chs.NO_CHART))
    assert (cls[:, c + 1:] == pf.NODATA).all()


def test_grid_chart_service_down_leaves_the_water_closed(painted, monkeypatch):
    def down(*a):
        raise RuntimeError("503")
    monkeypatch.setattr(chs, "depth_objects", down)
    grid, cls, _ = painted([DEEP])
    assert (cls == pf.LAND).all() and grid.partial       # and the tile is not kept


def test_grid_random_shoals_are_never_left_open(painted):
    rng = np.random.default_rng(2)
    boxes = []
    for _ in range(40):
        s, w = 48.997 + rng.uniform(0, 0.018), -123.515 + rng.uniform(0, 0.03)
        boxes.append((s, w, s + rng.uniform(0.0001, 0.003), w + rng.uniform(0.0001, 0.004)))
    grid, cls, _ = painted([DEEP] + [area(box(*b), "0", "2") for b in boxes])
    for s, w, n, e in boxes:
        r0, c0 = grid.cell(n, w)
        r1, c1 = grid.cell(s, e)
        assert (cls[max(r0, 0):r1 + 1, max(c0, 0):c1 + 1] == pf.SHOAL).all()


@pytest.mark.parametrize("dangers, blocks", [
    ([obj("UWTROC", off(0))], True), ([obj("UWTROC", off(0), VALSOU="15")], False),
    ([obj("OBSTRN", ACROSS["foul area"])], True), ([obj("OBSTRN", ACROSS["foul area"], VALSOU="57")], False),
    ([obj("OBSTRN", ACROSS["boom"])], True), ([obj("OBSTRN", ACROSS["boom"], VALSOU="1.9")], True),
])
def test_grid_dangers_are_closed_with_100_m_around(painted, dangers, blocks):
    """As the leg check asks for, so a route found is not failed by it afterwards."""
    grid, cls, hazard = painted([DEEP], dangers)
    shut = (cls == pf.SHOAL) | hazard
    r, c = grid.cell(49.005, -123.5)
    assert shut[r, c] == blocks and shut[r + 1, c] == blocks
    if "paths" in dangers[0]["geometry"] or "rings" in dangers[0]["geometry"]:
        assert shut[r, c - 3] == blocks          # along it, 225 m to the west
    if blocks:
        assert not shut.all()


@pytest.mark.parametrize("canadian, version, due", [(True, None, True), (True, pf.GRID_CHS_VERSION, False), (False, None, False)])
def test_only_canadian_tiles_fall_due_when_their_painting_changes(monkeypatch, tmp_path, canadian, version, due):
    from tools import encupdates
    monkeypatch.setattr(pf, "GRID_CACHE", tmp_path)
    monkeypatch.setattr(encupdates, "due_since", lambda *a, **k: None)
    np.savez(pf._tile_file(3, 5, pf.CELL_M), canadian=np.array(canadian), **({"chs_version": np.array(version)} if version else {}))
    assert pf.tile_due(3, 5) == due


# ---------------------------------------------------------------- bridges and cables

def test_a_bridge_is_read_with_its_clearance_as_a_number():
    f = chs._clearance_feature(obj("BRIDGE", {"rings": [WIDE]}, VERCLR="12.5", VERCCL="", OBJNAM="Made-up Bridge", CATBRG="Null"))
    assert f["layer"] == "bridge_area" and f["attributes"]["VERCLR"] == 12.5
    assert "VERCCL" not in f["attributes"] and "CATBRG" not in f["attributes"] and f["attributes"]["OBJNAM"] == "Made-up Bridge"


@pytest.mark.parametrize("kind", ["CBLOHD", "PIPOHD"])
def test_an_overhead_cable_or_pipe_counts_as_a_cable(kind):
    assert chs._clearance_feature(obj(kind, {"paths": [LINE]}, VERCLR="30"))["layer"] == "cable"


def test_other_objects_are_not_bridges():
    assert chs._clearance_feature(obj("LNDARE", {"rings": [WIDE]})) is None
    assert chs._clearance_feature(obj("BRIDGE", {})) is None
