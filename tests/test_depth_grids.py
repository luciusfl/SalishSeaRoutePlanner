"""Reading the depth grids: NCEI's and BlueTopo's answers (US), NONNA's squares (Canada). A cell without a
value, a broken block or a server's error must never come out as deep water."""
from types import SimpleNamespace

import numpy as np
import pytest

from tools import chs, common, depth

pytestmark = pytest.mark.filterwarnings("ignore:Use `@` matmul")

PTS = [(47.60, -122.45), (47.61, -122.45), (47.62, -122.45)]


@pytest.fixture
def ncei(monkeypatch):
    def run(samples, datum="NAVD88", pts=PTS):
        def http_json(url, params, *a, **k):
            if url.endswith("/query"):
                return {"features": [{"attributes": {"VerticalDatum": datum}}]} if datum else {}
            return samples if isinstance(samples, dict) else {"samples": samples}
        monkeypatch.setattr(depth, "http_json", http_json)
        monkeypatch.setattr(depth, "_ncei_datum", {})
        return depth._ncei_fetch(pts)
    return run


def sample(i, v):
    return {"locationId": i, "rasterId": 7, "value": v}


def test_ncei_values_go_to_their_own_points(ncei):
    """The server may answer in another order, or leave a point out."""
    assert ncei([sample(2, "-3.5"), sample(0, "-20.25")]) == [-20.25, None, -3.5]


@pytest.mark.parametrize("v", ["NoData", "", None])
def test_ncei_without_a_value_is_unknown(ncei, v):
    assert ncei([sample(0, v)]) == [None, None, None]


@pytest.mark.parametrize("datum, known", [("NAVD88", True), ("NAVD 88", True), ("navd88 (Geoid 18)", True),
                                          ("MHW", False), ("MLLW", False), (None, False)])
def test_ncei_heights_on_another_datum_are_not_used(ncei, datum, known):
    assert (ncei([sample(0, "-20")], datum)[0] is not None) == known


def test_ncei_error_is_an_error_not_an_empty_answer(ncei):
    with pytest.raises(RuntimeError):
        ncei({"error": {"code": 500}})


def test_ncei_batches_keep_the_order(monkeypatch):
    import json
    def http_json(url, params, *a, **k):
        if url.endswith("/query"):
            return {"features": [{"attributes": {"VerticalDatum": "NAVD88"}}]}
        return {"samples": [sample(i, str(-p[1])) for i, p in enumerate(json.loads(params["geometry"])["points"])]}
    monkeypatch.setattr(depth, "http_json", http_json)
    monkeypatch.setattr(depth, "_ncei_datum", {})
    pts = [(47 + i / 1000, -122.45) for i in range(2 * depth.NCEI_BATCH + 5)]
    assert depth._ncei_fetch(pts) == [pytest.approx(-la) for la, _ in pts]


@pytest.fixture
def bluetopo(monkeypatch):
    """bluetopo({tile: reads}): tile "4m" is finer than "16m"; each read is (value, uncertainty) or an error."""
    import rasterio
    def run(tiles):
        reads = {k: iter(v) for k, v in tiles.items()}
        def opened(link):
            return SimpleNamespace(crs="EPSG:4326", nodata=float("nan"),
                                   sample=lambda xy, indexes: iter([next(reads[link.removeprefix("/vsicurl/")])]))
        monkeypatch.setattr(rasterio, "open", opened)
        monkeypatch.setattr(depth, "_bt_open", {})
        monkeypatch.setattr(depth, "_bt_tiles", [(-123, -122, 47, 48, float(k[:-1]), k) for k in tiles])
        monkeypatch.setattr(depth.retry.time, "sleep", lambda s: None)
        return depth._bluetopo_fetch(PTS[:1])[0]
    return run


NAN = float("nan")


def test_bluetopo_takes_the_finest_tile_with_a_value(bluetopo):
    assert bluetopo({"16m": [(-30.0, 1)], "4m": [(-5.0, 1)]}) == -5.0
    assert bluetopo({"16m": [(-30.0, 1)], "4m": [(NAN, NAN)]}) == -30.0
    assert bluetopo({"4m": [(NAN, NAN)]}) is None


def test_bluetopo_block_read_as_zeros_is_read_again_then_given_up(bluetopo):
    assert bluetopo({"4m": [(0.0, 0.0), (-5.0, 1)]}) == -5.0
    assert bluetopo({"4m": [(0.0, 0.7)]}) == 0.0          # a real zero has an uncertainty
    with pytest.raises(RuntimeError):
        bluetopo({"4m": [(0.0, 0.0), (0.0, 0.0)]})


# ---------------------------------------------------------------- NONNA (Canada)

LAT, LON = 48.85, -123.40


def tiff(i, j, elev):
    """A GeoTIFF of NONNA square (i, j) as the service sends it."""
    from rasterio.io import MemoryFile
    from rasterio.transform import from_origin
    n = elev.shape[0]
    cell = chs.NONNA_SQUARE_M / n
    with MemoryFile() as mf:
        with mf.open(driver="GTiff", height=n, width=n, count=1, dtype="float32", crs="EPSG:3857",
                     transform=from_origin(i * chs.NONNA_SQUARE_M, (j + 1) * chs.NONNA_SQUARE_M, cell, cell)) as ds:
            ds.write(elev.astype("float32"), 1)
        return mf.read()


@pytest.fixture
def nonna(monkeypatch, tmp_path):
    """nonna(elev, radius): the depth at LAT, LON where every square answers elev(rows, cols, i, j) (m, up)."""
    def run(answer, pts=((LAT, LON),), radius=25):
        monkeypatch.setattr(chs, "NONNA_DIR", tmp_path)
        monkeypatch.setattr(chs, "NONNA_WANTED", tmp_path / "wanted.json")
        monkeypatch.setattr(chs, "_nonna_mem", {})
        monkeypatch.setattr(chs, "_nonna_failed", set())
        monkeypatch.setattr(common, "data_missing", lambda *a: None)
        def http_bytes(url, params):
            x, y = (p[1] for p in params if p[0] == "subset")
            i, j = (round(float(s[2:].split(",")[0]) / chs.NONNA_SQUARE_M) for s in (x, y))
            got = answer(i, j)
            return got if isinstance(got, bytes) else tiff(i, j, got)
        monkeypatch.setattr(common, "http_bytes", http_bytes)
        return chs.nonna_depths(list(pts), radius)
    return run


def flat(v):
    return lambda i, j: np.full((214, 214), v)


@pytest.mark.parametrize("v, depth_m", [(-12.5, 12.5), (1.5, -1.5)])      # the second dries
def test_nonna_height_becomes_a_depth(nonna, v, depth_m):
    assert nonna(flat(v)) == [depth_m]


@pytest.mark.parametrize("v", [3.4028235e38, -3.4028235e38, float("nan")])
def test_nonna_without_a_value_is_unknown(nonna, v):
    assert nonna(flat(v)) == [None]


def cell_of(lat, lon):
    x, y = common.merc(lat, lon)
    s = chs.NONNA_SQUARE_M
    i, j = int(x // s), int(y // s)
    return i, j, int(((j + 1) * s - y) / (s / 214)), int((x - i * s) / (s / 214))


def test_nonna_reads_the_right_cell_and_the_shallowest_near_it(nonna):
    """A 2 m pinnacle in one cell: found on it and 20 m off, not 200 m off; north and east not mixed up."""
    pi, pj, pr, pc = cell_of(LAT, LON)
    def answer(i, j):
        e = np.full((214, 214), -30.0)
        if (i, j) == (pi, pj):
            e[pr, pc] = -2.0
        return e
    m = 1 / 111_120
    pts = [(LAT, LON), (LAT + 20 * m, LON), (LAT - 20 * m, LON), (LAT + 200 * m, LON), (LAT, LON + 300 * m)]
    assert nonna(answer, pts) == [2.0, 2.0, 2.0, 30.0, 30.0]


def test_nonna_sees_across_the_edge_of_a_square(nonna):
    s = chs.NONNA_SQUARE_M
    i, j, *_ = cell_of(LAT, LON)
    lat, lon = common.unmerc((i + 1) * s - 3, (j + 0.5) * s)      # 3 m inside the east edge
    assert nonna(lambda a, b: np.full((214, 214), -2.0 if a == i + 1 else -30.0), [(lat, lon)]) == [2.0]


def test_nonna_kept_square_reads_as_the_fetched_one(nonna):
    first = nonna(flat(-12.5))
    def refuse(i, j):
        raise AssertionError("asked again")
    assert nonna(refuse) == first


def test_nonna_down_or_not_a_picture_is_unknown(nonna):
    def down(i, j):
        raise RuntimeError("503")
    assert nonna(down) == [None]
    assert nonna(lambda i, j: b"<ServiceException/>") == [None]
