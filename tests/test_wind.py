"""The wind at a point and time: which model for the hour, between two hours, and the wind kept from earlier plans."""
import json
import math
import sqlite3
import time
from datetime import UTC, datetime, timedelta

import pytest

from tools import common, services, wind
from tools.common import distance_m

NOW = datetime(2027, 3, 1, 12, 20, tzinfo=UTC)
T0 = datetime(2027, 3, 1, tzinfo=UTC)
HERE = (48.0, -123.0)
HRRR, RRFS, GFS = wind.MODELS


def h(hours):
    return T0 + timedelta(hours=hours)


@pytest.fixture
def service(monkeypatch, tmp_path):
    """service(answer): Open-Meteo, answering with answer(lat, lon, model, hour) -> (kn, from, gust) or None
    beyond the model's range; refuse[0] = why: it gives nothing. asked: the parameters of each request."""
    asked, refuse, times, stale = [], [None], [], []

    def use(answer=lambda la, lo, m, k: (10.0, 180.0, 14.0), models=wind.MODELS):
        def forecast(url, p):
            asked.append(p)
            if refuse[0]:
                raise services.WindUnavailable(refuse[0])
            out = []
            for la, lo in zip(p["latitude"].split(","), p["longitude"].split(",")):
                n = 24 * p["forecast_days"]
                d = {"time": [h(k).strftime("%Y-%m-%dT%H:%M") for k in range(n)]}
                for m in models:
                    v = [answer(float(la), float(lo), m, k) or (None, None, None) for k in range(n)]
                    tail = f"_{m}" if len(models) > 1 else ""
                    for i, name in enumerate(("wind_speed_10m", "wind_direction_10m", "wind_gusts_10m")):
                        d[name + tail] = [x[i] for x in v]
                out.append({"hourly": d})
            return out if len(out) > 1 else out[0]
        monkeypatch.setattr(wind.OPEN_METEO, "forecast", forecast, raising=False)
        return asked, refuse, times, stale
    monkeypatch.setattr(wind, "KEPT", tmp_path / "wind")
    monkeypatch.setattr(wind, "now_utc", lambda: NOW)
    monkeypatch.setattr(wind, "record_forecast_time", times.append)
    monkeypatch.setattr(wind, "stale_used", lambda *a: stale.append(a))
    monkeypatch.setattr(common, "FORECAST_FRESH", False)
    for name, v in (("_cache", {}), ("_store_ready", None), ("UNAVAILABLE", None), ("DAYS", 7), ("REUSE_H", 1.0), ("OFF", False)):
        monkeypatch.setattr(wind, name, v)
    return use


def next_plan():
    wind._cache.clear()


# ================================================================ which model, which value

def test_the_most_precise_model_that_has_the_hour(service):
    """HRRR to 18 h, RRFS to 60 h, then GFS; a model's missing hour in between goes to the next one."""
    end = {HRRR: 18, RRFS: 60, GFS: 999}
    service(lambda la, lo, m, k: None if k > end[m] or (m == HRRR and k == 5) else ({HRRR: 11.0, RRFS: 12.0, GFS: 13.0}[m], 90.0, 20.0))
    got = [(w.model, w.speed_kn) for w in (wind.wind_at(*HERE, h(k)) for k in (0, 5, 6, 18, 19, 60, 61))]
    assert got == [("HRRR", 11), ("RRFS", 12), ("HRRR", 11), ("HRRR", 11), ("RRFS", 12), ("RRFS", 12), ("GFS", 13)]
    assert wind.wind_at(*HERE, h(18.5)).model == "HRRR/RRFS"


def test_a_model_with_a_speed_and_no_direction_is_passed_over(service):
    service(lambda la, lo, m, k: (30.0, None, 40.0) if m == HRRR else (12.0, 90.0, 18.0))
    assert wind.wind_at(*HERE, h(1)).model == "RRFS"


def test_where_only_one_model_reaches_it_is_gfs(service):
    """North of the regional models Open-Meteo names the one series without its model."""
    service(lambda la, lo, m, k: (9.0, 200.0, 12.0), models=[GFS])
    w = wind.wind_at(50.1, -124.7, h(3))
    assert (w.model, w.speed_kn, w.dir_from, w.gust_kn) == ("GFS", 9, 200, 12)


def between(service, a, b, part):
    service(lambda la, lo, m, k: a if k == 0 else b)
    return wind.wind_at(*HERE, h(part))


def test_between_two_hours_the_wind_turns_the_short_way(service):
    """10 kn from 350 and an hour later from 010: from the north in between, never from the south."""
    w = between(service, (10.0, 350.0, 15.0), (10.0, 10.0, 25.0), 0.5)
    assert min(w.dir_from, 360 - w.dir_from) == pytest.approx(0, abs=1e-6)
    assert w.speed_kn == pytest.approx(10 * math.cos(math.radians(10))) and w.gust_kn == pytest.approx(20)


def test_a_quarter_of_the_way_to_the_next_hour(service):
    w = between(service, (8.0, 90.0, 12.0), (16.0, 90.0, 20.0), 0.25)
    assert (w.speed_kn, w.dir_from, w.gust_kn) == (pytest.approx(10), pytest.approx(90), pytest.approx(14))


def test_a_gust_not_forecast_is_not_made_up(service):
    assert between(service, (10.0, 90.0, None), (10.0, 90.0, 20.0), 0.5).gust_kn is None


@pytest.mark.parametrize("next_gust", [None, 40.0])
def test_on_the_hour_the_gust_is_that_hours(service, next_gust):
    w = between(service, (10.0, 90.0, 18.0), (10.0, 90.0, next_gust), 0)
    assert w.gust_kn == 18


def test_past_the_forecast_there_is_no_wind(service):
    service()
    assert wind.wind_at(*HERE, h(24 * 7 - 1)) is not None and wind.wind_at(*HERE, h(24 * 7 + 1)) is None


def test_a_plan_without_wind_asks_for_none(service, monkeypatch):
    asked, *_ = service()
    monkeypatch.setattr(wind, "OFF", True)
    assert wind.wind_at(*HERE, h(1)) is None and not asked


# ================================================================ sparing the allowance

def test_each_point_is_asked_once_forty_at_a_time(service):
    asked, *_ = service()
    points = [(48 + k / 100, -123.0) for k in range(85)]
    wind.fetch(points + points[:10])
    wind.fetch(points)
    assert [len(p["latitude"].split(",")) for p in asked] == [40, 40, 5]
    assert asked[0]["wind_speed_unit"] == "kn" and asked[0]["timezone"] == "GMT" and asked[0]["models"] == ",".join(wind.MODELS)


def test_the_answers_go_to_their_own_points(service):
    service(lambda la, lo, m, k: (round((la - 48) * 100), 90.0, None))
    wind.fetch([(48 + k / 100, -123.0) for k in range(1, 50)])
    assert [wind.wind_at(48 + k / 100, -123.0, h(1)).speed_kn for k in (1, 39, 40, 41, 49)] == [1, 39, 40, 41, 49]


def test_the_shared_grid_is_never_more_than_half_a_cell_away():
    for la, lo in ((47.013, -122.9), (48.4999, -123.456), (50.149, -124.67)):
        g = wind.grid(la, lo)
        assert wind.grid(*g) == g and distance_m(la, lo, *g) < 2150          # cells of 3 km: 2.1 km to a corner


@pytest.mark.parametrize("ahead_h, days, reuse", [(-2, 6, 1), (0, 6, 1), (18, 7, 1), (18.1, 7, 3), (24, 7, 3), (25, 8, 3), (24 * 9, 15, 3), (24 * 30, 16, 3)])
def test_days_asked_for_a_departure(service, ahead_h, days, reuse):
    service()
    wind.for_departure(NOW + timedelta(hours=ahead_h))
    assert (wind.DAYS, wind.REUSE_H) == (days, reuse)


def test_what_a_request_counts():
    """Open-Meteo's own pricing: one call a point up to two weeks, 16 days 16/14 of one."""
    url = "https://api.open-meteo.com/v1/gfs?latitude=" + "%2C".join(["48"] * 40) + "&forecast_days="
    assert services.OPEN_METEO.cost(url + "7") == 40 and services.OPEN_METEO.cost(url + "16") == pytest.approx(40 * 16 / 14)


def age(hours):
    """Make all kept wind this much older."""
    with sqlite3.connect(wind.KEPT / wind.STORE) as con:
        con.execute("update wind set fetched = fetched - ?", (hours * 3600,))
    con.close()


def test_wind_of_an_earlier_plan_is_used_while_recent(service):
    asked, _, times, _ = service()
    wind.fetch([HERE])
    age(0.9), next_plan()
    assert wind.wind_at(*HERE, h(14)).speed_kn == 10 and len(asked) == 1
    assert times[-1] == pytest.approx(time.time() - 0.9 * 3600, abs=60)     # the plan says when it was fetched
    age(0.2), next_plan()
    wind.fetch([HERE])
    assert len(asked) == 2


def test_kept_wind_that_ends_too_early_is_asked_again(service, monkeypatch):
    asked, *_ = service()
    wind.fetch([HERE])
    next_plan(), monkeypatch.setattr(wind, "DAYS", 12)
    wind.fetch([HERE])
    assert [p["forecast_days"] for p in asked] == [7, 12]


def test_fresh_asks_again(service, monkeypatch):
    asked, *_ = service()
    wind.fetch([HERE])
    next_plan(), monkeypatch.setattr(common, "FORECAST_FRESH", True), monkeypatch.setattr(common, "_RUN_STARTED", time.time() + 1)
    wind.fetch([HERE])
    assert len(asked) == 2


# ================================================================ the service down

def nm_north(nm):
    return (48.0 + nm / 60, -123.0)


def test_down_the_nearest_kept_wind_is_used_and_said(service):
    _, refuse, times, stale = service(lambda la, lo, m, k: (round((la - 48) * 60), 90.0, None))
    wind.fetch([nm_north(1), nm_north(4)])
    age(30), next_plan()
    refuse[0] = "down."
    assert wind.wind_at(*nm_north(0), h(14)).speed_kn == 1                  # 1 nm off, not the one 4 nm off
    [(what, fetched, server)] = stale
    assert "wind" in what and fetched == pytest.approx(time.time() - 30 * 3600, abs=60)
    assert times[-1] == pytest.approx(fetched) and wind.UNAVAILABLE is None


def test_of_two_as_near_the_newer_kept_wind(service):
    _, refuse, *_ = service(lambda la, lo, m, k: (5.0, 90.0, None))
    wind.fetch([(48.01, -123.0)])
    age(20), next_plan()
    service(lambda la, lo, m, k: (25.0, 90.0, None))
    wind.fetch([(47.99, -123.0)])
    next_plan()
    refuse[0] = "down."
    assert wind.wind_at(*HERE, h(14)).speed_kn == 25


@pytest.mark.parametrize("nm, hours_old, there", [(4.9, 1, True), (5.1, 1, False), (0, 71, True), (0, 73, False)])
def test_kept_wind_counts_within_5_nm_and_3_days(service, nm, hours_old, there):
    _, refuse, _, stale = service()
    wind.fetch([nm_north(nm)])
    age(hours_old), next_plan()
    refuse[0] = "down."
    w = wind.wind_at(*HERE, h(14))
    assert (w is not None) == there and bool(stale) == there
    assert (wind.UNAVAILABLE is None) == there                              # else the plan says why it has no wind


def test_old_wind_is_deleted_and_the_file_shrunk(service):
    service()
    wind.fetch([HERE])
    age(73)
    wind.shrink_store()
    with sqlite3.connect(wind.KEPT / wind.STORE) as con:
        assert con.execute("select count(*) from wind").fetchone() == (0,)
    con.close()


def test_an_older_answer_never_replaces_a_newer_one(service):
    service()
    with wind._store() as con:
        wind._put(con, 2000, [(48, -123, {"a": 1})])
        wind._put(con, 1000, [(48, -123, {"b": 1})])
        assert con.execute("select fetched from wind").fetchall() == [(2000,)]


def test_a_broken_store_does_not_stop_a_plan(service):
    asked, *_ = service()
    wind.KEPT.mkdir()
    (wind.KEPT / wind.STORE).write_bytes(b"not a database" * 100)
    assert wind.wind_at(*HERE, h(14)).speed_kn == 10 and len(asked) == 1


def test_wind_kept_the_old_way_is_taken_over(service):
    service()
    wind.KEPT.mkdir()
    s = {h(14).isoformat(): [7.0, 90.0, None, "HRRR"]}
    (wind.KEPT / "a.json").write_text(json.dumps({"fetched": time.time() - 3600, "points": [[48.0, -123.0, s]]}))
    (wind.KEPT / "b.json").write_text("broken")
    with wind._store() as con:
        assert wind._nearest_kept(con, *HERE)[1] == s
    assert not list(wind.KEPT.glob("*.json"))
