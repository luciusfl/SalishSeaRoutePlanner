"""Which bridges and cables close the water for the boat's mast (pathfinder.low_crossings, 65 ft here), and whether a
point lies behind one. The tide of the day is not known yet: closed is what is too low even at MLLW, or has no way
under it; what opens, or may fit at a low tide, stays open and is left to the Bridge Height table."""
import numpy as np
import pytest

from tools import anchorages, common, depth, route, tides
from tools import pathfinder as pf
from tools.units import metres_from_feet

LAT, LON = 47.6, -122.45
FT = metres_from_feet(1)


@pytest.fixture
def closed(monkeypatch):
    """closed(crossings, records): the names of the closed ones. MHW is 11 ft above MLLW, HHWLT 15 above chart datum; so a
    US bridge is closed where its clearance + 11 - 6 is under 65 ft."""
    def run(crossings, records=(), air=65.0, datum=None):
        layers = {}
        for scale, layer, at, attributes in crossings:
            r, c = at
            la, lo = grid.latlon(r, c)
            d = 0.6 * grid.dlat
            shape = {"paths": [[[lo, la - d], [lo, la + d]]]} if layer != "bridge_area" else \
                {"rings": [[[lo - d, la - d], [lo - d, la + d], [lo + d, la + d], [lo + d, la - d], [lo - d, la - d]]]}
            layers.setdefault((scale, layer), depth._Layer()).append(depth._prep({"attributes": attributes, "geometry": shape}))
        monkeypatch.setattr(depth, "clearance_features", lambda: layers)
        monkeypatch.setattr(route, "bridge_records", lambda: [{**r, "at": [grid.latlon(*p) for p in r["at"]]} for r in records])

        def bridge_datum(la, lo, ref):
            if datum:
                raise datum
            return {"MHW": 11.0, "HHWLT": 15.0}
        monkeypatch.setattr(tides, "bridge_datum", bridge_datum)
        run.mask, items = pf.low_crossings(grid, air, log=lambda m: None)
        return [i[0] for i in items]
    grid = run.grid = pf.Grid.around(LAT, LON - 0.05, LAT + 0.05, LON)
    return run


H, C = "enc_harbour", "enc_coastal"
MID = (30, 30)


def fixed(feet, layer="bridge_line", scale=H, at=MID, **more):
    return scale, layer, at, {"OBJNAM": "The Bridge", "CATBRG": "fixed bridge", "VERCLR": None if feet is None else feet * FT, **more}


@pytest.mark.parametrize("feet, shut", [(80, False), (60.5, False), (59.5, True), (20, True)])
def test_closed_when_too_low_even_at_the_lowest_tide(closed, feet, shut):
    assert closed([fixed(feet)]) == ["The Bridge"] * shut
    assert closed.mask[MID] == shut and closed.mask.sum() <= 3 * shut


def test_a_canadian_clearance_counts_from_the_highest_tides(closed):
    """57 ft above HHWLT is 72 above chart datum: 66 with the margin, where a US bridge of 57 ft would be too low."""
    assert closed([fixed(57, scale="chs")]) == [] and closed([fixed(55, scale="chs")]) == ["The Bridge"]
    assert closed([fixed(57)]) == ["The Bridge"]


def test_the_pilots_lower_clearance_counts(closed):
    record = {"name": "Pilot's Bridge", "at": [MID], "closed_ft": 50, "kind": "fixed"}
    assert closed([fixed(70)], [record]) == ["Pilot's Bridge"]
    assert closed([fixed(70)], [{**record, "at": [(30, 45)]}]) == []                       # 1.1 km away: another bridge


def test_on_the_lakes_no_tide_helps(closed):
    record = {"name": "Lake Bridge", "at": [MID], "closed_ft": 70, "reference": "lake"}
    assert closed([fixed(70)], [record]) == ["Lake Bridge"] and closed([fixed(72)], [{**record, "closed_ft": 72}]) == []


@pytest.mark.parametrize("opens", [
    [fixed(20, CATBRG="swing bridge")],
    [fixed(20), fixed(None, scale=C, at=(31, 30), CATBRG="bascule bridge")]])                # the opening span on another chart
def test_what_opens_stays_open(closed, opens):
    assert closed(opens) == []


def test_what_the_pilot_says_opens_stays_open(closed):
    assert closed([fixed(20)], [{"name": "X", "at": [MID], "kind": "swing bridge", "closed_ft": 20}]) == []


def test_without_the_tide_stations_datum_it_is_left_to_the_table(closed):
    assert closed([fixed(20)], datum=LookupError()) == []


def test_cables(closed):
    cable = lambda **a: (H, "cable", MID, a)
    assert closed([cable(VERCLR=20 * FT)]) == [f"a cable at {closed.grid.latlon(*MID)[0]:.4f}, {closed.grid.latlon(*MID)[1]:.4f}"]
    assert closed([cable(VERCLR=90 * FT, VERCCL=40 * FT)]) != []                             # the safe clearance under the voltage counts
    assert closed([cable()]) == []                                                           # none charted: the table's business


def test_a_road_bridge_without_a_clearance_is_taken_as_no_way_through(closed):
    assert closed([fixed(None)]) == ["The Bridge"] and closed([fixed(None, CATBRG="footbridge")]) == ["The Bridge"]
    assert closed([fixed(None, CATBRG="")]) == []
    assert closed([fixed(None), fixed(90, scale=C)]) == []                                   # another chart knows it


def test_no_passage_at_all(closed):
    record = {"name": "West approach", "at": [MID], "no_passage": "a causeway", "chart_name": "The Bridge"}
    assert closed([fixed(200)], [record]) == ["West approach"] and closed([fixed(200, OBJNAM="Another")], [record]) == []


def test_a_floating_bridge(closed):
    """Its pontoons are closed; its opening span is open, though a pontoon touches the cell, and a fixed span by its height
    at every tide (less 3 ft)."""
    pontoons = (H, "bridge_area", MID, {"OBJNAM": "Floating Bridge", "CATBRG": "pontoon bridge"})
    record = {"name": "Floating Bridge", "at": [MID], "kind": "pontoon", "reference": "floating"}
    span = lambda feet, cat: (H, "bridge_area", (30, 33), {"OBJNAM": "Span", "CATBRG": cat, "VERCLR": feet and feet * FT})
    assert closed([pontoons], [record]) == ["Floating Bridge, pontoons"] and closed.mask[MID]
    closed([pontoons, span(None, "retractable bridge, opening bridge")], [record])
    assert closed.mask[MID] and not closed.mask[30, 33]
    beside = (H, "bridge_area", (30, 32.3), pontoons[3])                                    # reaches into the span's cell
    closed([pontoons, beside], [record])
    assert closed.mask[30, 33]
    closed([pontoons, beside, span(None, "retractable bridge, opening bridge")], [record])
    assert closed.mask[MID] and not closed.mask[30, 33]
    assert len(closed([pontoons, span(69, "fixed bridge")], [record])) == 1 and not closed.mask[30, 33]
    assert closed([pontoons, span(67, "fixed bridge")], [record]) == ["Floating Bridge, pontoons", "Floating Bridge"] and closed.mask[30, 33]
    coarse = (C, *pontoons[1:])
    closed([pontoons, coarse], [record])
    assert closed([coarse], [record]) == ["Floating Bridge, pontoons"]


def test_a_shorter_mast_passes(closed):
    assert closed([fixed(40)], air=40.0) == [] and closed([fixed(40)], air=45.0) == [] and closed([fixed(40)], air=46.0) == ["The Bridge"]


def test_only_those_in_the_box(closed):
    assert closed([fixed(20, at=(-9, 30))]) == [] and not closed.mask.any()


# ---------------------------------------------------------------- is a point behind a closed bridge?

@pytest.fixture
def lagoon(monkeypatch):
    """A lagoon joined to the sea by an outlet 40 m wide under a road bridge, on the harbour chart."""
    m = lambda x, y: [LON + x / (common.M_PER_DEG_LAT * np.cos(np.radians(LAT))), LAT + y / common.M_PER_DEG_LAT]
    box = lambda x0, y0, x1, y1: {"attributes": {}, "geometry": {"rings": [[m(x0, y0), m(x0, y1), m(x1, y1), m(x1, y0), m(x0, y0)]]}}
    chart = {"Coverage_area": [box(-2000, -2000, 2000, 2000)],
             "Land_Area": [box(-300, -300, 300, -100), box(-300, 100, 300, 300), box(-300, -300, -100, 300), box(100, -300, 200, -20), box(100, 20, 200, 300)]}
    monkeypatch.setattr(anchorages, "_enc_query", lambda svc, layer, *a: chart.get(layer, []) if svc == H else [])
    bridge = ("Road bridge", "fixed, with no clearance charted", {"type": "LineString", "coordinates": [m(150, -60), m(150, 60)]}, *m(150, 0)[::-1])
    away = ("Another", "low", {"type": "LineString", "coordinates": [m(500, -60), m(500, -50)]}, *m(500, 0)[::-1])
    place = lambda x, y: pf.Point(*m(x, y)[::-1], "Lagoon")
    return chart, bridge, away, place


def test_a_lagoon_behind_a_road_bridge(lagoon):
    chart, bridge, away, place = lagoon
    sea = (place(600, 0).lat, place(600, 0).lon)
    assert [x[0] for x in pf._behind_bridge_fine(place(0, 0), sea, [bridge, away])] == ["Road bridge"]
    assert pf._behind_bridge_fine(place(0, 0), sea, [away]) == [] == pf._behind_bridge_fine(place(0, 0), sea, [])
    assert pf._behind_bridge_fine(place(-200, 0), sea, [bridge]) == []                       # on land
    chart["Land_Area"].pop()                                                               # another way out, north of the bridge
    assert pf._behind_bridge_fine(place(0, 0), sea, [bridge]) == []


def area_of(place, x0, y0, x1, y1):
    at = lambda x, y: [place(x, y).lon, place(x, y).lat]
    return {"attributes": {}, "geometry": {"rings": [[at(x0, y0), at(x0, y1), at(x1, y1), at(x1, y0), at(x0, y0)]]}}


def test_a_lagoon_closed_by_land_is_not_behind_a_bridge(lagoon):
    chart, bridge, _, place = lagoon
    chart["Land_Area"].append(area_of(place, 190, -300, 300, 300))                         # just beyond the bridge
    assert pf._behind_bridge_fine(place(0, 0), (place(600, 0).lat, place(600, 0).lon), [bridge]) == []


def test_a_lagoon_the_chart_draws_as_a_lake_on_the_land(lagoon):
    chart, bridge, _, place = lagoon
    sea = (place(600, 0).lat, place(600, 0).lon)
    chart["Land_Area"] = [area_of(place, -300, -300, 200, 300)]
    assert pf._behind_bridge_fine(place(0, 0), sea, [bridge]) == []
    chart["Lake_area"], chart["River_area"] = [area_of(place, -100, -100, 100, 100)], [area_of(place, 95, -20, 210, 20)]
    assert [x[0] for x in pf._behind_bridge_fine(place(0, 0), sea, [bridge])] == ["Road bridge"]
