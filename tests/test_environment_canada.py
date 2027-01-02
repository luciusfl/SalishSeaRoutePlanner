"""Environment Canada's marine warnings: on which side of the border a point lies, which forecast areas a track crosses,
and what is read from their pages. Checked against the stations of NOAA and CHS, the US marine zones of the NWS and the
official outlines of the areas (all in .cache/, in git)."""
import json
import re
from datetime import date, datetime, timedelta

import numpy as np
import pytest

from tools import common, ecmarine, route
from tools.common import UTC

KEPT = common.CACHE_DIR


def read(name):
    return json.loads((KEPT / name).read_text(encoding="utf-8"))


# ================================================================ the border

def places(d, found):
    """Every (lat, lon) in a station list, however it is laid out."""
    if isinstance(d, dict):
        la, lo = d.get("lat", d.get("latitude")), d.get("lng", d.get("lon", d.get("longitude")))
        if la is not None and lo is not None:
            found.append((float(la), float(lo), d.get("name") or d.get("officialName")))
        for v in d.values():
            places(v, found)
    elif isinstance(d, list):
        for v in d:
            places(v, found)
    return found


@pytest.mark.parametrize("name, canadian, least", [("chs_stations.json", True, 120), ("noaa_tide_stations.json", False, 100)])
def test_every_station_lies_in_its_own_country(name, canadian, least):
    """CHS has its stations in Canada, NOAA its tide stations here in the US."""
    here = [p for p in places(read(name), []) if 46.9 < p[0] < 50.6 and -124.8 < p[1] < -122.0]
    assert len(here) >= least
    assert [p for p in here if ecmarine.canadian(*p[:2]) is not canadian] == []


def test_no_water_of_the_us_marine_zones_is_canadian():
    """They end at the border. By a rough line Turn Point and Stuart Island were Canadian, 6 km off."""
    la, lo = (x.ravel() for x in np.meshgrid(np.arange(48.15, 49.0, 0.02), np.arange(-124.7, -122.7, 0.02), indexing="ij"))
    us = np.zeros(len(la), bool)
    for rings in read("nws_zones.json").values():
        us |= common.points_in_rings(la, lo, rings)
    assert us.sum() > 1000 and [(a, o) for a, o, u in zip(la, lo, us) if u and ecmarine.canadian(a, o)] == []


@pytest.mark.parametrize("name, lat, lon, canadian", [
    ("Turn Point", 48.6889, -123.2373, False), ("Prevost Harbor", 48.679, -123.199, False), ("Patos Island", 48.789, -122.97, False),
    ("Point Roberts", 48.975, -123.064, False), ("Cape Flattery", 48.39, -124.72, False), ("Bedwell Harbour", 48.745, -123.235, True),
    ("Tumbo Island", 48.795, -123.06, True), ("Race Rocks", 48.298, -123.53, True), ("Port Renfrew", 48.55, -124.43, True),
    ("Tsawwassen", 49.0, -123.13, True), ("the strait off Tsawwassen", 48.9, -123.2, True)])
def test_places_near_the_border(name, lat, lon, canadian):
    assert ecmarine.canadian(lat, lon) is canadian


# ================================================================ the forecast areas

ids = lambda *pts: [s for s, _ in ecmarine.areas_on(list(pts))]


@pytest.mark.parametrize("name, lat, lon, sites", [
    ("Sidney", 48.655, -123.3895, ["06100"]), ("Bedwell Harbour", 48.745, -123.235, ["14305"]), ("Swanson Channel", 48.72, -123.30, ["14305"]),
    ("Victoria", 48.405, -123.39, ["07003"]), ("Port Renfrew", 48.54, -124.43, ["07007"]), ("Sooke", 48.33, -123.72, ["07010"]),
    ("Desolation Sound", 50.10, -124.75, ["14301"]), ("Howe Sound", 49.45, -123.30, ["06400"]), ("Seymour Narrows", 50.13, -125.35, ["06800"]),
    ("off Port San Juan, outside the strait", 48.52, -124.85, ["16200"]),
    ("Saanich Inlet, in no outline", 48.60, -123.50, ["06100"]), ("the US side of Haro Strait", 48.60, -123.19, [])])
def test_the_area_of_a_place(name, lat, lon, sites):
    """Bedwell Harbour and Swanson Channel were taken for Haro Strait: a gale warning for the Strait of Georgia was missed there."""
    assert ids((lat, lon)) == sites


def in_ring(lat, lon, ring):
    """Ray casting, written out here so that the tool's own (common.points_in_rings) is not checked by itself."""
    hit = False
    for (x0, y0), (x1, y1) in zip(ring, ring[1:] + ring[:1]):
        if (y0 > lat) != (y1 > lat) and lon < x0 + (lat - y0) / (y1 - y0) * (x1 - x0):
            hit = not hit
    return hit


def test_every_anchorage_and_station_gets_the_area_whose_outline_holds_it():
    """None may be missing: its gale warnings would be too. About 530 Canadian places, a third of them in an outline."""
    zones, held, wrong = read(ecmarine.ZONES_FILE), 0, []
    for la, lo, name in places(read("anchorages.json")["anchorages"], []) + places(read("chs_stations.json"), []):
        if not ecmarine.canadian(la, lo):
            continue
        official = [n for n, rings in zones.items() if sum(in_ring(la, lo, r) for r in rings) % 2]
        held += bool(official)
        got = set(ids((la, lo)))
        if not got or any(not got & ({s} if isinstance(s := ecmarine.SITES[n], str) else set(s(la, lo))) for n in official):
            wrong.append((name, official, got))
    assert held > 100 and wrong == []


@pytest.mark.parametrize("lon", [-123.35, -123.30, -123.27])
def test_either_side_of_the_line_between_haro_strait_and_the_strait_of_georgia(lon):
    """It runs across Swanson Channel from 48.705 N in the west to 48.69; until 2027 the plans had it at 48.78, north of Bedwell Harbour."""
    for lat in np.arange(48.60, 48.685, 0.01):
        assert ids((lat, lon)) == ["06100"], lat
    for lat in np.arange(48.71, 48.79, 0.01):
        assert "14305" in ids((lat, lon)), lat


@pytest.mark.parametrize("name, lat, lon, sites", [
    ("Twin Islands, Indian Arm", 49.348, -122.894, {"14305", "06400"}), ("Gibsons", 49.402, -123.505, {"14301", "06400"}),
    ("Ganges Harbour", 48.85, -123.50, {"14305"})])
def test_in_no_outline_every_area_nearly_as_near_counts(name, lat, lon, sites):
    assert set(ids((lat, lon))) == sites


def test_near_a_dividing_line_both_parts_count():
    """Where they divide the strait is not published."""
    assert ids((48.37, -124.22)) == ["07007", "07010"] and ids((48.28, -123.53)) == ["07010", "07003"]
    for lat in (49.18, 49.25):                     # off Nanaimo the line lies at 49.21
        assert sorted(ids((lat, -123.90))) == ["14301", "14305"]
    assert ids((49.15, -123.70)) == ["14305"] and ids((49.35, -123.90)) == ["14301"]


def test_a_tracks_areas_in_the_order_met():
    assert ids((48.5, -123.0), (48.41, -123.35), (48.55, -123.28), (48.62, -123.28), (48.80, -123.20)) == ["07003", "06100", "14305"]
    assert ecmarine.areas_on([]) == [] and ids((47.6, -122.4)) == []


def test_every_area_has_a_page():
    assert set(read(ecmarine.ZONES_FILE)) == set(ecmarine.SITES)
    fixed = {s for s in ecmarine.SITES.values() if isinstance(s, str)}
    assert fixed | {"07007", "07010", "07003", "14301", "14305"} == set(ecmarine.NAMES)


@pytest.fixture
def outlines(monkeypatch, tmp_path):
    """outlines(areas the server gives, or an error); kept: whether an old copy lies there."""
    monkeypatch.setattr(common, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(common, "is_fresh", lambda p, d: False)
    monkeypatch.setattr(common, "record_fetch", lambda *a, **k: None)
    monkeypatch.setattr(common, "fetched_at", lambda p: None)
    stale = []
    monkeypatch.setattr(common, "stale_used", lambda *a: stale.append(a[0]))

    def use(answer, kept=True):
        if kept:
            (tmp_path / ecmarine.ZONES_FILE).write_text('{"Haro Strait": []}')

        def ask(url, params):
            if isinstance(answer, Exception):
                raise answer
            ring = [[-123.1234567, 48.5, 0.0], [-123.0, 48.5, 0.0], [-123.0, 48.6, 0.0]]
            return {"features": [{"properties": {"NAME": n}, "geometry": {"type": "MultiPolygon", "coordinates": [[ring], [ring]]}} for n in answer]}
        monkeypatch.setattr(common, "http_json", ask)
        return ecmarine.zone_outlines(), stale
    return use


def test_the_outlines_are_fetched_and_kept(outlines):
    got, stale = outlines([*ecmarine.SITES, "Hecate Strait"])
    assert set(got) == set(ecmarine.SITES) and stale == []
    assert got["Haro Strait"] == [[[-123.12346, 48.5], [-123.0, 48.5], [-123.0, 48.6]]] * 2
    assert json.loads((common.CACHE_DIR / ecmarine.ZONES_FILE).read_text()) == got


@pytest.mark.parametrize("answer", [OSError("down"), ["Haro Strait"]], ids=["down", "an area missing"])
def test_a_server_down_or_an_area_missing_keeps_the_old_outlines(outlines, answer):
    got, stale = outlines(answer)
    assert got == {"Haro Strait": []} and len(stale) == 1
    (common.CACHE_DIR / ecmarine.ZONES_FILE).unlink()
    with pytest.raises((OSError, LookupError)):
        outlines(answer, kept=False)


# ================================================================ a page

WIND = "Wind light increasing to southeast 10 to 15 knots early Saturday\nafternoon. Wind increasing to\nsoutheast 25 to 35 late Saturday evening."


def page(warnings, issued="09:30 PM PCT 01 January 2027", wind=WIND, said="Gale warning in effect.\n", waves=""):
    """A forecast page, its text as Environment Canada gave it for Haro Strait that evening."""
    text = (f"Haro Strait\nWarnings\n{warnings}\nForecast\nMarine Forecast\nIssued {issued}\nTonight and Saturday.\n{said}{wind}\nShowers.\n"
            f"Winds\nIssued {issued}\nTonight and Saturday.\n{said}{wind}\nStrong wind warning program has ended for the season.\n{waves}"
            "Weather & Visibility\nShowers this evening.\nExtended Forecast\nSunday\nWind southeast 25 to 35 knots.\n")
    return ("<html><body>" + "".join(f"<p>{x}</p>" for x in text.replace("&", "&amp;").split("\n")) + "</body></html>").encode()


@pytest.fixture
def pages(monkeypatch):
    """pages({site: page or error}): what the server gives; others are calm."""
    def use(given):
        def ask(url):
            p = given.get(re.search(r"siteID=(\d+)", url)[1], page("", said=""))
            if isinstance(p, Exception):
                raise p
            return p
        monkeypatch.setattr(common, "forecast_bytes", ask)
    return use


def test_a_warning_as_issued(pages):
    pages({"06100": page("Gale warning in effect")})
    f = ecmarine.area_forecast("06100")
    assert (f["name"], f["warnings"], f["issued"]) == ("Haro Strait", ["Gale warning in effect"], "09:30 PM PCT 01 January 2027")
    assert f["wind"] == "Tonight and Saturday. Wind light increasing to southeast 10 to 15 knots early Saturday afternoon. Wind increasing to southeast 25 to 35 late Saturday evening."


@pytest.mark.parametrize("lines, found", [
    ("", 0), ("No watches or warnings in effect.", 0), ("Gale warning ended", 0), ("Marine weather statement", 0), ("Strong wind warning cancelled", 0),
    ("Storm warning in effect", 1), ("Strong wind warning in effect", 1), ("Hurricane force wind warning in effect", 1), ("Freezing spray warning in effect", 1),
    ("Gale warning in effect\nFreezing spray warning in effect", 2), ("Gale warning ended\nStrong wind warning in effect", 1)])
def test_which_lines_are_warnings_in_effect(pages, lines, found):
    pages({"06100": page(lines)})
    assert len(ecmarine.area_forecast("06100")["warnings"]) == found


def test_the_waves_are_not_taken_for_wind(pages):
    pages({"16200": page("", waves="Waves\nIssued 04:00 PM PCT 01 January 2027\nSeas 4 metres.\n")})
    assert "Seas" not in ecmarine.area_forecast("16200")["wind"]


@pytest.mark.parametrize("bad", [b"<html><p>Down for maintenance</p></html>", b"", b"<html><p>Haro Strait</p><p>Forecast</p><p>Warnings</p></html>"])
def test_a_page_without_a_place_for_warnings_is_not_a_calm_one(pages, bad):
    pages({"06100": bad})
    with pytest.raises(LookupError):
        ecmarine.area_forecast("06100")
    warns, links, notes = ecmarine.route_warnings([(48.6, -123.3)])
    assert warns == [] and len(links) == 1 and "Haro Strait could not be read" in notes[0] and "check it before leaving" in notes[0]


@pytest.mark.parametrize("issued, last", [("09:30 PM PCT 01 January 2027", date(2027, 1, 2)), ("04:00 PM PDT 31 December 2026", date(2027, 1, 1)),
                                          ("", None), (None, None), ("soon", None), ("04:00 PM 31 Smarch 2027", None)])
def test_the_last_day_a_forecast_covers(issued, last):
    assert ecmarine.forecast_end(issued) == last


# ================================================================ in the plan

HARO, GEORGIA = (48.60, -123.30), (48.85, -123.20)
FRIDAY = datetime(2027, 1, 2, 18, tzinfo=UTC)


def test_each_area_crossed_has_its_warning_and_link(pages):
    pages({"06100": page("Gale warning in effect"), "14305": OSError("timed out"), "06400": page("Storm warning in effect")})
    warns, links, notes = ecmarine.route_warnings([HARO, GEORGIA], FRIDAY)
    assert len(warns) == 1 and warns[0].startswith("Environment Canada, Haro Strait: Gale warning in effect (issued 09:30 PM PCT 01 January 2027): Tonight and")
    assert [x["name"] for x in links] == ["Haro Strait", "Strait of Georgia - south of Nanaimo"] and "siteID=06100" in links[0]["url"]
    assert len(notes) == 1 and "south of Nanaimo could not be read (timed out)" in notes[0]


@pytest.mark.parametrize("day, later", [(1, False), (2, False), (3, True), (9, True)])
def test_a_passage_after_the_forecast(pages, day, later):
    """Issued on the 1st, it covers the 1st and the 2nd, by local days: 23:00 on the 2nd is still in it."""
    pages({"06100": page("Gale warning in effect")})
    [w] = ecmarine.route_warnings([HARO], datetime(2027, 1, day, 23, tzinfo=common.LOCAL_TZ).astimezone(UTC))[0]
    assert ("in effect now" in w and "the forecast ends Sat 02 Jan, before this passage" in w and "knots" not in w) is later


def steps(*pts, t=FRIDAY):
    a, b = route.Waypoint(*pts[0], "A"), route.Waypoint(*pts[-1], "B")
    return [route.Leg(a, b, 0.0, 1.0, steps=[route.Step(*p, t + timedelta(hours=i), 1.0, dt_h=1.0) for i, p in enumerate(pts)])]


@pytest.mark.parametrize("said, t, gale", [
    ("Gale warning in effect", FRIDAY, True), ("Storm warning in effect", FRIDAY, True), ("Hurricane force wind warning in effect", FRIDAY, True),
    ("Strong wind warning in effect", FRIDAY, False), ("Gale warning ended", FRIDAY, False), ("Gale warning in effect", FRIDAY + timedelta(days=1), False)])
def test_a_gale_warning_weighs_on_the_departure(pages, monkeypatch, said, t, gale):
    monkeypatch.setattr(route, "nws_alerts", lambda: [])
    monkeypatch.setattr(route, "zone_spans", lambda legs: {})
    pages({"06100": page(said)})
    assert route.official_gales(steps(HARO, HARO, t=t)) == ([f"{said}, Haro Strait"] if gale else [])


SWANSON, BEDWELL = (48.72, -123.30), (48.745, -123.235)


@pytest.mark.parametrize("track, gale_in, warned", [
    ((SWANSON, BEDWELL), "14305", "Strait of Georgia - south of Nanaimo"),       # missed while they counted as Haro Strait
    ((SWANSON, BEDWELL), "06100", None),                                         # not warned for water she is not in
    ((HARO, SWANSON, BEDWELL), "14305", "Strait of Georgia - south of Nanaimo"), ((HARO, SWANSON, BEDWELL), "06100", "Haro Strait"),
    ((HARO, HARO), "14305", None)])
def test_a_gale_in_one_area_only_reaches_the_plan_and_its_departure(pages, monkeypatch, the_boat, track, gale_in, warned):
    monkeypatch.setattr(route, "nws_alerts", lambda: [])
    monkeypatch.setattr(route, "shallow_pass_check", lambda *a: [])
    monkeypatch.setattr(route, "critical_passes", lambda *a: [])
    pages({s: page("Gale warning in effect" if s == gale_in else "") for s in ("06100", "14305")})
    legs = steps(*track)
    warns, links, notes = route.ec_marine(legs)
    assert [w.split(":")[0] for w in warns] == ([f"Environment Canada, {warned}"] if warned else []) and notes == []
    row = route.depart_row(the_boat, FRIDAY, legs, FRIDAY, FRIDAY + timedelta(hours=8))
    assert ("gale" in dict(route.departure_factors(row, dark=False))) is bool(warned)


def test_when_nothing_can_be_read_the_plan_says_so(monkeypatch):
    monkeypatch.setattr(ecmarine, "areas_on", lambda pts: (_ for _ in ()).throw(OSError("no outlines")))
    warns, links, notes = route.ec_marine(steps(HARO))
    assert warns == links == [] and "could not be read (no outlines): check them before leaving" in notes[0]
