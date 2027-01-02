"""A trip of several days: each day's box, the night between, and the PDF and pages put together."""
import json
from datetime import datetime

import pytest

from tools import multiday, route
from tools.common import LOCAL_TZ

START, END = (47.60, -122.45), (47.80, -122.45)


def at(day, hour, minute=0):
    return datetime(2027, 6, day, hour, minute, tzinfo=LOCAL_TZ)


def wp(name, place=END):
    return {"name": name, "lat": place[0], "lon": place[1]}


def plan(depart=at(21, 9), arrive=at(21, 14), via=(), motor=0.0, nm=20.0, **k):
    """A day plan as route.py --json writes it, with what the trip page reads of it."""
    names = [wp("Off Fir Cove Marina", START), *via, wp("In Gull Bay,Somewhere")]
    n = len(names) - 1
    legs = [{"from": a, "to": b, "dist_nm": nm / n, "start": (depart + (arrive - depart) * i / n).isoformat(), "end": (depart + (arrive - depart) * (i + 1) / n).isoformat(),
             "steps": [{"mode": "sail", "dist_nm": (nm - motor) / n}, {"mode": "motor", "dist_nm": motor / n}]}
            for i, (a, b) in enumerate(zip(names, names[1:]))]
    return {"depart": depart.isoformat(), "arrive": arrive.isoformat(), "legs": legs, "gates": [],
            "boat": {"name": "Test", "draft_ft": 6, "air_draft_ft": 65}, **k}


def anchorage(name="Gull Bay", rating="good", place=END, wind="5–12 kn, gusts 18, from S", why="sheltered"):
    return {"name": name, "rating": rating, "lat": place[0], "lon": place[1], "link": "https://x.example/a", "cells": {"wind": wind, "why": why}}


MARINA = {"name": "Gull Marina", "lat": END[0], "lon": END[1], "link": "https://x.example/m"}


@pytest.fixture(autouse=True)
def low(monkeypatch):
    """The night's lowest tide: low["ft"], or not known (None); what was asked is in low["asked"]."""
    got = {"ft": 2.0, "asked": []}

    def lowest(x, until=None):
        got["asked"].append((x, until))
        return None if got["ft"] is None else {"ft": got["ft"], "time": at(22, 3).isoformat(), "station": "GULL BAY"}
    monkeypatch.setattr(route, "overnight_low_tide", lowest)
    return got


# ---------------------------------------------------------------- a day's box

def test_a_days_figures():
    b = multiday.day_box(plan(nm=20, motor=3), 1)
    assert b["title"] == "Day 1 · Mon 21 Jun" and b["times"] == "09:00 → 14:00 PDT" and b["fig"] == "20.0 nm · 5 h 00 min · avg 4.0 kn"
    assert b["sun"].endswith("motors 3.0 nm") and "before it" in b["sun"]


def test_the_days_number_is_the_plans_own():
    assert multiday.day_box(plan(day=3), 1)["title"].startswith("Day 3 ·")


def test_an_arrival_the_next_day_names_it():
    b = multiday.day_box(plan(arrive=at(22, 2)), 1)
    assert b["times"] == "09:00 → 02:00 PDT (Tue)" and "<span class='red'>arrives 4 h 4" in b["sun"]


@pytest.mark.parametrize("arrive, said", [((20, 0), "arrives 1 h"), ((20, 30), "arrives right at sunset"), ((21, 30), "red'>arrives")])
def test_the_arrival_against_sunset(arrive, said):            # sunset 21:11
    assert said in multiday.day_box(plan(arrive=at(21, *arrive)), 1)["sun"]


@pytest.mark.parametrize("boat, motor, said", [("sailboat", 0.05, "all under sail"), ("sailboat", 0.1, "motors 0.1 nm"), ("powerboat", 20, None)])
def test_motoring_is_told_for_a_sailboat(boat, motor, said):
    sun = multiday.day_box(plan(motor=motor, boat={"type": boat}), 1)["sun"]
    assert (said in sun) if said else ("motor" not in sun and "sail" not in sun)


def test_the_route_by_its_passes_and_named_points():
    via = [wp("WP2"), wp("Hale Passage 3"), wp("Off Fox Point"), wp("Hale Passage 4")]
    j = plan(via=via, gates=[{"t": at(21, 9, 30).isoformat(), "name": "Agate Passage"}])
    assert multiday.route_line(j) == "Fir Cove Marina → Agate Passage → Hale Passage → Gull Bay"


@pytest.mark.parametrize("text, red", [("14–24 kn, gusts 38, from S", ["24 kn", "38"]), ("14–20 kn, gusts 20", []), ("up to 34 kn", ["34 kn"]),
                                       ("gusts of 25 kn or more (44 kn)", ["44 kn"]), ("gusts to 21", ["21"]), ("5–9 kn", [])])
def test_wind_over_20_kn_is_red(text, red):
    out = multiday._red_wind(text)
    assert [x.split("</span>")[0] for x in out.split("<span class='red'>")[1:]] == red
    assert out.replace("<span class='red'>", "").replace("</span>", "") == text


@pytest.mark.parametrize("warning, first", [
    ("Gale warning until 18:00. Stay in port.", "Gale warning until 18:00."),
    ("Strong wind in the U.S. Waters. Reef early.", "Strong wind in the U.S. Waters."),
    ("NWS: “Small craft. Hazardous seas.” Check again.", "NWS: “Small craft. Hazardous seas.”"),
    ({"text": "Only 3 ft under the keel"}, "Only 3 ft under the keel")])
def test_a_warning_by_its_first_sentence(warning, first):
    assert multiday.warnings({"warnings": [warning]}) == [first]


def test_every_warning_of_the_day_is_on_the_summary():
    assert len(multiday.day_box(plan(warnings=["One.", "Two.", "Three."]), 1)["warn"]) == 3


# ---------------------------------------------------------------- the night

def night(**k):
    return multiday.night(plan(**k))


def test_the_anchorage_at_the_destination():
    n = night(anchorages={"at_end": [anchorage(), anchorage("Second")]})
    assert "Gull Bay</a> <b>good</b>; sheltered" in n["text"] and "Second" not in n["text"] and n["wind"] == "Wind overnight: 5–12 kn, gusts 18, from S"


@pytest.mark.parametrize("rating, berth", [("great", False), ("acceptable", False), ("not advised", True), ("unusable", True)])
def test_a_berth_when_anchoring_is_not_advised(rating, berth):
    text = night(anchorages={"at_end": [anchorage(rating=rating)]}, marinas={"destination": MARINA})["text"]
    assert ("take a berth" in text) is berth and f"<b>{rating}</b>" in text


def test_a_poor_anchorage_without_a_marina_keeps_its_rating():
    assert "<b>not advised</b>" in night(anchorages={"at_end": [anchorage(rating="not advised")]})["text"]


def test_a_marina_where_there_is_no_anchorage():
    n = night(marinas={"destination": MARINA})
    assert "Gull Marina</a> (marina)" in n["text"] and n["wind"] is None and "+2.0 ft" in n["tide"]


@pytest.mark.parametrize("off, found", [(0.049, True), (0.051, False)])      # 2.9 and 3.1 nm
def test_else_the_nearest_anchorage_offered(off, found):
    near, far = anchorage("Near", place=(END[0] + off, END[1])), anchorage("Far", place=(END[0] + 0.5, END[1]))
    n = night(anchorages={"offered": [far, near]})
    assert (n is not None) is found and (not found or "Near" in n["text"])


def test_the_nearer_of_two_anchorages_offered():
    near, far = (anchorage(n, place=(END[0] + off, END[1])) for n, off in (("Near", 0.01), ("Further", 0.04)))
    assert "Near" in night(anchorages={"offered": [far, near]})["text"]


def test_nowhere_to_stop_is_no_night():
    assert night() is None and "night" not in multiday.day_box(plan(), 1)


@pytest.mark.parametrize("ft, said, red", [(2.0, "+2.0 ft", False), (-1.0, "−1.0 ft", False), (-1.1, "−1.1 ft", True), (None, "not known", False)])
def test_the_lowest_tide_of_the_night(low, ft, said, red):
    low["ft"] = ft
    tide = night(anchorages={"at_end": [anchorage()]})["tide"]
    assert said in tide and ("class='red'" in tide) is red
    assert ("check it before you stop there" in tide) is (ft is None)


def test_the_night_lasts_to_the_next_departure(low):
    j = plan(anchorages={"at_end": [anchorage()]})
    multiday.day_box(j, 1, at(22, 6, 30))
    multiday.day_box(j, 2)                                         # the last night: to 08:00
    assert [until for _, until in low["asked"]] == [at(22, 6, 30), at(22, 8)]
    assert low["asked"][0][0]["arrive"] == j["arrive"]


# ---------------------------------------------------------------- put together

@pytest.fixture
def trip(tmp_path, monkeypatch):
    """Two days on disk, their PDFs of 2 and 3 pages; the summary's PDF has summary["pages"] pages."""
    from pypdf import PdfWriter

    from tools import pdf

    def blank(path, n, width=600):
        w = PdfWriter()
        for _ in range(n):
            w.add_blank_page(width, 800)
        with open(path, "wb") as f:
            w.write(f)
        return path
    summary = {"pages": 1, "html": []}
    monkeypatch.setattr(pdf, "write_pdf", lambda html, path: (summary["html"].append(html), blank(path, summary["pages"], 500))[1])
    files = []
    for i, n in ((1, 2), (2, 3)):
        j = plan(at(20 + i, 9), at(20 + i, 14), prompt="Two days <out>", day=i)
        (tmp_path / f"d{i}.json").write_text(json.dumps(j), encoding="utf-8")
        (tmp_path / f"d{i}.html").write_text(f"<html><body>day \"{i}\" page</body></html>", encoding="utf-8")
        blank(tmp_path / f"d{i}.pdf", n, 600 + i)
        files.append(tmp_path / f"d{i}.json")
    return files, tmp_path, summary


@pytest.mark.parametrize("summary_pages, starts", [(1, (2, 4)), (2, (3, 5))])
def test_the_pdf_holds_every_page_and_says_where_each_day_starts(trip, summary_pages, starts):
    from pypdf import PdfReader
    files, folder, summary = trip
    summary["pages"] = summary_pages
    out = multiday.build(files, pdf=folder / "sub" / "trip.pdf")
    widths = [int(p.mediabox.width) for p in PdfReader(out["pdf"]).pages]
    assert widths == [500] * summary_pages + [601] * 2 + [602] * 3 and out["pages"] == len(widths)
    assert f"day 1 from page {starts[0]}, day 2 from page {starts[1]}." in summary["html"][-1]
    assert [widths[s - 1] for s in starts] == [601, 602]


def test_each_night_of_the_trip_lasts_to_the_next_days_departure(trip, low):
    files, folder, _ = trip
    for f in files:
        f.write_text(json.dumps({**json.loads(f.read_text(encoding="utf-8")), "anchorages": {"at_end": [anchorage()]}}), encoding="utf-8")
    multiday.build(files, map_dir=folder / "map")
    assert [until for _, until in low["asked"]] == [at(22, 9), at(23, 8)]


def test_the_map_pages_and_the_single_file(trip):
    files, folder, _ = trip
    out = multiday.build(files, map_dir=folder / "map", html_file=folder / "one.html", notes=["Fuel < 10 gal"])
    index = (folder / "map" / "index.html").read_text(encoding="utf-8")
    assert out["title"] == "Fir Cove Marina → Gull Bay in two days"
    assert index.count("<iframe") == 2 and "src='day2.html'" in index and "Fuel &lt; 10 gal" in index and "Two days &lt;out&gt;" in index
    assert multiday.CHILD in (folder / "map" / "day1.html").read_text(encoding="utf-8")
    one = (folder / "one.html").read_text(encoding="utf-8")
    assert one.count("srcdoc=") == 2 and "day &quot;2&quot; page" in one


def test_a_names_html_cannot_break_the_page():
    j = plan(anchorages={"at_end": [anchorage("<b>Gull</b> & Co")]})
    assert "&lt;b&gt;Gull&lt;/b&gt; &amp; Co" in multiday.night(j)["text"]
