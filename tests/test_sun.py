"""Sunrise, sunset and civil twilight against the US Naval Observatory's times (aa.usno.navy.mil/api/rstt/oneday,
read 2027-01-01; given there to the full minute, in PST): from the south end to the north end and the west end of
the Salish Sea, through the year, a leap day and the days the sun's height changes fastest included."""
from datetime import date, datetime, timedelta, timezone

import pytest

from tools.sun import sun_times

PST = timezone(timedelta(hours=-8))
OLYMPIA, NEAH_BAY, DESOLATION_SOUND = (47.06, -122.90), (48.37, -124.61), (50.14, -124.67)
# place, day, first light, sunrise, sunset, last light
TABLE = [
    (OLYMPIA, (2027, 1, 15), "07:19", "07:53", "16:49", "17:24"),
    (OLYMPIA, (2027, 3, 20), "05:44", "06:15", "18:24", "18:55"),
    (OLYMPIA, (2027, 6, 21), "03:36", "04:16", "20:11", "20:51"),
    (OLYMPIA, (2027, 9, 23), "05:29", "06:00", "18:07", "18:38"),
    (OLYMPIA, (2028, 2, 29), "06:21", "06:52", "17:57", "18:27"),
    (OLYMPIA, (2027, 12, 21), "07:19", "07:55", "16:25", "17:00"),
    (NEAH_BAY, (2027, 1, 15), "07:29", "08:05", "16:51", "17:27"),
    (NEAH_BAY, (2027, 3, 20), "05:50", "06:21", "18:31", "19:02"),
    (NEAH_BAY, (2027, 6, 21), "03:35", "04:17", "20:23", "21:05"),
    (NEAH_BAY, (2027, 9, 23), "05:35", "06:06", "18:14", "18:45"),
    (NEAH_BAY, (2028, 2, 29), "06:29", "07:00", "18:02", "18:33"),
    (NEAH_BAY, (2027, 12, 21), "07:30", "08:07", "16:26", "17:03"),
    (DESOLATION_SOUND, (2027, 1, 15), "07:35", "08:12", "16:45", "17:22"),
    (DESOLATION_SOUND, (2027, 3, 20), "05:49", "06:21", "18:32", "19:04"),
    (DESOLATION_SOUND, (2027, 6, 21), "03:24", "04:09", "20:32", "21:17"),
    (DESOLATION_SOUND, (2027, 9, 23), "05:34", "06:07", "18:14", "18:47"),
    (DESOLATION_SOUND, (2028, 2, 29), "06:30", "07:03", "18:00", "18:33"),
    (DESOLATION_SOUND, (2027, 12, 21), "07:37", "08:15", "16:18", "16:57"),
]


@pytest.mark.parametrize("place, day, first, rise, sets, last", TABLE)
def test_within_a_minute_of_the_naval_observatory(place, day, first, rise, sets, last):
    s = sun_times(*place, date(*day))
    for got, want in ((s.first_light, first), (s.sunrise, rise), (s.sunset, sets), (s.last_light, last)):
        t = datetime(*day, int(want[:2]), int(want[3:]), tzinfo=PST)
        assert abs(got - t) <= timedelta(seconds=60), f"{got.astimezone(PST):%H:%M:%S}, the table says {want}"


@pytest.mark.parametrize("day", [date(2027, 1, 1) + timedelta(days=d) for d in range(0, 366, 5)])
def test_every_day_in_order_on_its_own_local_date(day):
    s = sun_times(*DESOLATION_SOUND, day)
    light, up, down, dark = s.first_light, s.sunrise, s.sunset, s.last_light
    assert light < up < down < dark and {t.astimezone(PST).date() for t in (light, up, down, dark)} == {day}
    assert all(timedelta(minutes=29) < x < timedelta(minutes=48) for x in (up - light, dark - down))


def test_the_days_grow_longer_to_the_north_in_summer():
    length = [s.sunset - s.sunrise for s in (sun_times(*p, date(2027, 6, 21)) for p in (OLYMPIA, NEAH_BAY, DESOLATION_SOUND))]
    assert length[0] < length[1] < length[2]
