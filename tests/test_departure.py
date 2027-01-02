"""Which departure is recommended: what rules one out, and how safety is weighed against time."""
from datetime import UTC, datetime, timedelta

import pytest

from tools import route

T0 = datetime(2027, 3, 1, 17, tzinfo=UTC)


def row(hour=0, **change):
    r = {"depart": T0 + timedelta(hours=hour), "minutes": 300, "after_sunset": 0.0, "twilight_min": 35.0, "tws_max": 10, "gust": 12,
         "passes": [], "gates": [], "slack_miss": 0.0, "bridges_low": [], "gale_warn": [], "planned": False, "motor_nm": 0}
    return {**r, **change}


def slack(minutes):
    return {"slack_miss": minutes, "gates": [{"name": "Test Narrows", "miss": minutes}]}


def keys(**change):
    return [k for k, _ in route.departure_factors(row(**change), dark=False)]


@pytest.mark.parametrize("change, met", [
    ({}, []),
    ({"tws_max": 20}, []), ({"tws_max": 21}, ["wind"]), ({"tws_max": 33.9}, ["wind"]), ({"tws_max": 34}, ["gale"]),
    ({"gust": 24.9}, []), ({"gust": 25}, ["gusts"]),
    ({"tws_max": 36, "gust": 45}, ["gale"]),     # a gale is not counted again for its gusts
    ({"gale_warn": ["Gale warning"]}, ["gale"]),
    (slack(30), []), (slack(31), ["slack"]),
    ({"after_sunset": 1}, ["twilight"]), ({"after_sunset": 35}, ["twilight"]), ({"after_sunset": 36}, ["dark"]),
    ({"bridges_low": ["A cable"]}, ["bridge"]),
    ({"passes": [{"name": "Test Pass", "ok": False}]}, ["too shallow"]),
    ({"passes": [{"name": "Test Pass", "ok": True}]}, []),
    ({"tws_max": None, "gust": None}, []),       # no forecast: nothing made up
])
def test_factors(change, met):
    assert keys(**change) == met


def test_night_sailing_allowed():
    assert route.departure_factors(row(after_sunset=200), dark=False, night_ok=True) == []


@pytest.mark.parametrize("bad", [{"bridges_low": ["A cable"]}, {"passes": [{"name": "Test Pass", "ok": False}]}])
def test_what_is_impossible_is_never_recommended(bad):
    fast, slow = row(0, minutes=100, **bad), row(1, minutes=900, tws_max=40, after_sunset=300)
    assert route.rank_departures([fast, slow], False) is slow
    assert route.rank_departures([fast], False) is None


@pytest.mark.parametrize("worse", [{"tws_max": 36}, {"gust": 30}, {"tws_max": 22}, {"after_sunset": 60}, {"after_sunset": 10}, slack(90)])
def test_safety_before_speed(worse):
    fast, slow = row(0, minutes=200, **worse), row(1, minutes=400)
    assert route.rank_departures([fast, slow], False) is slow


def test_a_gale_weighs_more_than_dark_or_slack():
    gale = row(0, tws_max=36)
    assert route.rank_departures([gale, row(1, after_sunset=60)], False)["after_sunset"] == 60
    assert route.rank_departures([gale, row(1, **slack(90))], False)["slack_miss"] == 90


def test_equally_safe_the_fastest():
    fast = row(1, minutes=250)
    assert route.rank_departures([row(0), fast, row(2)], False) is fast


# ---------------------------------------------------------------- arriving after sunset

@pytest.mark.parametrize("depart, arrive, evening", [
    ("01-01 09:00", "01-01 15:00", None), ("01-01 09:00", "01-01 18:00", 1), ("01-01 09:00", "01-02 03:00", 1),
    ("01-01 09:00", "01-02 12:28", 1),                          # the whole night, into the next day's light
    ("01-01 09:00", "01-03 12:00", 1), ("01-01 05:00", "01-01 12:00", None),
    ("01-01 20:00", "01-02 03:00", 1), ("01-01 20:00", "01-02 12:00", None), ("01-01 20:00", "01-02 18:00", 2)])
def test_which_sunset_was_missed(depart, arrive, evening):
    """The first after the departure (the user's rule: by itself she motors when she would arrive after sunset): Shilshole ->
    Olympia took 27 h of light air and foul current and counted as arriving in daylight. Sunset here about 16:30."""
    at = lambda s: datetime.strptime("2027-" + s, "%Y-%m-%d %H:%M").replace(tzinfo=route.LOCAL_TZ)
    got = route.missed_sunset(at(depart), at(arrive), 47.06, -122.90)
    assert (got and (got.astimezone(route.LOCAL_TZ).day, got.astimezone(route.LOCAL_TZ).hour)) == (evening and (evening, 16))


SUNSET = datetime(2027, 1, 3, 0, 27, tzinfo=UTC)
CABLE, LOCK = "Overhead cable at 09:40 (-0.6 ft)", {"name": "Swinomish Channel", "ok": False}


@pytest.mark.parametrize("later, why", [
    ([], "no departure at a full hour after it arrives before sunset"),
    ([{"arrive": SUNSET + timedelta(minutes=1)}], "no departure at a full hour after it arrives before sunset"),
    ([{"bridges_low": [CABLE]}, {"bridges_low": ["Overhead cable at 10:40 (-1.1 ft)"]}],
     "every later departure that arrives before sunset has too little room under an overhead cable"),
    ([{"passes": [LOCK]}, {"arrive": SUNSET + timedelta(hours=1)}],
     "every later departure that arrives before sunset has too little water in Swinomish Channel"),
    ([{"bridges_low": [CABLE]}, {"passes": [LOCK, {"name": "Other", "ok": True}]}],
     "every later departure that arrives before sunset has too little room under an overhead cable or too little water in Swinomish Channel"),
])
def test_why_a_departure_in_twilight_is_proposed(later, why):
    """Low bridges and shoals were not named: the note said that no later departure arrives before sunset."""
    first = datetime(2027, 1, 2, 15, 25, tzinfo=UTC)
    rows = [{"depart": first, "arrive": SUNSET - timedelta(hours=4), "bridges_low": [], "passes": []}]
    rows += [{"depart": first + timedelta(hours=i + 1), "arrive": SUNSET, "bridges_low": [], "passes": [], **r} for i, r in enumerate(later)]
    assert route.no_later_start(rows, [first], SUNSET) == why
