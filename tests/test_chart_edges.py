"""One chart scale laid over another: what a cell keeps where the detailed chart ends within it."""
import numpy as np
import pytest

from tools import chs, depth
from tools import pathfinder as pf

MIN_FT = 17


def block(grid, r0, c0, r1, c1):
    """The rectangle over rows r0 to r1 and columns c0 to c1 of the grid (parts of a cell too), as a ring."""
    n, s, w, e = grid.north - r0 * grid.dlat, grid.north - r1 * grid.dlat, grid.west + c0 * grid.dlon, grid.west + c1 * grid.dlon
    return [[w, s], [w, n], [e, n], [e, s], [w, s]]


@pytest.fixture(params=["US", "Canada"])
def two_charts(request, monkeypatch):
    """two_charts(coarse, fine) -> the classes of a grid of 12 x 12 cells. coarse, fine: [(block, least, most)] of the
    coastal and the harbour chart, each of which charts what its areas hold."""
    lat, lon = (47.60, -122.45) if request.param == "US" else (49.0, -123.5)
    dlat, dlon, _, _ = pf.lattice()
    grid = pf.Grid(int((pf.LAT_N - lat) / dlat), int((lon - pf.LON_W) / dlon), 12, 12)

    def run(coarse, fine):
        polys = {(s, x): [] for s in pf.SCALES for x in ("Coverage_area", "Depth_Area", "Dredged_Area", "Land_Area")}
        areas = []
        for svc, scale, layer in (("enc_coastal", 80000, coarse), ("enc_harbour", 10000, fine)):
            for b, least, most in layer:
                g = {"rings": [block(grid, *b)]}
                if request.param == "US":
                    polys[(svc, "Coverage_area")].append({"attributes": {"CATCOV": "coverage available"}, "geometry": g})
                    polys[(svc, "Depth_Area")].append({"attributes": {"DRVAL1": least, "DRVAL2": most}, "geometry": g})
                else:
                    areas.append({"d1": least, "d2": most, "scale": scale, "geometry": g})
        monkeypatch.setattr(pf, "noaa_polygons", lambda g: polys)
        monkeypatch.setattr(depth, "hazards_in", lambda b, keys: {})
        monkeypatch.setattr(chs, "grid_classes", lambda s, w, n, e, nr, nc, *a: np.full((nr, nc), chs.WATER))
        monkeypatch.setattr(chs, "depth_objects", lambda *a: (areas, []))
        return pf.classify(pf.chart_depths(grid), MIN_FT / 3.280839895)[0]
    return run


ALL, DEEP, SHOAL = (-3, -3, 15, 15), (20.0, 50.0), (0.0, 1.8)


def test_a_detailed_chart_replaces_the_coarser_where_it_holds_the_whole_cell(two_charts):
    assert (two_charts([(ALL, *SHOAL)], [(ALL, *DEEP)]) == pf.OPEN).all()


@pytest.mark.parametrize("end", [6.6, 6.75, 6.9])
def test_where_the_detailed_chart_ends_within_a_cell_the_coarser_ones_shoal_still_counts(two_charts, end):
    cls = two_charts([(ALL, *SHOAL)], [((-3, -3, 15, end), *DEEP)])
    assert (cls[:, :6] == pf.OPEN).all() and (cls[:, 6:] == pf.SHOAL).all()


def test_a_shoal_the_detailed_chart_only_touches_a_cell_with_closes_it(two_charts):
    cls = two_charts([(ALL, *DEEP)], [((-3, 6.9, 15, 15), *SHOAL)])
    assert (cls[:, :6] == pf.OPEN).all() and (cls[:, 6:] == pf.SHOAL).all()


def test_deep_water_the_detailed_chart_only_touches_a_cell_with_does_not_open_it(two_charts):
    cls = two_charts([(ALL, *SHOAL)], [((-3, 6.9, 15, 15), *DEEP)])
    assert (cls[:, :7] == pf.SHOAL).all() and (cls[:, 7:] == pf.OPEN).all()


def test_two_areas_of_the_detailed_chart_that_meet_in_a_cell_hold_it_together(two_charts):
    cls = two_charts([(ALL, *SHOAL)], [((-3, -3, 15, 6.4), *DEEP), ((-3, 6.4, 15, 15), 10.0, 20.0)])
    assert (cls == pf.OPEN).all()


@pytest.mark.parametrize("end", [6.6, 6.9])
@pytest.mark.parametrize("least, most, cls", [(0.0, 1.8, pf.SHOAL), (3.6, 9.1, pf.BAND)])
def test_where_the_detailed_chart_ends_within_a_cell_its_own_shoal_counts_too(two_charts, end, least, most, cls):
    got = two_charts([(ALL, *DEEP)], [((-3, -3, 15, end), least, most)])
    assert (got[:, :7] == cls).all() and (got[:, 7:] == pf.OPEN).all()


def test_a_shoal_reaching_into_a_cell_no_other_chart_holds_closes_it(monkeypatch):
    """The detailed chart covers the cell, its areas only touch it, and there is no coarser chart."""
    grid = pf.Grid(5000, 6000, 3, 3)
    d = pf._no_depths(grid)
    area = {"type": "Polygon", "coordinates": [block(grid, -1, -1, 4, 1.2)]}
    pf._lay_scale(grid, d, [(area, 0.0, 1.8)], [])
    assert (pf.classify({**d, "haz": d["shoal"] * 0 + pf.NO_LIMIT}, MIN_FT / 3.280839895)[0] == [pf.SHOAL, pf.SHOAL, pf.NODATA]).all()


def test_the_cells_a_chart_holds_whole_on_a_grid_worked_through_in_strips():
    grid = pf.Grid(5000, 6000, 300, 20)
    whole = pf._whole(grid, [{"type": "Polygon", "coordinates": [block(grid, 10.5, 3, 270.4, 15.5)]}])
    want = np.zeros((300, 20), dtype=bool)
    want[11:270, 3:15] = True
    assert (whole == want).all()
