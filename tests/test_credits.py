"""What a plan says of its sources: what was used, nothing else, each as its owner asks."""
from types import SimpleNamespace as NS

import pytest

from tools import common, credits, map as map_mod

US, CA = (47.75, -122.45), (48.9, -123.4)
NOAA_T, NOAA_C, CHS_T, CHS_C = ("NOAA", "tides"), ("NOAA", "currents"), ("CHS", "tides"), ("CHS", "currents")


def legs(*steps):
    return [NS(steps=[NS(lat=p[0], lon=p[1], cur_source=c, wind_model=w) for p, c, w in steps])]


def test_a_us_plan_names_noaa_and_says_it_is_not_noaas():
    d = credits.of_plan(legs((US, "SSCOFS run 01-02 03z", "HRRR"), (US, "NOAA Agate Passage (0.1 km)", "GFS")), {NOAA_T, NOAA_C}, False)
    assert d == {"chs_tides": False, "sources":
                 "Sources: currents [NOAA SSCOFS](https://tidesandcurrents.noaa.gov/ofs/sscofs/sscofs_info.html) and NOAA station predictions; tides NOAA; "
                 "wind HRRR and GFS, [Weather data by Open-Meteo.com](https://open-meteo.com/) ([CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)); "
                 "charts NOAA. The plan is the planner's own calculation, not an official product of NOAA."}


def test_a_passage_into_canada_names_both():
    d = credits.of_plan(legs((US, "SSCOFS run 01-02 03z", "HRRR"), (CA, "CHS Dodd Narrows (0.1 km)", "HRRR")), {NOAA_T, NOAA_C, CHS_T, CHS_C}, True)
    t = d["sources"]
    assert "and NOAA and CHS station predictions; tides NOAA and CHS;" in t and "charts NOAA and CHS; marinas [© OpenStreetMap contributors](" in t
    assert t.endswith("not an official product of NOAA or CHS.") and d["chs_tides"]


def test_in_canadian_water_its_chart_alone_names_chs():
    d = credits.of_plan(legs((CA, "SSCOFS run", "HRRR")), {NOAA_T}, False)
    assert d["sources"].endswith("not an official product of NOAA or CHS.") and not d["chs_tides"]


@pytest.mark.parametrize("read, carries", [(set(), False), ({NOAA_T, NOAA_C}, False), ({CHS_T}, True), ({CHS_C}, True)])
def test_the_chs_notice_goes_with_its_tides_or_currents(read, carries):
    assert credits.of_plan(legs((US, "SSCOFS run", "HRRR")), read, False)["chs_tides"] is carries
    assert (credits.CHS_TIDES_NOTICE in map_mod.chs_tides_html({"chs_tides": carries})) is carries and map_mod.chs_tides_html({}) == ""


def test_the_notice_is_the_licences_own_words():
    """tides.gc.ca/en/licence-agreement, read 2027-01-01, with the planner's name where the user's is asked for."""
    licence = ("This product is not to be used for navigation. This product was made by or for the User [insert User's name or corporate name] and contains "
               "intellectual property (Data) of the Canadian Hydrographic Service of the Department of Fisheries and Oceans. The copyrights in the Data are and "
               "remain the property of His Majesty the King in Right of Canada and shall not be sold, licensed, leased, assigned or given to a third party. The "
               "incorporation of the Data in this product does not constitute an endorsement or an approval of this product by the Canadian Hydrographic Service, "
               "the Department of Fisheries and Oceans or His Majesty the King in Right of Canada.")
    assert credits.CHS_TIDES_NOTICE == licence.replace("[insert User's name or corporate name]", "the Salish Sea Route Planner")
    assert credits.CHS_TIDES_NOTICE in (common.PROJECT_DIR / "README.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("cur, wind, missing", [("none", "HRRR", "currents"), (None, "HRRR", "currents"), ("SSCOFS run", "none", "Open-Meteo"), ("SSCOFS run", None, "Open-Meteo"),
                                                ("SSCOFS run", "HRRR", "station"), ("SSCOFS run", "HRRR", "; tides"), ("SSCOFS run", "HRRR", "CHS"), ("SSCOFS run", "HRRR", "OpenStreetMap"),
                                                ("NOAA X", "HRRR", "SSCOFS")])
def test_what_was_not_used_is_not_named(cur, wind, missing):
    assert missing not in credits.of_plan(legs((US, cur, wind)), set(), False)["sources"]


@pytest.mark.parametrize("url, params, kind", [("https://api.tidesandcurrents.noaa.gov/x", {"product": "predictions"}, NOAA_T),
                                               ("https://api.tidesandcurrents.noaa.gov/x", {"product": "currents_predictions"}, NOAA_C),
                                               ("https://api-iwls.dfo-mpo.gc.ca/x", {"time-series-code": "wlp"}, CHS_T),
                                               ("https://api-iwls.dfo-mpo.gc.ca/x", {"time-series-code": "wcdp1"}, CHS_C)])
def test_each_prediction_read_is_noted_when_it_came(monkeypatch, url, params, kind):
    monkeypatch.setattr(common, "PREDICTIONS_READ", set())
    monkeypatch.setattr(common, "stored_json", lambda *a: (_ for _ in ()).throw(OSError("down")))
    with pytest.raises(OSError):
        common.prediction_json(url, params)
    assert common.PREDICTIONS_READ == set()
    monkeypatch.setattr(common, "stored_json", lambda *a: {})
    common.prediction_json(url, params)
    assert common.PREDICTIONS_READ == {kind}


def test_the_line_ends_the_page_with_its_links():
    """A plan kept from before has none."""
    html = map_mod.sources_html(credits.of_plan(legs((US, "SSCOFS run", "HRRR")), {NOAA_T}, False))
    assert '<a href="https://open-meteo.com/"' in html and "](" not in html and "not an official product of NOAA." in html
    assert map_mod.sources_html({}) == ""
