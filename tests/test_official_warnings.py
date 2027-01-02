"""The official US warnings in the plan: which NWS alerts of the marine zones concern the passage, by zone and time."""
import json
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from tools import common, route

T0 = datetime(2027, 1, 2, 17, tzinfo=UTC)       # Saturday 09:00 PST
SOUND, ADMIRALTY, JDF = "PZZ135", "PZZ134", "PZZ132"


def h(x):
    return T0 + timedelta(hours=x)


def alert(event="Small Craft Advisory", start=0, end=10, zones=(SOUND,), description="* WHAT...Southwest winds 15 to 25 kt.\n\n* WHERE...Here.", **more):
    iso = lambda x: None if x is None else h(x).isoformat()
    return {"properties": {"status": "Actual", "messageType": "Alert", "event": event, "onset": iso(start), "ends": iso(end), "description": description,
                           "affectedZones": [f"https://api.weather.gov/zones/forecast/{z}" for z in zones], **more}}


@pytest.fixture
def nws(monkeypatch):
    """nws(alert, ...): what the server answers. The passage: Puget Sound 0 to 4 h, Admiralty Inlet 4 to 6 h."""
    def use(*features, error=None):
        def ask(url, params=None):
            assert set(params["zone"].split(",")) == set(route.NWS_ZONES)
            if error:
                raise error
            return {"features": list(features)}
        monkeypatch.setattr(common, "forecast_json", ask)
        monkeypatch.setattr(route, "_NWS_ALERTS", None)
        monkeypatch.setattr(route, "zone_spans", lambda legs: {SOUND: (h(0), h(4)), ADMIRALTY: (h(4), h(6))})
        from tools import ecmarine
        monkeypatch.setattr(ecmarine, "areas_on", lambda pts: [])
        return route.nws_advisories(LEGS)[0]
    return use


LEGS = [route.Leg(route.Waypoint(47.7, -122.45, "A"), route.Waypoint(48.1, -122.7, "B"), 330, 6,
                  steps=[route.Step(47.7, -122.45, h(i), 1, dt_h=1) for i in range(6)])]


# ================================================================ the answer read

def test_an_advisory_as_issued(nws):
    assert nws(alert()) == ["NWS Small Craft Advisory, Puget Sound and Hood Canal (PZZ135), Sat 09:00 to Sat 19:00: Southwest winds 15 to 25 kt."]


@pytest.mark.parametrize("change", [{"status": "Test"}, {"messageType": "Cancel"}])
def test_tests_and_cancelled_ones_do_not_count(nws, change):
    assert nws(alert(**change)) == []


def test_an_alert_without_a_name_does_not_lose_the_others(nws):
    """It ended the reading of them all: only a note to look for oneself was left."""
    got = nws(alert(event=None), alert("Gale Warning"))
    assert len(got) == 2 and got[0].startswith("NWS Marine warning,") and got[1].startswith("NWS Gale Warning,")


def test_no_time_given(nws):
    assert "until Sat 19:00" in nws(alert(start=None))[0] and "from Sat 09:00, until further notice" in nws(alert(end=None))[0]
    assert ", in effect: " in nws(alert(start=None, end=None))[0] and ", in effect: " in nws(alert(onset="soon", ends="later"))[0]


def test_one_text_for_two_events(nws):
    text = "* WHAT...For the Small Craft Advisory, southeast winds 15 to 25 kt. For the Gale Warning, southeast winds 25 to 35 kt.\n* WHERE...x"
    a, b = nws(alert(description=text), alert("Gale Warning", description=text))
    assert a.endswith(": Southeast winds 15 to 25 kt.") and b.endswith(": Southeast winds 25 to 35 kt.")


def test_without_its_what_line_the_headline(nws):
    assert nws(alert(description="Windy.", headline="Advisory until 7 PM"))[0].endswith(": Advisory until 7 PM.")


def test_asked_once_a_run(nws, monkeypatch):
    nws(alert())
    monkeypatch.setattr(common, "forecast_json", lambda *a: pytest.fail("asked twice"))
    assert len(route.nws_alerts()) == 1


# ================================================================ in the zone while she is there

@pytest.mark.parametrize("zones, start, end, met", [
    ((SOUND,), -5, 0.1, True), ((SOUND,), -5, 0, False), ((SOUND,), 3.9, 9, True), ((SOUND,), 4, 9, False),
    ((ADMIRALTY,), 0, 4, False), ((ADMIRALTY,), 0, 4.1, True), ((ADMIRALTY,), 6, 9, False), ((JDF,), 0, 9, False), ((SOUND,), None, None, True)])
def test_in_force_while_the_boat_is_in_its_zone(nws, zones, start, end, met):
    assert bool(nws(alert(zones=zones, start=start, end=end))) is met


def test_one_warning_for_the_zones_that_share_it(nws):
    [w] = nws(alert(zones=(SOUND,)), alert(zones=(ADMIRALTY,)))
    assert "Puget Sound and Hood Canal (PZZ135), Admiralty Inlet (PZZ134)" in w
    assert len(nws(alert(zones=(SOUND,)), alert(zones=(ADMIRALTY,), end=11))) == 2


# ================================================================ a gale at another time of the day

@pytest.mark.parametrize("event, start, end, said", [
    ("Gale Warning", -8, -1, "It ends before you get there (about Sat 09:00)"), ("Gale Warning", 5, 9, "It begins after you have passed there (about Sat 13:00)"),
    ("Storm Warning", 5, 9, "It begins after"), ("Hurricane Force Wind Warning", 5, 9, "It begins after"),
    ("Gale Warning", -20, -9, None),              # over before the departure day began (00:00, 9 h before)
    ("Gale Warning", 6, 9, None),                 # from the arrival on
    ("Gale Watch", 5, 9, None), ("Small Craft Advisory", 5, 9, None), ("Severe Thunderstorm Warning", 5, 9, None)])
def test_a_gale_before_or_after_she_is_there(nws, event, start, end, said):
    got = nws(alert(event, start=start, end=end))
    assert (len(got) == 1 and said in got[0]) if said else got == []


@pytest.mark.parametrize("event, start, gale", [("Gale Warning", 0, True), ("Storm Warning", 0, True), ("Hurricane Force Wind Warning", 0, True),
                                                ("Gale Watch", 0, False), ("Small Craft Advisory", 0, False), ("Gale Warning", 5, False)])
def test_what_weighs_on_the_departure_as_a_gale(nws, event, start, gale):
    nws(alert(event, start=start))
    assert route.official_gales(LEGS) == ([f"{event}, Puget Sound and Hood Canal"] if gale else [])


# ================================================================ not read

def test_not_read_is_a_note_not_calm(nws, monkeypatch):
    nws(error=OSError("HTTP 503"))
    assert route.nws_advisories(LEGS) == ([], ["NWS marine warnings could not be read (HTTP 503): check the zone forecasts under Marine Weather before leaving."])
    monkeypatch.setattr(route, "zone_spans", lambda legs: (_ for _ in ()).throw(OSError("no outlines")))
    w, [n] = route.nws_advisories(LEGS)
    assert w == [] and "zones not found (no outlines)" in n


# ================================================================ the zones, by the official outlines kept in git

@pytest.fixture
def zones(monkeypatch):
    monkeypatch.setattr(route, "nws_zone_outlines", lambda: json.loads((common.CACHE_DIR / "nws_zones.json").read_text(encoding="utf-8")))
    monkeypatch.setattr(route, "_zone_hits_kept", {})


@pytest.mark.parametrize("name, lat, lon, zone", [
    ("off Shilshole", 47.68, -122.45, "PZZ135"), ("Hood Canal", 47.65, -122.85, "PZZ135"), ("off Marrowstone", 48.07, -122.66, "PZZ134"),
    ("Smith Island", 48.30, -122.90, "PZZ132"), ("off Port Angeles", 48.17, -123.45, "PZZ131"), ("off Neah Bay", 48.40, -124.60, "PZZ130"),
    ("Rosario Strait", 48.55, -122.75, "PZZ133"), ("Turn Point", 48.695, -123.24, "PZZ133")])
def test_the_zone_of_a_place(zones, name, lat, lon, zone):
    assert route.zones_crossed([(lat, lon)]) == [zone]


def test_when_she_is_in_each_zone(zones):
    """North from Shilshole past Point Wilson: each zone from its first step to the end of its last."""
    pts = [(47.70, -122.45), (47.80, -122.45), (48.00, -122.62), (48.10, -122.69), (48.25, -122.85)]
    steps = [route.Step(*p, h(i), 5, dt_h=1) for i, p in enumerate(pts)]
    spans = route.zone_spans([route.Leg(route.Waypoint(*pts[0]), route.Waypoint(*pts[-1]), 0, 25, steps=steps)])
    assert list(spans) == [SOUND, ADMIRALTY, JDF] and spans[SOUND][0] == T0 and spans[JDF] == (h(4), h(5))
    assert spans[SOUND][1] <= spans[ADMIRALTY][0] and spans[ADMIRALTY][1] <= spans[JDF][0]
    assert route.zones_crossed([]) == [] == route.zones_crossed([(49.2, -123.5)])


def test_the_marine_weather_links(zones, monkeypatch):
    got = route.marine_weather(["pzz130 ", "PZZ135"], [route.Leg(None, None, 0, 1, steps=[route.Step(47.68, -122.45, T0, 1)])])
    assert [x["zone"] for x in got] == ["PZZ135", "PZZ130"] and got[0]["name"] == "Puget Sound and Hood Canal" and "mz=pzz135" in got[0]["url"]
    monkeypatch.setattr(route, "zones_crossed", lambda pts: (_ for _ in ()).throw(OSError("down")))
    assert [x["zone"] for x in route.marine_weather(["PZZ130"], LEGS)] == ["PZZ130"]


@pytest.mark.parametrize("down", [False, True])
def test_the_outlines_are_fetched_and_kept(monkeypatch, tmp_path, down):
    monkeypatch.setattr(common, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(common, "record_fetch", lambda *a, **k: None)
    monkeypatch.setattr(common, "stale_used", lambda *a: None)
    monkeypatch.setattr(common, "is_fresh", lambda *a: False)
    ring = [[-122.5, 47.5], [-122.5, 47.50001], [-122.4, 47.5], [-122.4, 47.6], [-122.5, 47.5]]
    if down:
        (tmp_path / "nws_zones.json").write_text('{"old": []}')
        monkeypatch.setattr(common, "http_json", lambda url: (_ for _ in ()).throw(OSError("down")))
        assert route.nws_zone_outlines() == {"old": []}
        (tmp_path / "nws_zones.json").unlink()
        with pytest.raises(OSError):
            route.nws_zone_outlines()
        return
    monkeypatch.setattr(common, "http_json", lambda url: {"geometry": {"type": "Polygon", "coordinates": [ring]}})
    got = route.nws_zone_outlines()
    assert set(got) == set(route.NWS_ZONES) and got[SOUND] == [[ring[0], *ring[2:]]]           # the point 1 m on is dropped
    assert json.loads((tmp_path / "nws_zones.json").read_text()) == got
