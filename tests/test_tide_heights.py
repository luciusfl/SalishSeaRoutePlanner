"""Tide heights, low waters and reference levels from the stations' answers, and what a plan says of them."""
import math
from datetime import UTC, datetime, timedelta

import pytest

from tools import currents, route, stationmap, tides, water
from tools.common import LOCAL_TZ, distance_m
from tools.units import feet_from_metres

T0 = datetime(2027, 3, 1, tzinfo=UTC)
HERE = (48.0, -123.0)


def h(hours):
    return T0 + timedelta(hours=hours)


def wave(t, mean=5.0, half=6.0):
    """A tide of 12 h: high water at 00:00 and 12:00 UTC, low at 06:00 and 18:00."""
    return mean + half * math.cos(math.pi * ((t - T0) / timedelta(hours=6)))


@pytest.fixture
def sea(monkeypatch):
    """sea(station, ...): the tide stations, in order of distance by water unless a station says
    by_water=False. NOAA's and CHS's servers answer from wave(); asked: what NOAA's was asked."""
    asked = []

    def use(*stations):
        listed = [{"id": s["id"], "name": s["id"].title(), "lat": HERE[0] + s.get("off", 0.01 * (i + 1)), "lng": HERE[1],
                   "agency": s.get("agency", "NOAA"), "harmonic": s.get("harmonic", True)} for i, s in enumerate(stations)]
        by = {s["id"]: s for s in stations}

        def noaa(url, params, what):
            asked.append(params)
            s = by[params["station"]]
            if s.get("fails"):
                raise s["fails"]
            t0 = datetime.strptime(params["begin_date"], "%Y%m%d %H:%M").replace(tzinfo=UTC)
            t1 = t0 + timedelta(hours=int(params["range"]))
            if params["interval"] == "hilo":
                k0 = math.ceil((t0 - T0) / timedelta(hours=6))
                ts = [t for t in (h(6 * (k0 + k)) for k in range(12)) if t <= t1]
            else:
                ts = [t0 + timedelta(minutes=6 * k) for k in range(int((t1 - t0) / timedelta(minutes=6)) + 1)]
            return {"predictions": [{"t": t.strftime("%Y-%m-%d %H:%M"), "v": str(s.get("height", wave)(t))} for t in ts]}

        def chs(url, params):
            s = by[url.split("/")[-2]]
            if s.get("fails"):
                raise s["fails"]
            if s.get("empty"):
                return []
            t0, t1 = (datetime.fromisoformat(params[k].replace("Z", "+00:00")) for k in ("from", "to"))
            return [{"eventDate": (t0 + timedelta(minutes=15 * k)).strftime("%Y-%m-%dT%H:%M:%SZ"), "value": round(s.get("height", wave)(t0 + timedelta(minutes=15 * k)), 3)}
                    for k in range(int((t1 - t0) / timedelta(minutes=15)) + 1)]
        monkeypatch.setattr(tides.COOPS, "predictions", noaa, raising=False)
        monkeypatch.setattr(tides, "prediction_json", chs)
        monkeypatch.setattr(tides, "tide_stations", lambda: listed)
        for name, empty in (("_series", {}), ("_hilo", {}), ("_chs_blocks", {}), ("_failed", set()), ("_empty", set()), ("_noaa_list", []),
                            ("_publishes_kept", {})):
            monkeypatch.setattr(tides, name, empty)

        def nearest(items, la, lo, limit, ok=None, kind=None):
            found = [(distance_m(la, lo, s["lat"], s["lng"]), i, s) for i, s in enumerate(items)
                     if by[s["id"]].get("by_water", True) and (ok is None or ok(s))]
            d, _, s = min(found, default=(math.inf, 0, None))
            return (d, s, d) if d <= limit else None
        monkeypatch.setattr(water, "nearest", nearest)
        monkeypatch.setattr(stationmap, "kind_of", lambda *a: None)
        return asked
    return use


@pytest.fixture
def missing(monkeypatch):
    said = []
    monkeypatch.setattr(tides, "data_missing", lambda what, url: said.append(what))
    return said


# ---------------------------------------------------------------- heights

@pytest.mark.parametrize("hour", [0, 0.05, 6, 11.9, 12.1, 18, 23.95])
@pytest.mark.parametrize("harmonic", [True, False])
def test_the_height_at_every_hour_of_the_day(sea, harmonic, hour):
    sea({"id": "port", "harmonic": harmonic})
    t = tides.tide_at(*HERE, h(hour))
    assert t.height_ft == pytest.approx(wave(h(hour)), abs=0.02) and t.datum == "MLLW"
    assert ("interpolated" in t.station) is not harmonic


def test_noaa_is_asked_for_feet_above_mllw_in_utc(sea):
    asked = sea({"id": "port"})
    tides.tide_at(*HERE, h(3).astimezone(LOCAL_TZ))
    assert {(p["datum"], p["units"], p["time_zone"]) for p in asked} == {("MLLW", "english", "gmt")}


def test_a_canadian_height_in_feet_above_chart_datum(sea):
    sea({"id": "sidney", "agency": "CHS", "height": lambda t: 3.0})
    t = tides.tide_at(*HERE, h(3))
    assert t.height_ft == pytest.approx(feet_from_metres(3)) and t.datum == "chart datum (LLWLT)" and t.station.startswith("CHS Sidney (")


@pytest.mark.parametrize("minutes", [-31, -1, 0, 1, 31])
def test_a_canadian_height_where_two_requests_meet(sea, minutes):
    sea({"id": "sidney", "agency": "CHS", "height": lambda t: wave(t, 2, 1)})
    edge = currents._BLOCK_EPOCH + timedelta(days=currents.BLOCK_DAYS * (currents._block(T0) + 1))
    t = edge + timedelta(minutes=minutes)
    assert tides.tide_at(*HERE, t).height_ft == pytest.approx(feet_from_metres(wave(t, 2, 1)), abs=0.03)


def test_a_far_station_is_named_as_in_a_straight_line(sea):
    sea({"id": "port", "off": 0.5})                              # 30 nm: none within 20 km by water
    assert "straight line, none by water within 20 km" in tides.tide_at(*HERE, h(3)).station


@pytest.mark.parametrize("agency, what", [("NOAA", "NOAA"), ("CHS", "CHS")])
def test_a_station_whose_server_is_down_is_told_and_passed_over(sea, missing, agency, what):
    sea({"id": "port", "agency": agency, "fails": TimeoutError("too slow")}, {"id": "next", "height": lambda t: 2.0})
    assert tides.tide_at(*HERE, h(3)).height_ft == 2.0
    assert [what in m for m in missing] == [True]
    tides.tide_at(*HERE, h(4))                                    # not asked again in this run
    assert len(missing) == 1


# ---------------------------------------------------------------- low waters

def lows(found):
    return [(s["station"], [(round((t - T0) / timedelta(hours=1), 2), round(ft, 1)) for t, ft in s["lows"]]) for s in found]


@pytest.mark.parametrize("agency", ["NOAA", "CHS"])
def test_every_low_water_of_a_trip_of_days(sea, agency):
    sea({"id": "port", "agency": agency, "height": (lambda t: wave(t, 2, 1)) if agency == "CHS" else wave})
    least = round(feet_from_metres(1), 1) if agency == "CHS" else -1.0
    assert lows(tides.low_waters([HERE], h(0), h(96))) == [("Port", [(6.0 + 12 * k, least) for k in range(8)])]


@pytest.mark.parametrize("start, end, found", [(6, 7, [6.0]), (6.1, 18, []), (6.1, 18.1, [18.0])])
def test_a_low_right_at_the_start_or_end(sea, start, end, found):
    sea({"id": "port"})
    (_, got), = lows(tides.low_waters([HERE], h(start), h(end)))
    assert [t for t, _ in got] == found


def test_each_station_once_however_many_points(sea):
    sea({"id": "port"})
    assert len(tides.low_waters([HERE, HERE, (48.001, -123.0)], h(0), h(12))) == 1


def test_where_no_station_is_reached_by_water(sea):
    sea({"id": "port", "by_water": False})
    assert tides.low_waters([HERE], h(0), h(12)) == []
    assert lows(tides.low_waters([HERE], h(0), h(12), straight=True)) == [("Port", [(6.0, -1.0)])]


def test_another_stations_low_does_not_pass_for_a_failed_ones(sea, missing):
    sea({"id": "port", "fails": TimeoutError("too slow")}, {"id": "next", "by_water": False})
    assert tides.low_waters([HERE], h(0), h(12), straight=True) == []


def test_a_failed_station_is_not_asked_again(sea, missing):
    asked = sea({"id": "port", "fails": TimeoutError("too slow")})
    assert [tides.low_waters([HERE], h(0), h(12)) for _ in range(3)] == [[], [], []]
    assert len(asked) == 1


# ---------------------------------------------------------------- reference levels

def test_levels_from_the_nearest_station_that_publishes_them(sea, monkeypatch):
    sea({"id": "near"}, {"id": "next"})
    levels = {"near": {"MLLW": 4.0}, "next": {"MLLW": 4.0, "MHW": 12.5, "NAVD88": 6.0}}
    monkeypatch.setattr(tides, "_datum_values", levels.get)
    d = tides.datums(*HERE, need=("MHW", "MLLW"))
    assert d["MHW"] == 8.5 and d["station"] == "Next (next)"        # above MLLW, not above the station's own zero
    assert tides.bridge_datum(*HERE, "MHW") == d


@pytest.mark.parametrize("off, found", [(0.08, True), (0.1, False)])      # 8.9 and 11.1 km
def test_levels_in_a_straight_line_only_from_nearby(sea, monkeypatch, off, found):
    sea({"id": "near", "off": off, "by_water": False})
    monkeypatch.setattr(tides, "_datum_values", lambda sid: {"MLLW": 0.0, "MHW": 8.0})
    if found:
        assert "in a straight line" in tides.datums(*HERE, need=("MHW", "MLLW"))["station"]
    else:
        with pytest.raises(LookupError):
            tides.datums(*HERE, need=("MHW", "MLLW"))


def test_a_canadian_bridges_level_in_feet_above_chart_datum(sea, monkeypatch):
    sea({"id": "us"}, {"id": "small", "agency": "CHS"}, {"id": "big", "agency": "CHS"})
    monkeypatch.setattr(tides, "_chs_heights", {"small": {"MWL": 2.0}, "big": {"HHWLT": 5.0}}.get)
    d = tides.bridge_datum(*HERE, "HHWLT")
    assert d["HHWLT"] == pytest.approx(16.4) and d["station"] == "Big"


@pytest.mark.parametrize("off, found", [(0.17, True), (0.19, False)])     # 18.9 and 21.1 km
def test_a_canadian_level_in_a_straight_line(sea, monkeypatch, off, found):
    sea({"id": "near", "agency": "CHS", "off": off, "by_water": False})
    monkeypatch.setattr(tides, "_chs_heights", lambda sid: {"HHWLT": 5.0})
    if found:
        assert tides.chs_datums(*HERE)["station"] == "Near, in a straight line"
    else:
        with pytest.raises(LookupError):
            tides.chs_datums(*HERE)


# ---------------------------------------------------------------- the night's lowest tide

def night(arrive, until=None):
    low = route.overnight_low_tide({"lat": HERE[0], "lon": HERE[1], "arrive": arrive.isoformat()}, until)
    return low and (round((datetime.fromisoformat(low["time"]) - T0) / timedelta(hours=1), 2), low["ft"])


def test_the_lowest_water_of_the_night(sea):
    sea({"id": "port", "height": lambda t: wave(t) - (2 if t > h(12) else 0)})      # the second low is the lower
    assert night(h(3), h(20)) == (18.0, -3.0)


@pytest.mark.parametrize("arrive, leave, lowest", [(5, 5.5, 5.5), (6.5, 7, 6.5)])
def test_the_tide_still_falling_at_either_end_counts(sea, arrive, leave, lowest):
    sea({"id": "port"})
    at, ft = night(h(arrive), h(leave))
    assert at == lowest and ft == round(wave(h(lowest)), 1)


def test_the_night_ends_at_ten_the_next_morning(sea, monkeypatch):
    sea({"id": "port"})
    asked = []
    real = tides.low_waters
    monkeypatch.setattr(tides, "low_waters", lambda p, a, b, **k: (asked.append(b), real(p, a, b, **k))[1])
    night(datetime(2027, 3, 1, 15, tzinfo=LOCAL_TZ))
    assert asked == [datetime(2027, 3, 2, 10, tzinfo=LOCAL_TZ)]


def test_an_unknown_tide_is_never_told_as_none(sea, missing):
    sea({"id": "port", "fails": TimeoutError("too slow")}, {"id": "next", "height": lambda t: 9.0})
    x = {"lat": HERE[0], "lon": HERE[1], "arrive": h(3).isoformat()}
    assert route.overnight_low_tide(x) is None and route.overnight_minus_tide(x) == {"unknown": True}


def test_only_a_tide_below_the_datum_is_a_minus_tide(sea):
    x = {"lat": HERE[0], "lon": HERE[1], "arrive": h(3).isoformat()}
    sea({"id": "port", "height": lambda t: wave(t, 6.1)})
    assert route.overnight_minus_tide(x) is None
    sea({"id": "port", "height": lambda t: wave(t, 5.9)})
    assert route.overnight_minus_tide(x)["ft"] == -0.1


# ---------------------------------------------------------------- the plan's note

@pytest.mark.parametrize("least, said", [(-1.0, None), (-1.1, "Minus tides of up to -1.1 ft below MLLW expected on this route.")])
def test_the_note_on_minus_tides(sea, least, said):
    sea({"id": "port", "height": lambda t: wave(t, 6 + least)})
    a, b = route.Waypoint(*HERE, "A"), route.Waypoint(48.01, -123.0, "B")
    leg = route.Leg(a, b, 0.0, 0.6, steps=[route.Step(*HERE, h(20), 0.3, dt_h=1)])
    assert route.minus_tide_note([a, b], [leg], h(20)) == said
