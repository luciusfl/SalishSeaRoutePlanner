"""The marinas: what the pilot and a marina's own site say, the record made of it, and which are listed."""
from datetime import date, datetime, timedelta, timezone

import pytest

from tools import crawler, marinas, route, water
from tools.common import destination
from tools.units import metres_from_nm

NOON = datetime(2027, 6, 21, 19, tzinfo=timezone.utc)


# ---------------------------------------------------------------- depths: the least that is stated

@pytest.mark.parametrize("text, feet, where", [
    ("dredged to 12 feet", 12.0, "depth"),
    ("The marina has depths of 6 to 12 feet.", 6.0, "depth"),
    ("Depths of 8 to 10 feet are reported alongside the floats.", 8.0, "alongside"),
    ("with wharfside depths from 1 to 5 m and a channel", 3.3, "depth"),       # Port Renfrew
    ("have depths of 4.6 to 8.2 m alongside", 15.1, "alongside"),               # Maple Bay
    ("depths 2–3 m alongside", 6.6, "alongside"),
    ("DEPTHS OF 3 M", 9.8, "depth"),                                            # a capital M was read as feet
    ("between 7 and 11 feet in the entrance", 7.0, "in the entrance"),
    ("12 to 8 feet alongside", 8.0, "alongside"),
    ("20 feet at the fuel dock and 8 feet alongside", 8.0, "alongside"),
    ("an entrance 60 feet wide with a depth of 9 feet", 9.0, "depth"),
])
def test_the_pilots_depth_is_the_shallow_end_of_its_range(text, feet, where):
    assert marinas.pilot_facts(text)["depths"] == [{"ft": feet, "where": where}]


@pytest.mark.parametrize("text", ["a fixed bridge with a clearance of 12 feet in the channel", "a width of 60 feet in the entrance",
                                  "floats 300 feet long in the basin", "open year round"])
def test_what_is_no_depth_in_the_pilot(text):
    assert "depths" not in marinas.pilot_facts(text)


@pytest.mark.parametrize("text, feet", [
    ("Maple Bay Marina is a full-service marina located in the south end of Maple Bay. Public docks in the west part of the bay have depths "
     "of 4.6 to 8.2 m alongside.", None),                                                     # PAC 201 chapter 6 paragraph 687
    ("Fir Cove Marina is in the south end. The public wharf has a depth of 20 feet alongside. The marina has 9 feet alongside.", 9.0),
    ("Courtenay Slough Marina is a public wharf located in the basin. There are several small wharves with depths alongside up to 1.8 m at river LW.", 5.9)])
def test_the_public_docks_depth_is_not_the_marinas(text, feet):
    assert [d["ft"] for d in marinas.pilot_facts(text).get("depths", [])] == ([feet] if feet else [])


def site(*texts, **k):
    return marinas.site_facts([{"url": f"https://x.example/{i}", "text": t} for i, t in enumerate(texts)], **k)


@pytest.mark.parametrize("text, feet, kind", [
    ("Maximum draft 6 to 8 feet", 6.0, "max_draft"), ("Minimum depth 8-10 ft", 8.0, "depth"), ("Depth at low tide: 7.5 ft", 7.5, "depth"),
    ("8 ft at MLLW", 8.0, "depth"), ("7 to 9 ft at MLLW", 7.0, "depth"), ("Max draft is 12'", 12.0, "max_draft"),
    ("Minimum depth 3 m", 9.8, "depth"), ("Slips 30-60 ft, draft 8 ft", 8.0, "max_draft")])
def test_a_sites_depth(text, feet, kind):
    f = site(text)
    assert (round(f["depth_ft"], 1), f["depth_kind"]) == (feet, kind)


def test_the_least_depth_of_all_pages_counts():
    assert site("Minimum depth 12 ft", "Minimum depth 9 ft")["depth_ft"] == 9


@pytest.mark.parametrize("text", ["Draft your letter in 2 minutes", "Max draft 1 ft", "Max draft 200 ft"])
def test_a_depth_that_cannot_be_is_left_out(text):
    assert "depth_ft" not in site(text)


# ---------------------------------------------------------------- the other facts

def test_what_the_pilot_says():
    f = marinas.pilot_facts("Gasoline, diesel fuel, water and a pump-out station are available. The marina monitors VHF-FM channels 16 and 66A; telephone 360-555-0142.")
    assert f == {"phone": ["360-555-0142"], "vhf": ["16", "66A"], "gasoline": True, "diesel": True, "pumpout": True}


def test_a_marina_that_keeps_no_radio_watch():
    assert marinas.pilot_facts("VHF-FM is not monitored.")["vhf_none"]


@pytest.mark.parametrize("text, channel", [("Hail us on VHF channel 66A", "66A"), ("VHF Ch. 16, working channel VHF 68", "68"), ("Radio: channel 16", "16")])
def test_the_working_channel_comes_before_16(text, channel):
    assert site(text)["vhf"] == channel


@pytest.mark.parametrize("text", ["VHF channel 45", "VHF channel 99", "channel 5 news"])
def test_no_such_marine_channel(text):
    assert "vhf" not in site(text)


@pytest.mark.parametrize("text, gasoline, diesel", [
    ("Our fuel dock sells gasoline and diesel", True, True), ("Diesel heating systems repaired", None, None),
    ("Gas grills at the picnic area", None, None), ("No fuel at this marina", False, False), ("Ethanol-free, $5.10 per gallon", True, None)])
def test_the_fuel_it_sells(text, gasoline, diesel):
    f = site(text)
    assert (f.get("gasoline"), f.get("diesel")) == (gasoline, diesel)


def test_the_marina_office_before_the_restaurant():
    f = site("Restaurant 360-555-0101\nMoorage office 360-555-0102\nFax 360-555-0103")
    assert f["phone"] == "360-555-0102" and f["evidence"]["phone"][0]["text"].startswith("Moorage office")


# ---------------------------------------------------------------- the right paragraph

def test_the_part_of_a_paragraph_about_one_marina():
    text = ("Several facilities are in the bay. Fir Cove Marina (250-555-0111) has depths of 3 m alongside. Fuel is sold. "
            "Gull Point Marina (250-555-0122) has depths of 1 m alongside.")
    strength, part = marinas._excerpt(text, "Fir Cove Marina")
    assert strength == "strong" and "Fuel is sold" in part and "Gull" not in part


def test_a_marina_only_used_to_say_where_something_is():
    assert marinas._excerpt("A wreck lies close north of Fir Cove Marina.", "Fir Cove Marina")[0] == "weak"
    assert marinas._excerpt("Nothing here.", "Fir Cove Marina") is None


@pytest.mark.parametrize("osm, pilot, same", [("Silva Bay Marina", "Silva Bay Resort & Marina", True), ("Silva Bay Marina", "Silva Bay Shipyard", False),
                                              ("Port Sidney Marina", "Van Isle Marina", False)])
def test_one_marina_under_two_names(osm, pilot, same):
    assert marinas._same_name(osm, pilot) is same


# ---------------------------------------------------------------- the record

def candidate(tags=None, pilot=None, **k):
    return {"osm": "way/1", "name": "Fir Cove Marina", "lat": 47.6, "lon": -122.4, "tags": tags or {}, "fuel_near": [], "dump_near": [],
            "pilot": [{"chapter": "cp10-7", "para": 9, "page": 1, "match": "strong", "quote": p, "facts": marinas.pilot_facts(p)} for p in pilot or []], **k}


def test_the_least_of_several_pilot_depths_is_kept():
    r = marinas.make_record(candidate(pilot=["Depths of 12 feet alongside.", "Depths of 7 to 9 feet alongside. 10 feet in the entrance channel."]), crawl=False)
    assert r["depth_alongside_ft"] == 7 and r["depth_entrance_ft"] == 10 and r["datum"] == "MLLW"
    assert marinas.can_enter(r, 6, 4)[0] is False


def test_a_canadian_marinas_depths_are_above_chart_datum():
    assert marinas.make_record(candidate(lat=48.9, lon=-123.6), crawl=False)["datum"] == "chart datum (LLWLT)"


def test_a_value_set_by_hand_wins():
    old = {"manual": {"vhf": "78A", "depth_entrance_ft": 5}}
    r = marinas.make_record(candidate({"vhf": "66A"}, ["Depth 12 feet in the entrance."]), old, crawl=False)
    assert (r["vhf"], r["depth_entrance_ft"], r["manual"]) == ("78A", 5, old["manual"])
    assert {e["source"] for e in r["evidence"] if e["field"] in old["manual"]} == {"manual"}


def test_the_marinas_own_site_before_the_pilot_before_osm(monkeypatch):
    monkeypatch.setattr(marinas, "_read_site", lambda s, n: ([{"url": s, "text": "VHF channel 66A"}], False))
    r = marinas.make_record(candidate({"website": "https://fir.example/", "vhf": "9", "phone": "360-555-0109"},
                                      ["VHF-FM channel 78A. Telephone 360-555-0142."]), today=date(2027, 1, 1))
    assert (r["vhf"], r["phone"], r["web_checked"]) == ("66A", "360-555-0142", "2027-01-01")


@pytest.mark.parametrize("days, read", [(365, False), (366, True)])
def test_a_site_is_read_again_after_a_year(monkeypatch, days, read):
    asked = []
    monkeypatch.setattr(marinas, "_read_site", lambda s, n: (asked.append(s), ([{"url": s, "text": "VHF channel 68"}], False))[1])
    old = {"web_checked": "2026-01-01", "website": "https://fir.example/", "_site": {"vhf": "66A", "evidence": {}}}
    r = marinas.make_record(candidate({"website": "https://fir.example/"}), old, today=date(2026, 1, 1) + timedelta(days=days))
    assert bool(asked) is read and r["vhf"] == ("68" if read else "66A")


def test_a_dead_site_does_not_stop_the_build(monkeypatch):
    def dead(s, n):
        raise OSError("no such host")
    monkeypatch.setattr(marinas, "_read_site", dead)
    r = marinas.make_record(candidate({"website": "https://fir.example/"}, ["Depth 12 feet in the entrance."]))
    assert r["web_error"] == "no such host" and r["depth_entrance_ft"] == 12 and "web_checked" not in r


def test_draft_limit_in_osm_is_in_metres_unless_it_says_feet():
    assert marinas._osm_facts(candidate({"maxdraft": "3"}))["max_draft_ft"] == pytest.approx(9.84, abs=0.01)
    assert marinas._osm_facts(candidate({"maxdraft": "8 ft"}))["max_draft_ft"] == 8


def test_an_aggregators_page_is_not_the_marinas_own(monkeypatch):
    monkeypatch.setattr(crawler, "is_aggregator", lambda u: "listing" in u)
    assert marinas.own_website({"website": "https://listing.example/fir", "contact:website": "https://fir.example/"}) == "https://fir.example/"


@pytest.mark.parametrize("lat, lon, inside", [(47.6, -122.4, True), (50.0, -124.8, True), (47.9, -124.6, False), (48.85, -125.1, False), (45.6, -122.7, False)])
def test_marinas_of_the_salish_sea_only(lat, lon, inside):
    assert marinas.in_salish_sea(lat, lon) is inside


# ---------------------------------------------------------------- listed in a plan

START, END = (47.60, -122.45), (47.80, -122.45)


def at(name, point, bearing=90, nm=0.2, **k):
    la, lo = destination(*point, bearing, metres_from_nm(nm))
    return {"id": name.lower().replace(" ", "-"), "name": name, "lat": la, "lon": lo, "depth_entrance_ft": 20, **k}


@pytest.fixture
def listed(monkeypatch):
    """listed(record, ...): the marinas for a passage straight north, 0.1 nm a step, open water everywhere."""
    def to_track(la, lo, pts, limit):
        d, i = min((marinas.distance_m(la, lo, *p), i) for i, p in enumerate(pts))
        return (d, i) if d <= limit else None
    monkeypatch.setattr(water, "to_track", to_track)
    monkeypatch.setattr(water, "is_land", lambda la, lo: lo < -122.4501)         # land to the west
    track = [(47.60 + i / 600, -122.45, NOON + timedelta(minutes=i)) for i in range(121)]

    def run(*records, **k):
        monkeypatch.setattr(marinas, "load", lambda: {"marinas": list(records), "built": "2027-01-01"})
        return marinas.along_route(START, END, track, 6, 4, **k)
    return run


def names(rows):
    return [r["name"] for r in rows]


def test_departure_destination_and_those_between_in_passage_order(listed):
    mid = [(47.60 + i / 60, -122.45) for i in range(13)]
    out = listed(at("Late", mid[8], nm=1), at("End", END), at("Early", mid[3], nm=2.9), at("Start", START), at("Far", mid[6], nm=3.1))
    assert (out["departure"]["name"], out["destination"]["name"], names(out["along"])) == ("Start", "End", ["Early", "Late"])
    assert out["along"][0]["abeam"] == (NOON + timedelta(minutes=30)).isoformat() and out["along"][0]["off_nm"] == 2.9


@pytest.mark.parametrize("nm, found", [(0.95, True), (1.05, False)])
def test_a_destination_marina_lies_within_a_mile(listed, nm, found):
    assert bool(listed(at("End", END, bearing=0, nm=nm))["destination"]) is found


def test_the_next_marina_when_the_nearest_is_too_shallow(listed):
    out = listed(at("Shallow", END, nm=0.1, depth_entrance_ft=9.9), at("Deep", END, nm=0.5, depth_entrance_ft=10))
    assert out["destination"]["name"] == "Deep" and names(out["skipped"]) == ["Shallow"] and out["along"] == []


def test_too_shallow_along_the_way_is_left_out_and_unknown_is_listed(listed):
    mid = (47.70, -122.45)
    unknown = at("Unknown", mid, nm=1)
    del unknown["depth_entrance_ft"]
    out = listed(at("Shallow", mid, max_draft_ft=5), unknown)
    assert names(out["along"]) == ["Unknown"] and out["along"][0]["depth_ok"] is None and names(out["skipped"]) == ["Shallow"]


@pytest.mark.parametrize("change", [{"name": "Fir Cove Yacht Club"}, {"no_visitors": "permanent moorage"},
                                    {"pilot": [{"quote": "The marina has permanent moorage only."}]}])
def test_marinas_that_take_no_visitors_are_not_listed(listed, change):
    assert listed({**at("Fir", (47.70, -122.45)), **change})["along"] == []


def test_a_marina_mapped_twice_is_listed_once_with_its_facts(listed):
    a = at("Fir", (47.70, -122.45))
    row, = listed(a, {**a, "id": "two", "phone": "360-555-0142"})["along"]
    assert row["phone"] == "360-555-0142"


def test_the_destinations_radio_label_lies_on_the_land_side(listed):
    d = listed(at("End", END, nm=0.0, vhf="66A"))
    assert d["label"]["text"] == "VHF 66A" and 180 < d["label"]["bearing"] < 360


@pytest.mark.parametrize("row, depth, fuel", [
    ({"depth_ft": None}, "not known: call ahead", "not known"), ({"depth_ft": 8.0, "datum": "MLLW"}, "8 ft at MLLW", "not known"),
    ({"depth_ft": 8.0, "datum": "chart datum (LLWLT)", "max_draft_ft": 7}, "8 ft at chart datum, max draft 7 ft", "not known"),
    ({"no_fuel": True}, "not known: call ahead", "none"), ({"fuel": ["diesel"]}, "not known: call ahead", "diesel")])
def test_what_the_plan_says_of_a_marina(row, depth, fuel):
    c = route.marina_cells({"name": "Fir", "link": "", "role": "destination", "fuel": [], **row})
    assert (c["depth"], c["fuel"], c["where"]) == (depth, fuel, "Destination")


@pytest.mark.parametrize("days, said", [(365, False), (366, True)])
def test_old_marina_details_are_told(days, said):
    assert bool(route.marina_note({"built": (date.today() - timedelta(days=days)).isoformat()})) is said
