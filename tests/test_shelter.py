"""How safe an anchorage is in a wind, and whether a marina is deep enough."""
import pytest

from tools import anchorages, marinas

BAY = {"kind": "anchorage", "exposed_to": ["S"], "sheltered_from": ["N"], "fair_from": ["W"], "fetch_nm": None,
       "source": {"chapter": "7", "para": 1}}


def rate(speed, dir_from, gust=None, **change):
    return anchorages.rate_hour({**BAY, **change}, speed, dir_from, gust)[0]


@pytest.mark.parametrize("speed, level", [(9, "good"), (10, "acceptable"), (17, "acceptable"), (18, "not advised"), (40, "not advised")])
def test_open_to_the_wind(speed, level):
    assert rate(speed, 180) == level


@pytest.mark.parametrize("speed, gust, level", [(5, None, "great"), (30, 35, "great"), (35, None, "acceptable"), (20, 40, "acceptable")])
def test_sheltered_from_the_wind(speed, gust, level):
    assert rate(speed, 0, gust) == level


def test_only_fair_protection():
    assert [rate(s, 270) for s in (9, 20, 25)] == ["good", "acceptable", "not advised"]


def test_a_fair_weather_anchorage_in_a_breeze():
    assert rate(15, 90, fair_weather_only=True) == "not advised"


def test_open_water_to_windward_where_the_pilot_is_silent():
    n = anchorages.FETCH_DIRS
    assert rate(20, 90, fetch_nm=[0.5] * n) == "great"
    assert rate(25, 90, fetch_nm=[2.0] * n) == "not advised"
    assert rate(18, 90, fetch_nm=[6.0] * n) == "not advised"


def test_nothing_known_is_never_great():
    assert rate(5, 90) == "good" and rate(30, 90) == "acceptable"


@pytest.mark.parametrize("wind", range(5, 60, 5))
@pytest.mark.parametrize("dir_from", range(0, 360, 45))
def test_more_wind_never_makes_it_better(wind, dir_from):
    order = anchorages.ORDER
    assert order[rate(wind + 5, dir_from)] >= order[rate(wind, dir_from)]


@pytest.mark.parametrize("record, enters", [
    ({"depth_entrance_ft": 10}, True), ({"depth_entrance_ft": 9.9}, False),
    ({"depth_entrance_ft": 20, "depth_alongside_ft": 8}, False),      # the shallower of the two
    ({"max_draft_ft": 6}, True), ({"max_draft_ft": 5.5}, False),
    ({"depth_entrance_ft": 30, "max_draft_ft": 5}, False),
    ({}, None),                                                       # not known, not "yes"
])
def test_marina_depth(record, enters):
    assert marinas.can_enter(record, draft_ft=6, margin_ft=4)[0] is enters


def test_marina_depth_with_the_tide():
    assert marinas.can_enter({"depth_entrance_ft": 8}, 6, 4, tide_ft=2)[0] is True
    assert marinas.can_enter({"depth_entrance_ft": 11}, 6, 4, tide_ft=-2)[0] is False
