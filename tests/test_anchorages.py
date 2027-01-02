"""Anchorages a plan offers: the rating of a stay, the depth at the lowest tide, park buoys, and the way there by water."""
import json
import math
from datetime import datetime, timedelta

import numpy as np
import pytest

from tools import anchorages as an, common, gates, pathfinder, stationmap, tides, wind
from tools.common import LOCAL_TZ 
from tools.units import metres_from_feet, nm_from_metres

T0 = datetime(2027, 1, 15, 15, 20, tzinfo=LOCAL_TZ)          # the arrival
BAY = {"id": "bay", "name": "The Bay", "lat": 48.0, "lon": -123.0, "kind": "anchorage", "country": "US", "exposed_to": ["S"], "sheltered_from": ["N"],
       "fair_from": ["W"], "fetch_nm": None, "depth_ft": [30, 40], "quote": "q", "source": {"chapter": "7", "para": 58}, "check": {"page": 12}}
LEVELS = an.LEVELS


def rec(**change):
    return {**BAY, **change}


# ================================================================ one hour of wind

@pytest.mark.parametrize("deg, name", [(0, "N"), (22.4, "N"), (22.5, "NE"), (67.5, "E"), (180, "S"), (337.4, "NW"), (337.5, "N"), (359.9, "N"), (360, "N"), (-10, "N")])
def test_the_eight_sectors(deg, name):
    assert an.sector(deg) == name


@pytest.mark.parametrize("gust", [None, 30, 39, 40, 45, 60])
@pytest.mark.parametrize("speed", [5, 9, 12, 17, 20, 30, 34, 35, 45])
def test_an_open_spot_is_never_rated_above_a_sheltered_one(speed, gust):
    """In the same wind and gusts; gusts drag an anchor wherever they come from."""
    sheltered = an.ORDER[an.rate_hour(rec(), speed, 0, gust)[0]]
    for r, d in ((rec(), 180), (rec(), 270), (rec(fair_weather_only=True), 90), (rec(kind="indifferent"), 90), (rec(), 90),
                 (rec(fetch_nm=[2.0] * 16), 90), (rec(fetch_nm=[9.0] * 16), 90)):
        assert an.ORDER[an.rate_hour(r, speed, d, gust)[0]] >= sheltered


def test_strong_gusts_rule_out_an_open_spot():
    """From 25 kn where exposed, fair weather only or over 3 nm of water, from 30 where partly protected (the user,
    2027-01-01); behind land 25 to 39 kn cost nothing, 40 the great."""
    assert [an.rate_hour(rec(), 12, 0, g)[0] for g in (25, 30, 39, 40)] == ["great", "great", "great", "acceptable"]
    for limit, r, d in ((25, rec(), 180), (25, rec(fetch_nm=[3.1] * 16), 90), (25, rec(fair_weather_only=True), 90), (25, rec(kind="indifferent"), 90),
                        (30, rec(), 270), (30, rec(fetch_nm=[3.0] * 16), 90)):
        assert an.rate_hour(r, 12, d, limit - 1)[0] in ("good", "acceptable")
        level, why, _ = an.rate_hour(r, 12, d, limit)
        assert level == "not advised" and "12 kn" in why and f" g{limit}" in why                # the reason names the gusts


def test_without_shelter_data_nothing_is_ruled_out_but_strong_gusts_cost_the_good():
    assert an.rate_hour(rec(), 5, 90, 24)[0] == "good" and an.rate_hour(rec(), 5, 90, 25)[0] == "acceptable"
    assert an.rate_hour(rec(), 30, 90)[0] == "acceptable"


@pytest.mark.parametrize("change, from_, ok_below", [({}, 180, 18), ({}, 270, 25), (dict(fair_weather_only=True), 90, 15), (dict(kind="indifferent"), 90, 15)])
def test_the_limits_of_an_open_spot(change, from_, ok_below):
    """Exposed, only fair, fair weather only: good under 10 kn, acceptable under its own limit."""
    got = [an.rate_hour(rec(**change), kn, from_)[0] for kn in (9.9, 10, ok_below - 0.1, ok_below)]
    assert got == ["good", "acceptable", "acceptable", "not advised"]


def test_landlocked_is_great_from_everywhere_until_it_blows_hard():
    r = rec(all_weather=True, exposed_to=["S"])
    assert {an.rate_hour(r, 30, d)[0] for d in range(0, 360, 45)} == {"great"} and an.rate_hour(r, 35, 180)[0] == "acceptable"


def test_exposed_wins_where_the_pilot_says_both():
    assert an.rate_hour(rec(sheltered_from=["S"]), 20, 180)[0] == "not advised"


@pytest.mark.parametrize("from_, level", [(90, "not advised"), (101, "not advised"), (102, "great"), (78, "great"), (79, "not advised")])
def test_the_fetch_is_the_one_toward_the_wind(from_, level):
    """Open only due east: of 16 directions 22.5° apart, those within 11.25° of 90."""
    f = [0.3] * 16
    f[4] = 8.0
    assert an.rate_hour(rec(exposed_to=[], sheltered_from=[], fair_from=[], fetch_nm=f), 20, from_)[0] == level


@pytest.mark.parametrize("fetch, speed, level", [(1.0, 30, "great"), (1.1, 14, "good"), (3.0, 24, "acceptable"), (3.0, 25, "not advised"), (3.1, 9, "good"),
                                                (3.1, 17, "acceptable"), (3.1, 18, "not advised")])
def test_how_far_the_wind_blows_over_water(fetch, speed, level):
    assert an.rate_hour(rec(fetch_nm=[fetch] * 16), speed, 90)[0] == level


# ================================================================ park buoys

WA = {"id": "wa", "name": "Some Park", "owner": "Washington State Parks", "country": "US", "count": 17, "lat": 48.0, "lon": -123.0, "buoys": [[48.0, -123.0]],
      "url": "https://parks.wa.gov/x", "limits": [{"max_length_ft": 45, "below_kn": None}], "rules": "3 nights", "sources": [{"url": "u", "quote": "q"}]}
# Parks Canada: "Up to 15 meters (50 feet) with winds under 30 knots. Up to 12 meters (40 feet) with winds from 30-37 knots."
PC = dict(WA, owner="Parks Canada", limits=[{"max_length_ft": 49.2, "below_kn": 30}, {"max_length_ft": 39.4, "below_kn": 37}])


@pytest.mark.parametrize("park, kn, feet, fits", [(WA, 50, 45, True), (WA, 5, 45.1, False), (PC, 29, 49, True), (PC, 30, 49, False), (PC, 30, 39, True),
                                                 (PC, 37, 39, False), (PC, 29, 50, False), (WA, 20, None, True)])
def test_which_boat_a_buoy_takes(park, kn, feet, fits):
    assert an.buoy_fits(park, kn, feet) is fits
    assert (an.with_buoy("good", "w", False, kn, park, feet)[0] != "unusable") is fits


@pytest.mark.parametrize("level, sea, kn, then", [("great", False, 20, "great"), ("good", True, 9, "great"), ("acceptable", False, 40, "good"),
                                                  ("not advised", True, 24, "acceptable"), ("not advised", True, 25, "not advised"),
                                                  ("not advised", False, 25, "acceptable"), ("unusable", False, 5, "unusable")])
def test_a_buoy_is_one_step_better_but_no_help_in_a_sea(level, sea, kn, then):
    assert an.with_buoy(level, "w", sea, kn, WA, 41)[0] == then
    assert an.with_buoy(level, "w", sea, kn, None, 41)[0] == level


def test_a_parks_buoys_are_a_choice_of_their_own(monkeypatch):
    """With the shelter of the pilot's anchorage they lie in; not a day-use park, not a place the pilot warns of."""
    alone, day = dict(WA, id="alone", fetch_nm=[1.0] * 16), dict(WA, id="day", day_use_only=True)
    monkeypatch.setattr(an, "load", lambda: {"anchorages": [rec(entrance_ft=8), rec(id="no", kind="avoid")]})
    monkeypatch.setattr(an, "buoy_parks", lambda: [dict(WA, anchorage="bay"), alone, day, dict(WA, id="nowhere", lat=None)])
    records, park_of = an._records()
    assert [r["id"] for r in records] == ["bay", "wa", "alone"] and set(park_of) == {"wa", "alone"}
    tied, free = records[1:]
    assert tied["sheltered_from"] == ["N"] and tied["entrance_ft"] == 8 and tied["depth_ft"] is None and tied["name"] == "Some Park (park buoys)"
    assert free["sheltered_from"] == [] and free["fetch_nm"] == [1.0] * 16
    assert an._buoy_text(WA) == "17 public buoys ([Washington State Parks](https://parks.wa.gov/x), boats to 45 ft)"


def test_the_buoy_list_built_again(monkeypatch, tmp_path):
    """Buoys in parks by their area; tied to the anchorage within 0.25 nm of one of them; the Canadian parks as written."""
    file = tmp_path / "buoys.json"
    hand = dict(PC, id="ca", anchorage="far", anchorage_set_by_hand=True)
    file.write_text(json.dumps({"about": "a", "parks": [{"area": "Clark", "owner": "Washington State Parks", "url": "https://clark"}, hand]}))
    mile = 1 / 60
    near, far = [48.0 + 0.24 * mile, -123.0], [48.5 + 0.26 * mile, -123.0]
    pages = [{"features": [{"attributes": {"AreaName": n}, "geometry": {"y": la, "x": lo}} for n, (la, lo) in
                           (("Clark ", near), ("Clark", [48.01, -123.0]), ("Saltwater", far))], "exceededTransferLimit": True},
             {"features": [{"attributes": {"AreaName": "Clark"}, "geometry": None}]}]
    asked = []
    monkeypatch.setattr(common, "http_json", lambda url, p: asked.append(p["resultOffset"]) or pages[len(asked) - 1])
    monkeypatch.setattr(common, "record_fetch", lambda *a, **k: None)
    monkeypatch.setattr(an, "BUOYS", file)
    monkeypatch.setattr(an, "load", lambda: {"anchorages": [rec(), rec(id="far", lat=48.5), rec(id="shoal", kind="avoid", lat=near[0])]})
    monkeypatch.setattr(an, "fetch_nm", lambda la, lo: [round(la, 3)])
    an.build_buoys()
    clark, salt, ca = json.loads(file.read_text(encoding="utf-8"))["parks"]
    assert asked == [0, 3] and (clark["count"], clark["name"], clark["url"], clark["anchorage"]) == (2, "Clark Island", "https://clark", "bay")
    assert [clark["lat"], clark["lon"]] in clark["buoys"] and "fetch_nm" not in clark
    assert salt["day_use_only"] and salt["anchorage"] is None and salt["fetch_nm"] == [round(far[0], 3)]
    assert ca == hand
    monkeypatch.setattr(common, "http_json", lambda url, p: {"features": []})
    before = file.read_text(encoding="utf-8")
    with pytest.raises(RuntimeError, match="kept"):
        an.build_buoys()
    assert file.read_text(encoding="utf-8") == before


# ================================================================ a stay of 12 hours

@pytest.fixture
def stay(monkeypatch, the_boat):
    """stay(record, wind, tide): the rating of the night from 15:20; wind(h) -> (kn, from, gust) by hours after
    15:00 or None, tide(h) -> ft or None."""
    def use(r, wind_=lambda h: (5, 0, None), tide=lambda h: 5.0, park=None, **k):
        zero = T0.replace(minute=0)
        monkeypatch.setattr(wind, "fetch", lambda p: None)

        def at(la, lo, t):
            w = wind_((t - zero) / timedelta(hours=1))
            return None if w is None else wind.Wind(t, w[0], w[1], w[2], "HRRR")
        monkeypatch.setattr(wind, "wind_at", at)

        def height(la, lo, t):
            h = tide((t - zero) / timedelta(hours=1))
            return None if h is None else tides.Tide(t, h, "MLLW", "S")
        monkeypatch.setattr(tides, "tide_at", height)
        return an.assess(the_boat, r, T0, park=park, **k)
    return use


def test_the_worst_hour_of_the_night_counts(stay):
    a = stay(rec(), lambda h: (22, 180, 30) if h == 12 else (8, 0, 12))
    assert a["rating"] == "not advised" and a["worst_time"].startswith("2027-01-16T03:00") and "exposed to S" in a["reason"]
    assert a["wind"] == "8–22 kn, gusts 30, from N/S" and a["model"] == "HRRR"
    assert stay(rec(), lambda h: (22, 180, 30) if h == 13 else (8, 0, 12))["rating"] == "great"


def test_of_hours_as_bad_the_windiest_is_named(stay):
    a = stay(rec(), lambda h: ({3: 20, 6: 24, 9: 21}.get(h, 5), 180, None))
    assert a["reason"].startswith("24 kn S") and a["worst_time"].startswith("2027-01-15T21:00")


def test_without_wind_the_rating_is_unknown(stay):
    a = stay(rec(), lambda h: None)
    assert (a["rating"], a["reason"], a["worst_time"]) == ("unknown", "no wind forecast", None) and "wind" not in a


def low(feet, at):
    """A tide of 5 ft but for the quarter hour nearest `at` hours after 15:00."""
    return lambda h: feet if abs(h - at) < 0.13 else 5.0


@pytest.mark.parametrize("charted, tide, enough", [(10, 0.0, True), (10, -0.1, False), (12, -2.0, True), (12, -2.1, False), (8, 2.0, True), (8, 1.9, False), (15.9, -6, False)])
def test_ten_feet_at_the_lowest_tide_of_the_stay(stay, charted, tide, enough):
    """Draft 6 ft and 4 ft to spare; the low at 02:30, in the night."""
    a = stay(rec(depth_ft=[charted, 40]), tide=low(tide, 11.5))
    assert (a["rating"] != "unusable") is enough
    if not enough:
        assert a["reason"].startswith("too shallow") and "Sat 02:30" in a["reason"] and "less than 6 ft draft + 4 ft" in a["reason"]


@pytest.mark.parametrize("hour, seen", [(-14.75, True), (11.9, True), (12.5, False)])
def test_the_low_waters_looked_at(stay, hour, seen):
    """From the start of the arrival day to the end of the 12 hours."""
    assert (stay(rec(depth_ft=[10, 40]), tide=low(-3, hour))["rating"] == "unusable") is seen


@pytest.mark.parametrize("check, pilot, enough", [({"grid_depth_ft_mllw": 9}, 30, False), ({"grid_depth_ft_mllw": 30}, 9, False), ({"chart_depth_ft": 9}, 30, False),
                                                 ({"grid_depth_ft_mllw": 30}, 30, True), ({"grid_depth_ft_mllw": 9}, None, False)])
def test_the_shallower_of_pilot_and_chart_counts(stay, check, pilot, enough):
    a = stay(rec(depth_ft=pilot and [pilot, 40], check=check), tide=lambda h: 0.0)
    assert (a["rating"] != "unusable") is enough


def test_the_reason_names_where_the_depth_is_from(stay):
    assert "9 ft MLLW (grid)" in stay(rec(check={"grid_depth_ft_mllw": 9}), tide=lambda h: 0.0)["reason"]
    assert "9 ft MLLW (Coast Pilot)" in stay(rec(depth_ft=[9, 40]), tide=lambda h: 0.0)["reason"]
    ca = rec(country="CA", source={"chapter": "PAC201-6", "para": 1}, check={"chart_depth_ft": 9})
    assert "9 ft chart datum (chart)" in stay(ca, tide=lambda h: 0.0)["reason"]


def test_without_a_tide_ten_feet_must_be_charted(stay):
    assert stay(rec(depth_ft=[9.9, 40]), tide=lambda h: None)["rating"] == "unusable"
    assert stay(rec(depth_ft=[10, 40]), tide=lambda h: None)["rating"] == "great"


def test_a_shallow_anchorage_says_what_is_left_at_low_water(stay):
    assert stay(rec(depth_ft=[12, 40]), tide=low(-1, 11.5))["tide_notes"] == ["12 ft MLLW + lowest low water -1.0 ft (Sat 02:30) = 11 ft"]
    assert stay(rec(depth_ft=[16, 40]), tide=low(-1, 11.5))["tide_notes"] == []


def test_an_entrance_needs_the_tide_on_arrival(stay):
    """6 ft charted: 4 ft of tide at 15:20."""
    ok, early = (stay(rec(entrance_ft=6), tide=lambda h, x=x: x if 0.3 < h < 0.4 else 9.0 if h > 0 else -1.0) for x in (4.0, 3.9))
    assert ok["rating"] == "great" and ok["tide_notes"] == ["entrance 6 ft MLLW: needs tide ≥ 4 ft, 4.0 ft on arrival"]
    assert early["rating"] == "acceptable" and early["tide_notes"][0].endswith("(wait for the tide)")
    assert stay(rec(entrance_ft=12), tide=lambda h: -1.0)["tide_notes"] == []
    assert stay(rec(entrance_ft=6), lambda h: (25, 180, None), tide=lambda h: 0.0)["rating"] == "not advised"      # never made better


def test_what_dries_is_never_offered(stay):
    for tide in (lambda h: 9.0, lambda h: None):
        a = stay(rec(dries=True, entrance_ft=6), tide=tide)
        assert (a["rating"], a["reason"]) == ("unusable", "dries at low water")


def test_a_buoy_in_the_night(stay):
    a = stay(rec(depth_ft=None), lambda h: (20, 180, None), park=WA)
    assert a["rating"] == "acceptable" and a["reason"].endswith("on a park buoy")
    assert stay(rec(depth_ft=None), lambda h: (30, 0, None), park=PC)["rating"] == "unusable"          # 41 ft, 30 kn: over 12 m


# ================================================================ the way there by water

CELL = 50.0


def chart(*rows):
    """A land raster drawn in text, 50 m cells: # land. Returns (land, position of a cell)."""
    mask = np.array([[c == "#" for c in r] for r in rows])
    dlat = nm_from_metres(CELL) / 60
    dlon = dlat / math.cos(math.radians(48))

    def to_cell(la, lo):
        return math.floor((48 - la) / dlat), math.floor((lo + 123) / dlon)
    return (mask, to_cell, *mask.shape), lambda r, c: (48 - (r + 0.5) * dlat, -123 + (c + 0.5) * dlon)


def way(rows, a, track, max_nm=5):
    land, at = chart(*rows)
    return an.water_distance(*at(*a), [(*at(*p), None) for p in track], max_nm, land)


def nm(cells):
    return round(nm_from_metres(cells * CELL), 1)


OPEN = ["." * 60] * 30


def test_straight_over_open_water():
    assert way(OPEN, (5, 2), [(5, 50)]) == (nm(48), 0)
    assert way(OPEN, (2, 2), [(22, 22)]) == (nm(20 * math.sqrt(2)), 0)


def test_the_nearest_point_of_the_track_is_where_to_turn_off():
    assert way(OPEN, (25, 30), [(5, c) for c in range(0, 60, 10)]) == (nm(20), 3)


WALL = ["." * 30 + "##########" + "." * 20] * 25 + ["." * 60] * 5


def test_land_is_gone_around():
    """A wall ten cells wide, open in the south: down, across and up again."""
    d, i = way(WALL, (2, 25), [(2, 45)])
    down = (23 - 5) + 5 * math.sqrt(2)                       # 23 rows down and 5 columns across, diagonal where that saves
    assert d == pytest.approx(nm(2 * down + 10), abs=0.06) and i == 0


def test_closed_off_by_land():
    assert way(["." * 30 + "##########" + "." * 20] * 30, (2, 25), [(2, 45)]) is None


def test_not_farther_than_asked():
    assert way(OPEN, (5, 2), [(5, 50)], max_nm=1.2) is None and way(OPEN, (5, 2), [(5, 50)], max_nm=1.35) is not None


def test_the_way_around_counts_not_the_straight_line():
    """20 cells straight, 60 and more around: not within 1.2 nm."""
    d, _ = way(WALL, (2, 25), [(2, 45)])
    assert way(WALL, (2, 25), [(2, 45)], max_nm=d + 0.1) is not None and way(WALL, (2, 25), [(2, 45)], max_nm=d - 0.1) is None


@pytest.mark.parametrize("wide, found", [(1, True), (2, True), (3, False)])
def test_an_entrance_too_narrow_for_the_raster(wide, found):
    """A bay closed on the raster by one or two cells has an entrance the cells can't show; three are land."""
    bay = ["#" * 60] * 5 + ["#" * 10 + "." * 10 + "#" * wide + "." * (40 - wide)] * 5 + ["#" * 60] * 5
    assert (way(bay, (7, 12), [(7, 50)]) is not None) is found


def test_land_far_from_the_anchorage_is_not_crossed():
    """A thin neck 1.3 nm away is no entrance of this bay."""
    neck = ["#" * 100] + ["." * 60 + "#" + "." * 39] * 3 + ["#" * 100]
    assert way(neck, (2, 10), [(2, 90)]) is None


def test_an_anchorage_charted_a_little_ashore():
    shore = ["#" * 60] * 3 + ["." * 60] * 10
    assert way(shore, (1, 5), [(5, 40)]) is not None
    assert way(["#" * 60] * 6 + ["." * 60] * 10, (1, 5), [(8, 40)]) is None


PASS = {"name": "The Pass", "radius_m": 200.0}


def test_a_pass_the_track_does_not_take_is_closed(monkeypatch):
    """The only opening in the wall is a tidal pass: the bay behind it is reached only by a track through it."""
    rows = ["." * 30 + "##########" + "." * 20] * 10 + ["." * 60] * 3 + ["." * 30 + "##########" + "." * 20] * 10
    land, at = chart(*rows)
    gate = dict(PASS, lat=at(11, 35)[0], lon=at(11, 35)[1])
    monkeypatch.setattr(gates, "narrow_passes", lambda: [gate])
    past, through = [(*at(2, 50), None)], [(*at(2, 50), None), (*at(11, 36), None)]
    [(p, m)] = an.pass_closures(past, land)
    assert p is gate and m[11, 35] and m[11, 35 + 4] and not m[11, 35 + 5] and not m[2, 50]
    assert an.water_distance(*at(2, 10), past, 5, land) is not None
    assert an.water_distance(*at(2, 10), past, 5, (land[0] | m, *land[1:])) is None
    assert an.pass_closures(through, land) == []


def test_a_pass_with_an_area(monkeypatch):
    land, at = chart(*OPEN)
    corners = [at(5, 10), at(5, 20), at(9, 20), at(9, 10), at(5, 10)]
    ring = [[lo, la] for la, lo in corners]
    monkeypatch.setattr(gates, "narrow_passes", lambda: [{"name": "Channel", "areas": [[ring]]}])
    [(_, m)] = an.pass_closures([(*at(25, 50), None)], land)
    assert m[7, 15] and m[5, 10] and not m[3, 15] and not m[7, 23]
    assert an.pass_closures([(*at(7, 15), None)], land) == []
    assert an.pass_closures([(*at(11, 15), None)], land) == [] and an.pass_closures([(*at(14, 15), None)], land) != []     # 100 and 250 m off


@pytest.fixture
def lattice(monkeypatch, tmp_path):
    """lattice(rows): the path finder's 75 m water, drawn in text, around a place in the Strait."""
    def use(*rows):
        whole = pathfinder.Grid.around(48.3, -123.0, 48.4, -122.9)
        g = pathfinder.Grid(whole.r0, whole.c0, len(rows), len(rows[0]))
        monkeypatch.setattr(pathfinder.Grid, "around", classmethod(lambda c, *a, **k: g))
        monkeypatch.setattr(stationmap, "water_window", lambda grid, **k: np.array([[c == "." for c in r] for r in rows]))
        monkeypatch.setattr(stationmap, "tiles_made", lambda sub: 0)
        monkeypatch.setattr(stationmap, "FIELD_DB", tmp_path / "fields.sqlite")
        monkeypatch.setattr(gates, "narrow_passes", lambda: [])
        return lambda r, c: g.latlon(r, c)
    return use


def test_the_same_way_from_the_kept_map(lattice):
    at = lattice(*(["." * 100] * 40))
    a = rec(lat=at(20, 10)[0], lon=at(20, 10)[1])
    track = [(*at(20, c), None) for c in (90, 70, 95)]
    assert an.lattice_distances(track, [a], 4) == {"bay": (pytest.approx(nm_from_metres(60 * 75), abs=0.06), 1)}
    assert an.lattice_distances(track, [a], 2) == {"bay": None}              # not within 2 nm
    assert an.lattice_distances(track, [], 4) == {}


def test_what_the_kept_map_does_not_hold_is_left_to_the_search(lattice):
    at = lattice(*(["#" * 50 + "." * 50] * 40))
    ashore = rec(lat=at(20, 5)[0], lon=at(20, 5)[1])
    assert an.lattice_distances([(*at(20, 60), None)], [ashore], 6) == {}


@pytest.mark.parametrize("inside, through, reached", [(False, False, False), (False, True, True), (True, False, True)])
def test_a_pass_on_the_kept_map(lattice, monkeypatch, inside, through, reached):
    """The one opening in a wall is a tidal pass: closed, unless the track goes through it or the anchorage lies in it."""
    at = lattice(*(["." * 30 + "#" * 10 + "." * 60] * 15 + ["." * 100] * 3 + ["." * 30 + "#" * 10 + "." * 60] * 15))
    la, lo = at(16, 35)
    monkeypatch.setattr(gates, "narrow_passes", lambda: [dict(PASS, lat=la, lon=lo, radius_m=300.0)])
    a = rec(lat=at(16, 35 if inside else 10)[0], lon=at(16, 35 if inside else 10)[1])
    track = [(*at(16, 80), None)] + ([(*at(16, 36), None)] if through else [])
    assert (an.lattice_distances(track, [a], 4).get("bay") is not None) is reached


# ================================================================ what a plan lists

@pytest.fixture
def passage(monkeypatch, the_boat):
    """passage(records, water={id: (nm off, point) or None}, ratings={id: rating}): a track of 11 points a mile
    apart northward, an hour each, its anchorages and what they are rated."""
    def use(records, water, ratings=None, **k):
        points = [(48.0 + i / 60, -123.0, T0 + timedelta(hours=i)) for i in range(11)]
        asked = []
        monkeypatch.setattr(an, "_pilot_note", lambda: None)
        monkeypatch.setattr(an, "_fetch_wind", lambda r: None)
        monkeypatch.setattr(an, "_records", lambda: (records, {}))
        monkeypatch.setattr(an, "lattice_distances", lambda p, cand, radius: asked.extend(r["id"] for r in cand) or {r["id"]: water[r["id"]] for r in cand})
        monkeypatch.setattr(an, "assess", lambda b, r, arrive, hours, park: {"rating": (ratings or {}).get(r["id"], "great")})
        return an.along_route(the_boat, points, 4, **k), asked
    return use


def near(i, nm_east, id_, **change):
    """An anchorage nm_east of point i."""
    return rec(id=id_, lat=48.0 + i / 60, lon=-123.0 + nm_east / 60 / math.cos(math.radians(48)), **change)


def test_listed_in_passage_order_with_the_arrival(passage):
    out, _ = passage([near(8, 1, "b"), near(5, 2, "a")], {"a": (2.5, 5), "b": (1.0, 8)})
    assert [x["id"] for x in out] == ["a", "b"]
    assert out[0]["off_nm"] == 2.5 and out[0]["arrive"] == (T0 + timedelta(hours=5.5)).isoformat()       # 2.5 nm at 5 kn
    assert out[0]["page"] == 12 and "deepzoom.com" in out[0]["link"]


def test_none_where_going_back_is_shorter(passage):
    """2.1 nm off: from the point 2 nm out the start is as near, a mile on it is not."""
    out, _ = passage([near(2, 2, "early"), near(3, 2, "later")], {"early": (2.1, 2), "later": (2.1, 3)})
    assert [x["id"] for x in out] == ["later"]


def test_what_is_too_far_or_closed_off_is_left_out(passage):
    out, asked = passage([near(5, 3.9, "in"), near(5, 4.1, "out"), near(6, 1, "behind")], {"in": (4.0, 5), "behind": None})
    assert [x["id"] for x in out] == ["in"] and "out" not in asked


def test_the_destination_itself_is_not_listed_but_its_neighbours_are(passage):
    _, asked = passage([near(10, 0.29, "itself"), near(10, 0.31, "beside")], {"beside": (0.4, 10), "itself": (0.3, 10)})
    assert asked == ["beside"]


def test_unusable_and_drying_spots_are_left_out_unless_asked(passage):
    spots, water = [near(5, 1, "shoal"), near(6, 1, "flats", dries=True), near(7, 1, "rough")], {"shoal": (1, 5), "flats": (1, 6), "rough": (1, 7)}
    rated = {"shoal": "unusable", "rough": "not advised"}
    assert [x["id"] for x in passage(spots, water, rated)[0]] == ["rough"]
    assert [x["id"] for x in passage(spots, water, rated, include_shallow=True)[0]] == ["shoal", "flats", "rough"]


def test_the_nights_stop_best_first(monkeypatch, the_boat):
    spots = [near(0, 0.1, "a"), near(0, 0.2, "b"), near(0, 0.29, "c"), near(0, 0.35, "off")]
    monkeypatch.setattr(an, "_records", lambda: (spots, {}))
    monkeypatch.setattr(an, "_fetch_wind", lambda r: None)
    monkeypatch.setattr(an, "assess", lambda b, r, *a: {"rating": {"a": "not advised", "b": "unknown", "c": "good"}[r["id"]]})
    assert [x["id"] for x in an.at_destination(the_boat, 48.0, -123.0, T0)] == ["c", "b", "a"]


# ================================================================ the records and the pilots

def test_how_a_source_is_cited():
    assert an.source_label({"chapter": "7", "para": 58}, 12) == "Coast Pilot ch 7 (58), p. 12"
    assert an.source_label({"chapter": "PAC201-6", "para": 718}, "6-66") == "PAC 201 ch 6 (718), p. 6-66"
    assert an.source_label({"chapter": None, "doc": "BC Parks"}) == "BC Parks"


@pytest.fixture
def pilots(monkeypatch, tmp_path):
    """One chapter of each pilot, and where the records and the review list are written."""
    text = {"7": [{"n": 58, "page": 12, "text": "The Bay affords good anchorage in 30 to 40 feet, mud bottom."}, {"n": 59, "page": 12, "text": "A wharf."}],
            "PAC201-6": [{"n": 718, "page": "6-66", "text": "Anchorage is obtained in 9 m."}]}
    monkeypatch.setattr(an, "chapter_ids", lambda: list(text))
    monkeypatch.setattr(an, "paragraphs", lambda ch: (text[ch], "2026"))
    monkeypatch.setattr(an, "REVIEW_FILE", tmp_path / "busy" / "review.json")
    fetched = []
    monkeypatch.setattr(common, "record_fetch", lambda f, *a, **k: fetched.append(getattr(f, "name", f)))
    return fetched


def test_paragraphs_are_found_in_the_book_asked(pilots):
    assert [(p["chapter"], p["n"]) for p in an.find_paragraphs()] == [("7", 58), ("PAC201-6", 718)]
    assert [p["n"] for p in an.find_paragraphs(which="us")] == [58] and [p["n"] for p in an.find_paragraphs(which="ca")] == [718]


def test_quotes_no_longer_in_the_pilot_are_listed(pilots, monkeypatch, tmp_path):
    for n in ("bridges", "passes"):
        (tmp_path / f"{n}.json").write_text("{}")
    book = {"bridges": [{"id": "b1", "sources": [{"chapter": "7", "para": 58, "quote": "Good  anchorage in 30 to 40 feet"}]}],
            "passes": [{"name": "P", "cautions": [{"quote": "obtained in 12 m", "source": {"doc": "pilot", "chapter": "PAC201-6", "para": 718}},
                                                  {"quote": "ours", "source": {"doc": "local"}}]}]}
    monkeypatch.setattr(common, "records", lambda n: book[n])
    monkeypatch.setattr(common, "record_path", lambda n: tmp_path / f"{n}.json")
    assert an.check_bridge_quotes() == ["passes.json P: PAC201-6 ¶718"] == an.records_to_review()
    assert pilots == ["bridges.json"]                                    # only what was found whole counts as checked


@pytest.fixture
def checked(pilots, monkeypatch, tmp_path):
    """checked(record, depth=ft by the grid): the problems the check of the records finds."""
    from tools import depth
    monkeypatch.setattr(an, "DATA", tmp_path / "anchorages.json")
    monkeypatch.setattr(an, "named_waters", lambda: [])
    monkeypatch.setattr(an, "fetch_nm", lambda la, lo: [1.0] * 16)
    symbol = {"name": "A", "category": "c", "lat": 48.0 + 0.4 / 60, "lon": -123.0}
    monkeypatch.setattr(an, "charted_anchorages", lambda: [symbol, dict(symbol, lat=48.0 + 0.6 / 60)])
    monkeypatch.setattr(tides, "datums", lambda la, lo, need: {"NAVD88": 2.0, "MLLW": 0.0, "station": "S"})

    def use(r, depth_ft=35.0, ncei_down=False):
        an.DATA.write_text(json.dumps({"anchorages": [r]}))
        elevation = None if depth_ft is None else metres_from_feet(-(depth_ft + 2.0))     # NAVD88 lies 2 ft above MLLW here

        def ncei(pts):
            if ncei_down:
                raise ncei_down
            return [elevation for _ in pts]
        monkeypatch.setattr(depth, "ncei_elevations", ncei)
        monkeypatch.setattr(depth, "bluetopo_elevations", lambda pts: [elevation for _ in pts])
        an.build()
        return json.loads(an.DATA.read_text(encoding="utf-8"))["anchorages"][0]["check"]
    return use


GOOD = rec(quote="good anchorage in 30 to 40 feet")


def test_a_record_is_checked_against_pilot_and_grid(checked):
    c = checked(GOOD)
    assert c["problems"] == [] and c["quote_found"] and c["page"] == 12 and c["grid_depth_ft_mllw"] == 35.0 and [x["nm"] for x in c["charted"]] == [0.4]
    for down in (RuntimeError("503"), OSError("403")):
        assert checked(GOOD, ncei_down=down)["grid"].startswith("BlueTopo")


@pytest.mark.parametrize("change, depth_ft, problem", [
    ({"quote": "anchorage in 50 feet"}, 35, "quote not found"), ({}, -2, "on land or drying"), ({}, 11.9, "grid depth 12 ft vs Coast Pilot 30–40 ft"),
    ({}, 12, None), ({}, 95, None), ({}, 95.1, "grid depth"), ({"dries": True}, -2, None), ({}, None, None)])
def test_what_the_check_of_a_record_finds(checked, change, depth_ft, problem):
    """Too shallow: under half the pilot's least less 3 ft (12); too deep: over twice its most and 15 ft (95)."""
    found = checked({**GOOD, **change}, depth_ft)["problems"]
    assert (found == []) if problem is None else (len(found) == 1 and problem in found[0])


def test_open_water_to_the_first_land(monkeypatch):
    """A straight shore 2 nm north; an island 6 nm east, charted only on the coastal scale."""
    c = math.cos(math.radians(48))

    def land(svc, suffix, env, *a, **k):
        def ring(w, s, e, n):
            return {"geometry": {"rings": [[[-123 + x / 60 / c, 48 + y / 60] for x, y in ((w, s), (w, n), (e, n), (e, s), (w, s))]]}}
        return [ring(-30, 2, 30, 3)] if svc == "enc_harbour" else [ring(6, -1, 8, 1)]
    monkeypatch.setattr(an, "_enc_query", land)
    monkeypatch.setattr(an, "_chs_fetch_nm", lambda la, lo: None)
    f = an.fetch_nm(48.0, -123.0)
    assert f[0] == 2.0 and f[2] == round(2 * math.sqrt(2), 2) and f[4] == 6.0 and f[8] == an.FETCH_MAX_NM and f[12] == an.FETCH_MAX_NM
    monkeypatch.setattr(an, "_chs_fetch_nm", lambda la, lo: [5.0] * 16)
    f = an.fetch_nm(48.0, -123.0)
    assert (f[0], f[4], f[8]) == (2.0, 5.0, 5.0)                         # the nearer of the two countries' land


def test_no_chart_no_fetch(monkeypatch):
    monkeypatch.setattr(an, "_enc_query", lambda *a, **k: [])
    monkeypatch.setattr(an, "_chs_fetch_nm", lambda la, lo: None)
    assert an.fetch_nm(48.0, -123.0) == [None] * 16
    assert an.rate_hour(rec(exposed_to=[], sheltered_from=[], fair_from=[], fetch_nm=[None] * 16), 12, 90)[0] == "acceptable"
