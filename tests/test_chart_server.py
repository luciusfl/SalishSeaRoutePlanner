"""The US charts as NOAA's server gives them and as they are kept: every page of an answer, an error never taken as
"nothing there", the kept copies used only while good, and the same leg answered alike from the kept charts and the server."""
import json
import time
import urllib.error

import pytest

from tools import chs, common, depth, encupdates
from tools.services import NOAA_CHARTS
from tools.units import metres_from_feet

pytestmark = pytest.mark.filterwarnings("ignore:Use `@` matmul")

BOX = {"xmin": -123.0, "ymin": 47.0, "xmax": -122.0, "ymax": 48.0}
H = "enc_harbour"


def rock(i, lat=47.6, lon=-122.45, **attributes):
    return {"attributes": {"OBJECTID": i, **attributes}, "geometry": {"x": lon, "y": lat}}


def square(i, south, west, north, east, **attributes):
    ring = [[west, south], [west, north], [east, north], [east, south], [west, south]]
    return {"attributes": {"OBJECTID": i, **attributes}, "geometry": {"rings": [ring]}}


@pytest.fixture
def server(monkeypatch):
    """server(features): NOAA's server with these, giving `most` of them a page; returns the pages asked for."""
    def start(features, most=1000, error=None):
        asked = []

        def query(url, p, *a, **k):
            asked.append(p.get("resultOffset", 0))
            if error:
                return {"error": {"code": 400}}
            page = features[p.get("resultOffset", 0):][:most]
            return {"features": page, "exceededTransferLimit": p.get("resultOffset", 0) + len(page) < len(features)}

        def answer(url, p, *a, **k):
            return {"count": len(features)} if p.get("returnCountOnly") else query(url, p)
        monkeypatch.setattr(NOAA_CHARTS, "query", query)
        monkeypatch.setattr(NOAA_CHARTS, "answer", answer)
        return asked
    return start


# ---------------------------------------------------------------- whole answers

def test_every_page_of_an_answer_is_fetched(server):
    asked = server([rock(i) for i in range(2500)])
    starts = []
    got = depth._query_envelope(H, 5, BOX, starts)
    assert [f["attributes"]["OBJECTID"] for f in got] == list(range(2500)) and asked == starts == [0, 1000, 2000]


@pytest.mark.parametrize("ask", [lambda: depth._query_envelope(H, 5, BOX), lambda: depth._query(H, 5, {"paths": []}),
                                 lambda: depth._query(H, 5, {"paths": []}, 100, geometry=True)])
def test_an_error_is_never_an_empty_chart(server, ask):
    server([], error=True)
    with pytest.raises(RuntimeError, match="enc_harbour/5"):
        ask()


def test_the_whole_regions_features_or_none(server, monkeypatch):
    server([rock(i) for i in range(2500)])
    assert len(depth._region_features(H, 5, "OBJECTID", BOX)) == 2500
    server([rock(i % 2400) for i in range(2500)])                # 100 came twice, so 100 others are missing
    with pytest.raises(RuntimeError, match="2400 of 2500"):
        depth._region_features(H, 5, "OBJECTID", BOX)


def test_a_leg_asked_of_the_server(monkeypatch):
    """Every layer of every scale; the rocks within the buffer, the bridges within 30 m, the areas only where crossed."""
    asked = {}
    monkeypatch.setattr(depth, "_layer_ids", lambda svc: {k: i for i, k in enumerate(depth.LAYERS)})
    monkeypatch.setattr(depth, "_query", lambda svc, lid, line, buf, geometry: asked.update({(svc, list(depth.LAYERS)[lid]): (buf, geometry)}) or [lid])
    got = depth._query_all({"paths": []}, 100, skip=("cable",))
    assert set(got) == set(asked) == {(s, k) for s in depth.SCALES for k in depth.LAYERS if k != "cable"}
    assert [asked[(H, k)] for k in ("rock", "sounding", "bridge_line", "depth", "coverage")] == [
        (100, False), (100, False), (30, False), (0, False), (0, True)]


def test_the_servers_layers_by_name(monkeypatch):
    layers = [{"name": "Harbour.Depth_Area", "id": 1, "subLayerIds": [2]}, {"name": "Harbour.Depth_Area", "id": 2}, {"name": "Harbour.Bridge_line", "id": 9}]
    monkeypatch.setattr(depth, "cached_json", lambda *a, **k: {"layers": layers})
    assert depth._layer_ids(H) == {"depth": 2, "bridge_line": 9}


# ---------------------------------------------------------------- the ready-to-use form

@pytest.fixture
def kept(server, monkeypatch, tmp_path):
    """The answer store in a folder of its own. kept.fetched: when the pages were fetched; kept.due: a chart changed."""
    class State:
        fetched, due = time.time() - 3600, False
    asked = server([square(1, 47.5, -122.5, 47.6, -122.4, DRVAL1=5)])
    monkeypatch.setattr(depth, "ENC_CACHE", tmp_path)
    monkeypatch.setattr(common, "answer_fetched", lambda *a: State.fetched)
    monkeypatch.setattr(encupdates, "fresh", lambda mt, box: not State.due)
    State.asked = asked
    State.read = staticmethod(lambda **k: depth._prepared_envelope(H, 5, BOX, **k))
    return State


def test_the_ready_form_is_used_while_its_answer_is(kept):
    first, again = kept.read(geometry=True), kept.read(geometry=True)
    assert kept.asked == [0] and first[0]["raw"] == again[0]["raw"] and (first[0]["parts"][0] == again[0]["parts"][0]).all()
    assert "geometry" not in kept.read()[0]["raw"]


@pytest.mark.parametrize("change", ["fetched again", "chart changed", "not kept"])
def test_the_ready_form_is_made_again_when_the_chart_may_have_changed(kept, change):
    kept.read()
    if change == "fetched again":
        kept.fetched += 60
    elif change == "chart changed":
        kept.due = True
    else:
        kept.fetched = None
    assert "geometry" not in kept.read()[0]["raw"]
    assert kept.asked == [0, 0]


def test_an_answer_the_store_did_not_keep_leaves_no_ready_form(kept):
    kept.fetched = None
    kept.read(), kept.read()
    assert kept.asked == [0, 0]


# ---------------------------------------------------------------- the chart of a route's area

def test_the_tiles_that_cover_a_box():
    assert depth.area_tiles(47.6, -122.6, 47.9, -122.4) == [(47.5, -123.0, 48.0, -122.5), (47.5, -122.5, 48.0, -122.0)]
    assert len(depth.area_tiles(47.4, -122.6, 48.1, -122.4)) == 6


@pytest.fixture
def area(monkeypatch):
    """The chart of 47.5-48 N, 123-122 W: a deep area over the edge of its two tiles, and a rock."""
    deep = square(7, 47.6, -122.6, 47.8, -122.4, DRVAL1=20, DRVAL2=40)
    cover = square(8, 47.0, -123.5, 48.5, -121.5)
    fetched = []

    def envelope(svc, lid, env, geometry=False):
        key = list(depth.LAYERS)[lid]
        fetched.append((svc, key, env["xmin"]))
        return [depth._prep(f) for f in {"depth": [deep], "coverage": [cover]}.get(key, []) if svc == H]
    monkeypatch.setattr(depth, "_layer_ids", lambda svc: {k: i for i, k in enumerate(depth.LAYERS)})
    monkeypatch.setattr(depth, "_prepared_envelope", envelope)
    monkeypatch.setattr(depth, "hazard_layers", lambda: {(H, "rock"): depth._Layer.of_points([rock(1, 47.7, -122.45, VALSOU=1.0)])})
    monkeypatch.setattr(depth, "_area", None)
    return fetched


def test_the_area_is_fetched_once_and_a_feature_over_two_tiles_counts_once(area):
    a = depth.prepare_area([(47.7, -122.55), (47.72, -122.42)])
    assert a.box == (47.5, -123.0, 48.0, -122.0) and a.n_features == 3
    assert not {k for _, k, _ in area} & {"rock", "sounding", "bridge_line", "cable"}         # those come from the region's lists
    n = len(area)
    assert depth.prepare_area([(47.7, -122.5)], margin_nm=1) is a and len(area) == n
    assert depth.prepare_area([(48.2, -122.5)]) is not a
    depth.clear_area()
    assert depth._area is None and depth.use_area(47.6, -122.6, 47.7, -122.5).box == (47.5, -123.0, 48.0, -122.0)


def test_a_leg_out_of_the_area_is_left_to_the_server(area):
    a = depth.use_area(47.6, -122.9, 47.9, -122.2)
    assert a.contains(47.6, -122.9, 47.9, -122.2, 200)
    assert not a.contains(47.6, -122.9, 47.9999, -122.2, 200) and not a.contains(47.6, -122.9989, 47.9, -122.2, 200)


def test_a_leg_answered_from_the_area(area, monkeypatch):
    monkeypatch.setattr(depth, "clearance_features", lambda: {})
    monkeypatch.setattr(depth, "_query_all", lambda *a, **k: pytest.fail("the server was asked"))
    depth.use_area(47.6, -122.6, 47.8, -122.4)
    ok = depth.chart_check(47.65, -122.55, 47.65, -122.45, 5.2)
    near = depth.chart_check(47.7005, -122.55, 47.7005, -122.45, 5.2)          # 56 m north of the rock
    assert (ok.status, ok.decision_chart, ok.shallowest_chart_m) == ("PASS", "harbour", 20)
    assert near.status == "FAIL" and near.hazards == ["rock"]
    assert depth.chart_check(47.7005, -122.55, 47.7005, -122.45, 5.2, buffer_m=50).status == "PASS"


def test_a_leg_whose_rocks_may_lie_outside_the_area_is_asked_of_the_server(area, monkeypatch):
    asked = []
    monkeypatch.setattr(depth, "clearance_features", lambda: {})
    monkeypatch.setattr(depth, "_query_all", lambda *a, **k: (asked.append(a), {})[1])
    depth.use_area(47.6, -122.6, 47.8, -122.4)
    depth.chart_check(47.9999, -122.55, 47.9999, -122.45, 5.2)                 # 11 m inside the area's edge
    assert len(asked) == 1


def test_a_dredged_channel_counts_by_its_depth(area, monkeypatch):
    monkeypatch.setattr(depth, "clearance_features", lambda: {})
    a = depth.use_area(47.6, -122.6, 47.8, -122.4)
    a.layers[(H, "dredged")] = depth._Layer([depth._prep(square(9, 47.64, -122.51, 47.66, -122.49, DRVAL1=3.0, DRVAL2=3.0))])
    r = depth.chart_check(47.65, -122.55, 47.65, -122.45, 5.2)
    assert r.status == "FAIL" and r.shoal_area_m == 3.0


# ---------------------------------------------------------------- bridges and cables

def bridge(name, lat, lon, **attributes):
    return {"attributes": {"OBJNAM": name, **attributes}, "geometry": {"paths": [[[lon, lat - 0.001], [lon, lat + 0.001]]]}}


@pytest.fixture
def clearances(monkeypatch, tmp_path):
    """clearances(kept, due, works): the bridges read from the kept file or the server; `told`: what a plan would warn of."""
    f, told = tmp_path / "clearances.json", []
    monkeypatch.setattr(depth, "CLEARANCE_FILE", f)
    monkeypatch.setattr(depth, "_layer_ids", lambda svc: {"cable": 3, "depth": 1})
    monkeypatch.setattr(depth, "record_fetch", lambda *a: None)
    monkeypatch.setattr(chs, "clearance_list", lambda: [{"scale": "chs", "layer": "cable", **bridge("Canadian", 48.8, -123.4, VERCLR=30.0)}])
    monkeypatch.setattr(common, "stale_used", lambda what, *a: told.append(what))
    monkeypatch.setattr(common, "fetched_at", lambda p: 0)

    def read(kept=True, due=False, works=True):
        monkeypatch.setattr(depth, "_clearances", None)
        if kept:
            f.write_text(json.dumps({"features": [{"scale": H, "layer": "cable", **bridge("Kept", 47.65, -122.5, VERCLR=20.0)}]}))
        monkeypatch.setattr(depth, "is_fresh", lambda *a: not due)

        def envelope(svc, lid, env):
            if not works:
                raise RuntimeError("down")
            return [bridge("New", 47.65, -122.5, VERCCL=21.0)] if svc == H and lid == 3 else []
        monkeypatch.setattr(depth, "_query_envelope", envelope)
        return sorted(g["raw"]["attributes"]["OBJNAM"] for v in depth.clearance_features().values() for g in v)
    read.told = told
    return read


def test_the_bridges_kept_are_used_until_due_and_when_the_server_is_down(clearances):
    assert clearances() == ["Canadian", "Kept"] and clearances(due=True) == ["Canadian", "New"]
    assert not clearances.told
    assert clearances(due=True, works=False) == ["Canadian", "Kept"] and len(clearances.told) == 1


def test_without_any_bridges_it_stops_rather_than_go_on_without(clearances):
    with pytest.raises(RuntimeError):
        clearances(kept=False, works=False)


def test_a_cable_crossed_is_reported_with_its_place(clearances, area):
    clearances()
    depth.use_area(47.6, -122.6, 47.8, -122.4)
    r = depth.chart_check(47.65, -122.55, 47.65, -122.45, 5.2)
    (c,) = r.clearances
    assert (c["type"], c["name"], c["clearance_ft"], c["chart"]) == ("cable", "Kept", 65.6, "harbour") and c["frac"] == pytest.approx(0.5)


def test_every_crossing_once_in_the_overview(monkeypatch):
    layer = lambda *fs: depth._Layer(depth._prep(f) for f in fs)
    monkeypatch.setattr(depth, "clearance_features", lambda: {
        (H, "bridge_line"): layer(bridge("Long Bridge", 47.65, -122.5, VERCLR=20.0), bridge("Long Bridge", 47.65, -122.49, VERCLR=10.0, CATBRG="fixed bridge"),
                                  bridge(None, 47.9, -122.5)),
        ("enc_coastal", "bridge_line"): layer(bridge("Long Bridge", 47.65, -122.5)),
        (H, "cable"): layer(bridge(None, 47.7, -122.3, VERCLR=30.0), bridge(None, 47.7, -122.3, VERCCL=25.0, VERCLR=30.0))})
    cable, long = depth.bridges_overview()
    assert (long["name"], long["min_ft"], long["max_ft"], long["scales"]) == ("Long Bridge", 32.8, 65.6, ["coastal", "harbour"])
    assert (cable["type"], cable["name"], cable["min_ft"], cable["max_ft"]) == ("cable", "", 82.0, 98.4)


# ---------------------------------------------------------------- how well the water was surveyed

def test_how_far_a_charted_depth_may_be_off():
    assert depth.survey_error_ft(4, 20) == pytest.approx(7.56, abs=0.01)
    assert {depth.survey_error_ft(z, 20) for z in (5, 6, 0)} == {2 * depth.survey_error_ft(4, 20)}


@pytest.fixture
def surveys(monkeypatch, tmp_path):
    """Graded B south of 47.5 N, C and, over part of it, D north of it, west of 122.5 W; no grade east of it."""
    small = {"xmin": -123.0, "ymin": 47.0, "xmax": -122.0, "ymax": 48.0}
    monkeypatch.setattr(depth, "SALISH_BOX", small)
    monkeypatch.setattr(depth, "SURVEY_FILE", tmp_path / "surveys.json")
    monkeypatch.setattr(depth, "_surveys", None)
    monkeypatch.setattr(depth, "_ungraded", None)
    monkeypatch.setattr(depth, "record_fetch", lambda *a: None)
    monkeypatch.setattr(depth, "cached_json", lambda *a, **k: {"layers": [{"name": "Harbour.Quality_of_Data_area", "id": 4}]})
    areas = [square(1, 47.0, -123.0, 47.5, -122.5, CATZOC=3), square(2, 47.5, -123.0, 48.0, -122.5, CATZOC=4, SURSTA="19350101", SUREND="1936"),
             square(3, 47.5, -123.0, 47.7, -122.5, CATZOC=5), {"attributes": {"OBJECTID": 4, "CATZOC": 6}, "geometry": None}]
    monkeypatch.setattr(depth, "_region_features", lambda *a, **k: areas)
    return areas


def test_the_grade_of_the_survey_at_a_place(surveys, monkeypatch):
    pts = [(47.25, -122.75), (47.85, -122.75), (47.6, -122.75), (47.25, -122.25), (49.5, -122.75)]
    got = [a and a["grade"] for a in depth.poor_surveys(pts)]
    assert got == [None, 4, 5, 0, None]                       # good, C, the worse of C and D, ungraded, off the charts
    assert depth.poor_surveys(pts[1:2])[0]["from"] == "1935"
    monkeypatch.setattr(depth, "_surveys", None)              # read again from the file
    monkeypatch.setattr(depth, "build_surveys", lambda: pytest.fail("built again"))
    assert [a and a["grade"] for a in depth.poor_surveys(pts)] == got


def test_an_empty_answer_does_not_replace_the_surveys(surveys):
    surveys.clear()
    with pytest.raises(RuntimeError, match="no survey grades"):
        depth.build_surveys()
    assert not depth.SURVEY_FILE.exists()


# ---------------------------------------------------------------- depth samples kept

@pytest.fixture
def samples(monkeypatch, tmp_path):
    monkeypatch.setattr(depth, "SAMPLE_DB", tmp_path / "grid" / "samples.sqlite")
    monkeypatch.setattr(depth, "_db", None)
    monkeypatch.setattr(common, "PLAN", False)
    yield
    if depth._db is not None:
        depth._db.close()


def test_a_point_is_sampled_once(samples):
    asked = []
    fetch = lambda pts: (asked.extend(pts), [None if la > 48 else -la for la, _ in pts])[1]
    pts = [(47.0 + i / 1000, -122.4) for i in range(1200)]
    assert depth.cached_samples("ncei", pts, fetch) == [None if la > 48 else -la for la, _ in pts] and len(asked) == 1200
    assert depth.cached_samples("ncei", pts[::-1], fetch)[-1] == -47.0 and len(asked) == 1200
    depth.cached_samples("bluetopo", pts[:1], fetch)                       # another grid, another depth
    assert len(asked) == 1201


def test_a_failed_request_is_not_kept_as_no_depth(samples):
    def down(pts):
        raise RuntimeError("down")
    with pytest.raises(RuntimeError):
        depth.cached_samples("ncei", [(47.0, -122.4)], down)
    assert depth.cached_samples("ncei", [(47.0, -122.4)], lambda pts: [-9.0]) == [-9.0]


def test_old_samples_are_taken_again(samples, monkeypatch):
    depth.cached_samples("ncei", [(47.0, -122.4), (47.1, -122.4)], lambda pts: [-9.0, -9.0])
    depth._db.execute("update samples set ts = ts - 31 * 86400 where pt like '47.0%'")
    monkeypatch.setattr(depth, "_ncei_fetch", lambda pts: [-8.0] * len(pts))
    assert depth.refresh_samples(log=lambda m: None) == 1 and depth.refresh_samples(log=lambda m: None) == 0
    assert depth.cached_samples("ncei", [(47.0, -122.4), (47.1, -122.4)], None) == [-8.0, -9.0]


REFUSED = urllib.error.HTTPError("https://example.gov", 404, "Not Found", {}, None)      # not a RuntimeError: once stopped the plan


@pytest.mark.parametrize("error", [RuntimeError("down"), REFUSED, ValueError("no JSON")], ids=["down", "refused", "a web page"])
def test_a_depth_grid_that_is_down_is_asked_once_in_a_run(monkeypatch, error):
    asked = []
    monkeypatch.setattr(depth, "_ncei_ok", None)
    monkeypatch.setattr(depth, "ncei_elevations", lambda pts: (asked.append(1), (_ for _ in ()).throw(error))[1])
    with pytest.raises(type(error)):
        depth._ncei_guarded([(47.0, -122.4)])
    for _ in range(2):
        with pytest.raises(RuntimeError):
            depth._ncei_guarded([(47.0, -122.4)])
    assert len(asked) == 1


LEG = (47.60, -122.45, 47.61, -122.45)


def settled(monkeypatch, ncei, bluetopo, station="Test", source="ncei"):
    def grid(v):
        def give(pts):
            if isinstance(v, Exception):
                raise v
            return [v(i) if callable(v) else v for i in range(len(pts))]
        return give
    monkeypatch.setattr(depth, "datums", lambda *a, **k: {"NAVD88": 0.0, "station": station, "distance_km": 12.0})
    monkeypatch.setattr(depth, "_ncei_guarded", grid(ncei))
    monkeypatch.setattr(depth, "bluetopo_elevations", grid(bluetopo))
    monkeypatch.setattr(depth, "_bt_gaps_ok", True)
    r = depth.LegCheck(status="UNDECIDED")
    depth.grid_check(r, *LEG, metres_from_feet(17), source)
    return r


@pytest.mark.parametrize("down", [RuntimeError("down"), REFUSED, OSError("no tile")], ids=["down", "refused", "no file"])
def test_when_a_depth_grid_is_down_the_other_decides_or_the_leg_stays_undecided(monkeypatch, down):
    r = settled(monkeypatch, down, -10.0)
    assert r.status == "PASS" and "BlueTopo grid used instead" in r.reasons[0]
    r = settled(monkeypatch, down, down)
    assert r.status == "UNDECIDED" and f"depth grid not available ({down})" in r.reasons
    r = settled(monkeypatch, lambda i: None if i == 3 else -10.0, down)
    assert r.status == "UNDECIDED" and any("no depth on the grids for 1 of" in x for x in r.reasons)


def test_with_both_grids_the_shallower_counts(monkeypatch):
    assert settled(monkeypatch, -10.0, -4.0, source="both").status == "FAIL"
    assert settled(monkeypatch, -4.0, -10.0, source="both").status == "FAIL"
    r = settled(monkeypatch, -10.0, -9.0, "Bremerton (straight line)", "both")
    assert r.status == "PASS" and r.grid_min_ft_mllw == 29.5 and "Bremerton" in r.reasons[0]


def test_without_a_tide_station_the_grid_is_not_used(monkeypatch):
    monkeypatch.setattr(depth, "datums", lambda *a, **k: (_ for _ in ()).throw(LookupError()))
    r = depth.LegCheck(status="UNDECIDED")
    depth.grid_check(r, *LEG, 5.2)
    assert r.status == "UNDECIDED" and "no tide station" in r.reasons[0]


# ---------------------------------------------------------------- the border

@pytest.fixture
def border(monkeypatch, the_boat):
    """border(us status, Canadian answer): a leg checked on both sides' charts."""
    def check(us, canada):
        monkeypatch.setattr(depth, "in_pass_channel", lambda *a: None)
        monkeypatch.setattr(depth, "chart_check", lambda *a: depth.LegCheck(status=us, reasons=["US"]))
        monkeypatch.setattr(depth, "grid_check", lambda *a: None)

        def leg_check(*a):
            if isinstance(canada, Exception):
                raise canada
            return {"covered": True, "status": canada, "reasons": ["crosses land"] if canada == "FAIL" else [], "min_m": 6.0, "nonna_min_m": 5.5} \
                if canada else {"covered": False}
        monkeypatch.setattr(chs, "leg_check", leg_check)
        return depth.check_leg(48.70, -123.30, 48.72, -123.30, the_boat)
    return check


@pytest.mark.parametrize("us, canada, status, chart", [
    ("PASS", "FAIL", "PASS", ""),                                              # the US chart has decided
    ("NO CHART DATA", "PASS", "PASS", "CHS"), ("NO CHART DATA", "FAIL", "FAIL", "CHS"), ("NO CHART DATA", None, "NO CHART DATA", ""),
    ("NO CHART DATA", RuntimeError("down"), "NO CHART DATA", ""),
    ("UNDECIDED", "PASS", "PASS", "CHS"), ("UNDECIDED", "FAIL", "FAIL", "CHS"), ("UNDECIDED", "UNDECIDED", "UNDECIDED", ""),
    ("UNDECIDED", None, "UNDECIDED", ""), ("UNDECIDED", RuntimeError("down"), "UNDECIDED", "")])
def test_which_countrys_chart_decides(border, us, canada, status, chart):
    r = border(us, canada)
    assert (r.status, r.decision_chart, r.land) == (status, chart, chart == "CHS" and canada == "FAIL")
    if chart:
        assert (r.grid_source, r.grid_min_ft_mllw) == ("NONNA", 18.0)
