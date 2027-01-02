"""Rules written once and used in several places: an answer in pages, the box the hazards are asked for, the parts of a
notice's area, and the station that publishes the heights needed."""
import math

import pytest

from tools import anchorages, common, notices, tides
from tools import pathfinder as pf
from tools.services import NOAA_CHARTS


# ---------------------------------------------------------------- an answer in pages

def pages(*sizes, last_says_more=False):
    """ask(start) for pages of these sizes, and the starts asked for."""
    asked, ends = [], [sum(sizes[:k + 1]) for k in range(len(sizes))]

    def ask(start):
        k = len(asked)
        asked.append(start)
        return {"features": [{"n": i} for i in range(start, ends[k])],
                "exceededTransferLimit": last_says_more or k < len(sizes) - 1}
    return ask, asked


@pytest.mark.parametrize("sizes, starts", [((3,), [0]), ((3, 3, 1), [0, 3, 6]), ((1000, 400, 7), [0, 1000, 1400]), ((0,), [0])])
def test_pages_are_asked_until_the_last_each_from_where_the_one_before_ended(sizes, starts):
    ask, asked = pages(*sizes)
    assert [f["n"] for f in common.every_page(ask, "x")] == list(range(sum(sizes))) and asked == starts


def test_an_empty_page_ends_the_answer_even_if_it_says_there_is_more():
    ask, asked = pages(3, 0, last_says_more=True)
    assert len(common.every_page(ask, "x")) == 3 and asked == [0, 3]


def test_an_error_on_a_later_page_is_not_a_short_answer():
    def ask(start):
        return {"error": {"code": 500}} if start else {"features": [{}], "exceededTransferLimit": True}
    with pytest.raises(RuntimeError, match="the rocks"):
        common.every_page(ask, "the rocks")


@pytest.mark.parametrize("offset", [None, 0.0003])
def test_the_outlines_are_asked_page_by_page_as_wished(monkeypatch, offset):
    asked = []

    def query(url, p, any_age=False):
        asked.append((p["resultOffset"], p["geometryType"], p.get("maxAllowableOffset"), any_age))
        return {"features": [{}] * (2 if len(asked) == 1 else 1), "exceededTransferLimit": len(asked) == 1}
    monkeypatch.setattr(NOAA_CHARTS, "query", query)
    monkeypatch.setattr(anchorages, "_enc_layer", lambda svc, suffix: 7)
    assert len(anchorages._enc_query("enc_harbour", "Land_Area", {}, "esriGeometryPolyline", offset, any_age=True)) == 3
    assert asked == [(0, "esriGeometryPolyline", offset, True), (2, "esriGeometryPolyline", offset, True)]


def test_an_error_in_the_outlines_is_never_no_land(monkeypatch):
    monkeypatch.setattr(NOAA_CHARTS, "query", lambda *a, **k: {"error": {"code": 400}})
    monkeypatch.setattr(anchorages, "_enc_layer", lambda svc, suffix: 7)
    with pytest.raises(RuntimeError, match="enc_harbour Land_Area"):
        anchorages._enc_query("enc_harbour", "Land_Area", {}, "esriGeometryEnvelope")


# ---------------------------------------------------------------- the box the hazards are asked for

@pytest.mark.parametrize("hm", [50, 100])
@pytest.mark.parametrize("part", [False, True])
def test_the_hazards_are_asked_at_least_the_blocked_radius_beyond_every_side(hm, part):
    grid = pf.Grid.around(48.70, -123.30, 48.80, -123.10)
    env = grid.envelope()
    s, w, n, e = box = (48.72, -123.25, 48.75, -123.20) if part else (env["ymin"], env["xmin"], env["ymax"], env["xmax"])
    S, W, N, E = pf._hazard_box(grid, hm, box) if part else pf._hazard_box(grid, hm)
    assert S < s and W < w and N > n and E > e
    least = hm + grid.cell_m                                    # a cell's centre may lie a cell off the rock's own
    for a, b in (((s, w), (S, w)), ((n, w), (N, w)), ((s, w), (s, W)), ((n, w), (n, W)), ((s, e), (s, E)), ((n, e), (n, E))):
        assert least < common.distance_m(*a, *b) < hm + 3 * grid.cell_m


# ---------------------------------------------------------------- a notice's area, in all its parts

KX = 60 * math.cos(math.radians(48))


def sq(x, y, r):
    """A closed ring: a square of half width r nm around (x, y) nm."""
    return [[(x + i * r) / KX, (y + j * r) / 60] for i, j in ((-1, -1), (-1, 1), (1, 1), (1, -1), (-1, -1))]


def nm_off(kind, coordinates, x, y):
    return notices._nearest({"type": kind, "coordinates": coordinates}, [(x, y, "here")], KX)[0]


@pytest.mark.parametrize("kind, coordinates, x, y, off", [
    ("Point", [3 / KX, 4 / 60], 0, 0, 5),
    ("LineString", [[0, 0], [10 / KX, 0]], 5, 2, 2),
    ("Polygon", [sq(0, 0, 2)], 1, 1, 0),                                       # inside
    ("Polygon", [sq(0, 0, 2)], 5, 0, 3),
    ("Polygon", [sq(0, 0, 4), sq(0, 0, 2)], 0.5, 0, 1.5),                      # in its hole: to the hole's edge
    ("Polygon", [sq(0, 0, 4), sq(0, 0, 2)], 3, 0, 0),                          # between the hole and the outline
    ("MultiPolygon", [[sq(0, 0, 1)], [sq(20, 0, 1)]], 20.5, 0, 0),             # inside the second
    ("MultiPolygon", [[sq(0, 0, 1)], [sq(20, 0, 1)]], 10, 0, 9),               # halfway between two areas
    ("MultiPolygon", [[sq(0, 0, 1)], [sq(20, 10, 1)]], -5, 3, math.hypot(4, 2)),
    ("MultiLineString", [[[0, 0], [1 / KX, 0]], [[20 / KX, 0], [21 / KX, 0]]], 10, 0, 9),
    ("MultiPoint", [[0, 0], [20 / KX, 0]], 10, 0, 10),
])
def test_how_far_a_notice_lies_from_the_track(kind, coordinates, x, y, off):
    assert nm_off(kind, coordinates, x, y) == pytest.approx(off, abs=1e-9)


def test_the_time_of_a_notice_is_when_the_boat_is_nearest():
    P = [(x, 3, x) for x in range(-5, 6)]
    assert notices._nearest({"type": "Point", "coordinates": [2 / KX, 0]}, P, KX) == (pytest.approx(3), 2)


# ---------------------------------------------------------------- the station that publishes the heights

def test_only_a_station_with_every_height_and_of_its_own_agency(monkeypatch):
    monkeypatch.setattr(tides, "_publishes_kept", {})
    monkeypatch.setattr(tides, "_datum_values", {"a": {"MHW": 1}, "b": {"MHW": 1, "MLLW": 0}}.get)
    monkeypatch.setattr(tides, "_chs_heights", {"a": {"MHW": 1, "MLLW": 0}, "b": {}}.get)
    need = ("MHW", "MLLW")
    assert [tides._publishes("NOAA", need)({"id": i}) for i in "ab"] == [False, True]
    assert [tides._publishes("CHS", need)({"id": i}) for i in "ab"] == [True, False]
    assert tides._publishes("NOAA", ("MHW",))({"id": "a"})


def test_the_same_question_is_the_same_function(monkeypatch):
    """The search by water keeps its answers by it: a new one each time would search again."""
    monkeypatch.setattr(tides, "_publishes_kept", {})
    assert tides._publishes("NOAA", ("MHW",)) is tides._publishes("NOAA", ("MHW",))
    assert tides._publishes("NOAA", ("MHW",)) is not tides._publishes("CHS", ("MHW",))
