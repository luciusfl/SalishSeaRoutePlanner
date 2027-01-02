"""The current at a point and time: which SSCOFS run and element, the stations and their fallback.

Expected values are worked out by hand from the made-up input: 1 m/s is 3600/1852 = 1.9438 kn."""
import math
import os
import struct
import time
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from tools import currents, gates, water
from tools.common import distance_m

T0 = datetime(2027, 3, 1, 3, tzinfo=UTC)          # the 03z run
KN = 3600 / 1852
DOWN = OSError("HTTP 504")


def h(hours):
    return T0 + timedelta(hours=hours)


# ================================================================ SSCOFS: reading, run, element

def dods(**arrays):
    """An OPeNDAP answer as the DAP 2.0 specification lays it out: declarations, then each array's
    length twice and its values, big-endian."""
    kind = {"f": ("Float32", ">f4"), "d": ("Float64", ">f8"), "i": ("Int32", ">i4")}
    decl, body = "", b""
    for name, a in arrays.items():
        a = np.asarray(a)
        typ, dt = kind[a.dtype.kind if a.dtype.itemsize == 4 else "d"]
        decl += f"    {typ} {name}" + "".join(f"[d{i} = {n}]" for i, n in enumerate(a.shape)) + ";\n"
        body += struct.pack(">II", a.size, a.size) + a.astype(dt).tobytes()
    return ("Dataset {\n" + decl + "} x;\n").encode() + b"\nData:\n" + body


def test_an_answer_of_the_model_server_is_read_as_sent():
    u = np.array([[[1.5, -2.25, 0.0]]], dtype="f4")
    got = currents._read_dods(dods(u=u, time=np.array([5.5, 6.5]), n=np.array([7], dtype="i4")))
    assert got["u"].shape == (1, 1, 3) and got["u"].ravel().tolist() == [1.5, -2.25, 0.0]
    assert got["time"].tolist() == [5.5, 6.5] and got["n"].tolist() == [7]


def test_an_error_page_is_not_taken_for_currents():
    with pytest.raises(RuntimeError, match="Unexpected OPeNDAP"):
        currents._read_dods(b"<html>504 Gateway Time-out</html>")


@pytest.fixture
def model(monkeypatch, tmp_path):
    """model(runs, uv): SSCOFS with these runs {start: forecast hours published}; uv(run, hour, element)
    gives u, v in m/s. Five elements 0.02° of longitude apart at 48 N, and one far off in the numbering.
    asked: (file, first, last element) of each request; down: files that fail."""
    lonc = np.full(30_001, -130.0, dtype="f4")
    latc = np.full(30_001, 40.0, dtype="f4")
    lonc[:5], latc[:5] = -123.0 + 0.02 * np.arange(5), 48.0
    lonc[30_000], latc[30_000] = -122.5, 48.0
    asked, down = [], set()

    def use(runs, uv=lambda run, fh, e: (1.0, 0.0)):
        names = {f"sscofs.t{r:%H}z.{r:%Y%m%d}.fields.f{f:03d}.nc": (r, f) for r, fhs in runs.items() for f in fhs}

        def answer(url, *a, **k):
            file, q = url.rsplit("/", 1)[-1].split(".dods?")
            a, b = (int(x) for x in q.split(",")[0].split("%5B")[-1].rstrip("%5D").split(":1:"))
            asked.append((file, a, b))
            if file in down:
                raise DOWN
            vals = np.array([uv(*names[file], e) for e in range(a, b + 1)], dtype="f4")
            return dods(u=vals[:, 0].reshape(1, 1, -1), v=vals[:, 1].reshape(1, 1, -1))
        monkeypatch.setattr(currents, "_day_files", lambda day: {n for n, (r, _) in names.items() if r.date() == day.date()})
        monkeypatch.setattr(currents, "http_bytes", answer)
        monkeypatch.setattr(currents, "now_utc", lambda: max(runs, default=T0) + timedelta(hours=4))
        return asked, down
    monkeypatch.setattr(currents, "_grid", (lonc, latc))
    monkeypatch.setattr(currents, "SSCOFS_CACHE", tmp_path / "sscofs")
    for name, empty in (("_index", None), ("_uv", {}), ("_disk_loaded", set()), ("_raw", {}), ("_file_locks", {}), ("SSCOFS_FAILED", set()),
                        ("_disk_pruned", False)):
        monkeypatch.setattr(currents, name, empty)
    currents.nearest_element.cache_clear()
    yield use
    currents.nearest_element.cache_clear()


ALL = range(73)


def test_runs_are_listed_newest_first(model):
    model({h(0): ALL, h(6): ALL, h(-24): ALL, h(12): [1, 2]})       # the last has no first hour yet: not published
    assert currents._cycles_newest_first() == [h(6), h(0), h(-24)]


def files(t, runs):
    f = currents._files_at(t, runs)
    return f and (f[0], [(u.rsplit(".f", 1)[-1][:3], round(w, 6)) for u, w in f[1]])


def test_the_newest_run_with_both_hours_is_taken(model):
    model({h(6): range(11), h(0): ALL})                              # the newer one is still being published
    runs = [h(6), h(0)]
    assert files(h(8.25), runs) == (h(6), [("002", 0.75), ("003", 0.25)])
    assert files(h(16), runs) == (h(6), [("010", 1)])                # on the hour: that hour alone
    assert files(h(16.5), runs) == (h(0), [("016", 0.5), ("017", 0.5)])
    assert files(h(3), runs) == (h(0), [("003", 1)])                 # before the newer run began


def test_the_forecast_ends_after_72_hours(model):
    model({h(0): range(80)})
    assert files(h(72), [h(0)]) == (h(0), [("072", 1)])
    assert files(h(72.1), [h(0)]) is None and files(h(-1), [h(0)]) is None


def test_the_nearest_element_is_the_one_a_full_search_finds(monkeypatch):
    rng = np.random.default_rng(1)
    lonc, latc = (-123 + 0.3 * rng.random(3000)).astype("f4"), (48 + 0.3 * rng.random(3000)).astype("f4")
    monkeypatch.setattr(currents, "_grid", (lonc, latc))
    monkeypatch.setattr(currents, "_index", None)
    currents.nearest_element.cache_clear()
    hits = 0
    for lat, lon in zip(47.9 + 0.5 * rng.random(300), -123.1 + 0.5 * rng.random(300)):
        d = np.array([distance_m(lat, lon, float(a), float(b)) for a, b in zip(latc, lonc)]) if hits < 60 else None
        if d is None:
            break
        got = currents.nearest_element(float(lat), float(lon))
        if d.min() > 6000:
            assert got is None or got[1] > 5950
        else:
            hits += 1
            assert got is not None and got[1] == pytest.approx(d.min(), rel=0.005, abs=1)
    currents.nearest_element.cache_clear()
    assert hits == 60


def test_a_point_6_km_from_the_mesh_has_no_model_current(model):
    model({h(0): ALL})
    assert currents.nearest_element(48.0 + 5900 / 111_195, -123.0)[0] == 0
    assert currents.nearest_element(48.0 + 6100 / 111_195, -123.0) is None


# ================================================================ SSCOFS: the value

def test_speed_and_set_between_two_hours(model):
    """2 m/s east, an hour later 2 m/s north: half way between (1, 1), 1.414 m/s toward the northeast."""
    model({h(0): ALL}, lambda run, fh, e: (2.0, 0.0) if fh == 5 else (0.0, 2.0))
    [c] = currents.sscofs_currents([(48.0, -123.0, h(5.5))])
    assert c.speed_kn == pytest.approx(math.sqrt(2) * KN, rel=1e-4) and c.set_deg == pytest.approx(45)
    assert c.source == "SSCOFS run 03-01 03z" and c.time == h(5.5)


def test_a_turning_current_goes_through_slack(model):
    """3 kn north, an hour later 3 kn south: slack half way, not 3 kn."""
    model({h(0): ALL}, lambda run, fh, e: (0.0, 3 / KN if fh == 5 else -3 / KN))
    a, b, c = currents.sscofs_currents([(48.0, -123.0, h(t)) for t in (5.25, 5.5, 5.75)])
    assert b.speed_kn == pytest.approx(0, abs=1e-5)
    assert (a.speed_kn, a.set_deg) == (pytest.approx(1.5, rel=1e-4), pytest.approx(0))
    assert (c.speed_kn, c.set_deg) == (pytest.approx(1.5, rel=1e-4), pytest.approx(180))


def test_each_point_takes_its_own_element(model):
    model({h(0): ALL}, lambda run, fh, e: (float(e + 1), 0.0))
    got = currents.sscofs_currents([(48.0, -123.0 + 0.02 * e, h(1)) for e in (3, 0, 4)])
    assert [round(c.speed_kn / KN, 3) for c in got] == [4, 1, 5]


def test_an_element_fallen_dry_has_no_current(model):
    """The model gives exactly 0, 0 where its mesh falls dry (wet_cells 0): no value, so the station is
    asked; a weak current is one."""
    model({h(0): ALL}, lambda run, fh, e: (0.0, 0.0) if fh == 5 else (0.001, 0.0))
    got = currents.sscofs_currents([(48.0, -123.0, h(t)) for t in (4, 4.5, 5, 5.5, 6)])
    assert [c is not None for c in got] == [True, False, False, False, True]


def test_a_file_that_fails_leaves_only_its_hours_without(model):
    _, down = model({h(0): ALL})
    down.add("sscofs.t03z.20270301.fields.f006.nc")
    got = currents.sscofs_currents([(48.0, -123.0, h(t)) for t in (4, 5.5, 6, 7)])
    assert [c is not None for c in got] == [True, False, False, True]
    assert len(currents.SSCOFS_FAILED) == 1                          # the plan's note names the server


def test_no_list_of_runs_no_model_current(model):
    model({})
    assert currents.sscofs_currents([(48.0, -123.0, h(1))] * 2) == [None, None]
    assert currents.SSCOFS_FAILED == {"mesh"}


def test_elements_far_apart_are_asked_apart_and_none_twice(model):
    asked, _ = model({h(0): ALL}, lambda run, fh, e: (float(e % 7), 0.0))
    near, far = (48.0, -122.96, h(1)), (48.0, -122.5, h(1))
    a, b = currents.sscofs_currents([near, far])
    assert sorted(q[1:] for q in asked) == [(2, 2), (30_000, 30_000)]     # not the 30,000 between them
    assert (round(a.speed_kn / KN, 3), round(b.speed_kn / KN, 3)) == (2, 30_000 % 7)
    currents.sscofs_currents([near, far])
    assert len(asked) == 2
    currents._uv.clear(), currents._disk_loaded.clear()                   # the next plan reads them from disk
    assert currents.sscofs_currents([near])[0].speed_kn == pytest.approx(2 * KN, rel=1e-4) and len(asked) == 2


def test_kept_forecasts_go_after_four_days(model):
    model({h(0): ALL})
    currents.SSCOFS_CACHE.mkdir()
    old, new = (currents.SSCOFS_CACHE / n for n in ("old.npz", "new.npz"))
    for f, days in ((old, 4.1), (new, 3.9)):
        f.write_bytes(b"")
        os.utime(f, (time.time() - days * 86400,) * 2)
    currents.sscofs_currents([(48.0, -123.0, h(1))])
    assert not old.exists() and new.exists()


def test_a_broken_kept_file_is_asked_for_again(model):
    asked, _ = model({h(0): ALL})
    currents.SSCOFS_CACHE.mkdir()
    (currents.SSCOFS_CACHE / "sscofs.t03z.20270301.fields.f001.npz").write_bytes(b"not a file")
    assert currents.sscofs_currents([(48.0, -123.0, h(1))])[0].speed_kn == pytest.approx(KN, rel=1e-4) and len(asked) == 1


def wait_for(ready):
    end = time.time() + 10
    while not ready() and time.time() < end:
        time.sleep(0.01)
    assert ready()


def test_what_was_fetched_ahead_is_not_asked_again(model):
    asked, _ = model({h(0): ALL}, lambda run, fh, e: (float(e), 0.0))
    currents.prefetch([(48.0, -123.0), (48.0, -122.94)], h(5), h(7))
    wait_for(lambda: len(currents._raw) == 4)                        # hours 5 to 8: the last departure's half hour
    n = len(asked)
    got = currents.sscofs_currents([(48.0, -122.98, h(5.5)), (48.0, -122.94, h(6))])
    assert [round(c.speed_kn / KN, 3) for c in got] == [1, 3] and len(asked) == n


def test_fetching_ahead_gives_up_quietly(model):
    asked, down = model({h(0): ALL})
    down.update(f"sscofs.t03z.20270301.fields.f{k:03d}.nc" for k in range(73))
    currents._prefetch([(48.0, -123.0)], h(5), h(40))
    time.sleep(0.2)
    assert 1 <= len(asked) <= 4 and not currents._raw                # four at a time, none after the first failure


# ================================================================ the stations

def noaa_rows(speed, flood=120, ebb=300, minutes=30):
    """NOAA's answer: flood positive, with the mean directions of flood and ebb."""
    def rows(t0, n):
        return [{"Time": (t := t0 + timedelta(minutes=minutes * k)).strftime("%Y-%m-%d %H:%M"), "Velocity_Major": speed(t),
                 "meanFloodDir": flood, "meanEbbDir": ebb} for k in range(n)]
    return rows


@pytest.fixture
def predictions(monkeypatch):
    """predictions(noaa=rows, chs=(speed, set, skip)): the two servers; asked: the blocks requested."""
    asked, missing = [], []

    def use(noaa=None, chs=None, remark=None):
        def answer(url, params):
            asked.append(params)
            if "datagetter" in url:
                if noaa is None and remark is None:
                    raise currents.SERVER_DOWN[0]("down") if isinstance(currents.SERVER_DOWN, tuple) else currents.SERVER_DOWN("down")
                if remark:
                    return {"current_predictions": {"cp": remark}}
                t0 = datetime.strptime(params["begin_date"], "%Y%m%d %H:%M").replace(tzinfo=UTC)
                return {"current_predictions": {"cp": noaa(t0, int(params["range"]) * 2 + 1)}}
            speed, drc, skip = chs
            t0, t1 = (datetime.fromisoformat(params[k].replace("Z", "+00:00")) for k in ("from", "to"))
            out, t = [], t0
            while t <= t1:
                if not skip(t):
                    out.append({"eventDate": t.strftime("%Y-%m-%dT%H:%M:%SZ"), "value": (speed if params["time-series-code"] == "wcsp1" else drc)(t)})
                t += timedelta(minutes=15)
            return out
        monkeypatch.setattr(currents, "prediction_json", answer)
        monkeypatch.setattr(currents, "data_missing", lambda what, url: missing.append(what))
        monkeypatch.setattr(currents, "_station_cache", {})
        return asked, missing
    return use


NOAA = {"id": "PUG1", "name": "Some Pass", "lat": 48.0, "lng": -123.0, "agency": "NOAA"}
CHS = {"id": "chs1", "name": "Some Narrows", "lat": 49.0, "lng": -123.5, "agency": "CHS"}


def test_a_noaa_station_between_two_half_hours(predictions):
    """2.0 kn of flood at 03:00, 1.0 kn of ebb at 03:30: a third of the way left of the slack at 03:20."""
    predictions(noaa_rows(lambda t: {h(0): 2.0, h(0.5): -1.0}.get(t, 0.0)))
    c = currents.station_value(NOAA, h(1 / 6), 2100)
    assert (c.speed_kn, c.set_deg) == (pytest.approx(1.0), 120) and c.source == "NOAA Some Pass (2.1 km by water)"
    assert currents.station_value(NOAA, h(1 / 3)).speed_kn == pytest.approx(0, abs=1e-6)
    e = currents.station_value(NOAA, h(5 / 12))
    assert (e.speed_kn, e.set_deg) == (pytest.approx(0.5), 300)      # the ebb runs the other way


def test_predictions_join_over_the_end_of_a_block(predictions):
    asked, _ = predictions(noaa_rows(lambda t: (t - T0) / timedelta(hours=1) / 100))
    edge = currents._BLOCK_EPOCH + timedelta(days=3 * (currents._block(h(0)) + 1))
    for t in (edge - timedelta(minutes=10), edge, edge + timedelta(minutes=10)):
        assert currents.station_value(NOAA, t).speed_kn == pytest.approx((t - T0) / timedelta(hours=1) / 100)
    assert len(asked) == 2                                           # a block each, each once
    rows = currents.station_series(NOAA, edge - timedelta(hours=2), edge + timedelta(hours=2))
    assert [r[0] for r in rows] == [edge + timedelta(minutes=30 * k) for k in range(-4, 5)]       # none twice


def test_a_noaa_series_sets_with_its_flood_and_its_ebb(predictions):
    predictions(noaa_rows(lambda t: 2.0 if t < h(3) else -1.0))
    assert [r[1:] for r in currents.station_series(NOAA, h(2.5), h(3.5))] == [(2.0, 120), (-1.0, 300), (-1.0, 300)]


TABLE = dict(NOAA, id="PCT1", name="Off a Point", table=True)


# NOAA, Tidal Current Tables 2020, Pacific Coast, page 271, table 4 A: how many minutes the current stays
# under a speed around slack, for the strongest current, 3 h from slack
@pytest.mark.parametrize("strongest, under, minutes", [(1, 0.1, 23), (1, 0.3, 70), (1, 0.4, 94), (1, 0.5, 120), (2, 0.5, 58), (3, 0.3, 23), (5, 0.5, 23), (10, 0.5, 11)])
def test_the_curve_between_slack_and_maximum_is_noaas(strongest, under, minutes):
    at = [m for m in range(181) if currents.between_slack_and_max(h(0), 0, h(3), strongest, h(m / 60)) <= under + 1e-9]
    assert 2 * max(at) == pytest.approx(minutes, abs=2)
    for m in range(181):                                             # the same way down to the next slack
        assert currents.between_slack_and_max(h(0), strongest, h(3), 0, h(3 - m / 60)) == pytest.approx(
            currents.between_slack_and_max(h(0), 0, h(3), strongest, h(m / 60)))


def test_the_examples_in_noaas_tables():
    """Page 269, example 1: slack 2:19, 3.2 kn of flood at 5:25; at 4:00 2.6 kn by its factor of 0.8 (given in tenths)."""
    assert currents.between_slack_and_max(h(0), 0, h(3), 1, h(5 / 3)) == pytest.approx(0.8, abs=0.05)
    assert currents.between_slack_and_max(h(0), 0, h(3.1), 3.2, h(1 + 41 / 60)) == pytest.approx(2.56, abs=0.16)


def test_between_two_maxima_without_a_slack():
    """3 kn of flood, easing to 1 kn and up again: never outside the two."""
    got = [currents.between_slack_and_max(h(0), 3, h(4), 1, h(t)) for t in (0, 1, 2, 3, 4)]
    assert got == pytest.approx([3, 3 - (1 - math.cos(math.pi / 4)), 2, 1 + (1 - math.cos(math.pi / 4)), 1])


def entries(t0, n):
    """Slack every 6 h from 01:30 UTC, 2 kn between, flood first: none of its entries at the end of a block."""
    out, t = [], datetime(2027, 2, 20, 1, 30, tzinfo=UTC)
    for k in range(200):
        v = (0.02, 2.0, -0.03, -2.0)[k % 4]                          # NOAA gives its slacks so, a little off 0
        if t0 <= t <= t0 + timedelta(minutes=30 * (n - 1)):
            out.append({"Time": t.strftime("%Y-%m-%d %H:%M"), "Velocity_Major": v, "meanFloodDir": 90, "meanEbbDir": 270, "Type": "slack" if abs(v) < 1 else "flood"})
        t += timedelta(hours=3)
    return out


def test_a_station_with_only_slack_and_maximum(predictions):
    asked, _ = predictions(entries)
    c = currents.station_value(TABLE, h(11.5))                       # 14:30: an hour after a slack
    assert c.speed_kn == pytest.approx(2 * math.sin(math.pi / 6), abs=0.01) and c.set_deg == 90
    ev = gates.events(currents.station_series(TABLE, h(0), h(24)), noaa=True)
    assert [e.t for e in ev if e.kind == "slack"] == [h(4.5), h(10.5), h(16.5), h(22.5)]
    assert all(e.kn == pytest.approx(2.0, abs=0.01) for e in ev[2:-1] if e.kind != "slack")


def test_a_station_with_only_slack_and_maximum_has_a_current_at_every_hour(predictions):
    """Its entries are hours apart: the hours around the end of a block belong between two of them as well."""
    predictions(entries)
    assert all(currents.station_value(TABLE, h(k / 2)) is not None for k in range(24 * 2 * 7))


def test_a_station_with_only_a_remark_has_no_current(predictions):
    predictions(remark="Currents are weak and variable")
    assert currents.station_value(NOAA, h(1)) is None and currents.flood_dir(NOAA, h(1)) is None


def test_a_station_whose_server_is_down_is_said_to_be_missing(predictions):
    _, missing = predictions()
    assert currents.station_value(NOAA, h(1)) is None
    assert missing == ["the tidal current predictions of the NOAA stations"]


def test_a_canadian_station_gives_speed_and_direction(predictions):
    predictions(chs=(lambda t: 4.5, lambda t: 310.0, lambda t: False))
    c = currents.station_value(CHS, h(1.1), 300)
    assert (c.speed_kn, c.set_deg, c.source) == (4.5, 310.0, "CHS Some Narrows (0.3 km by water)")
    assert currents.flood_dir(CHS, h(1)) is None                     # the feed names no flood or ebb


def test_a_gap_in_a_canadian_prediction_is_not_bridged(predictions):
    """No values from 05:00 to 11:00: hours from the last one, the current may run the other way."""
    predictions(chs=(lambda t: 6.0, lambda t: 310.0, lambda t: h(2) < t < h(8)))
    assert currents.station_value(CHS, h(2.1)).speed_kn == 6.0
    assert currents.station_value(CHS, h(5)) is None


def test_a_gap_in_a_noaa_prediction_is_not_bridged(predictions):
    full = noaa_rows(lambda t: 5.0)
    predictions(lambda t0, n: [r for r in full(t0, n) if not h(2) < datetime.strptime(r["Time"], "%Y-%m-%d %H:%M").replace(tzinfo=UTC) < h(8)])
    assert currents.station_value(NOAA, h(1.9)).speed_kn == 5.0
    assert currents.station_value(NOAA, h(5)) is None


def test_a_canadian_series_is_signed_by_its_strongest_current(predictions):
    """5 kn toward 300, then 2 kn toward 125: the second runs against the first."""
    predictions(chs=(lambda t: 5.0 if t < h(3) else 2.0, lambda t: 300.0 if t < h(3) else 125.0, lambda t: False))
    rows = currents.station_series(CHS, h(2.5), h(3.5))
    assert [(r[1], r[2]) for r in rows] == [(5.0, 300.0)] * 2 + [(-2.0, 125.0)] * 3


# ================================================================ which station, which source

@pytest.fixture
def waters(monkeypatch):
    """A narrow pass (its station at 48.0, radius 0.3 nm) and an open-water station 5 nm north of it."""
    jet, open_ = dict(NOAA, id="jet", name="The Pass"), dict(NOAA, id="open", name="The Channel", lat=48.08)
    monkeypatch.setattr(currents, "current_stations", lambda: [jet, open_])
    monkeypatch.setattr(currents, "_open", None)
    monkeypatch.setattr(gates, "narrow_stations", lambda: [("The Pass", jet, 556.0)])
    monkeypatch.setattr(water, "distance", lambda la, lo, lb, mo, limit: min(distance_m(la, lo, lb, mo), limit + 1))

    def nearest(items, la, lo, limit, ok=None, kind=None):
        d, s = min((distance_m(la, lo, s["lat"], s["lng"]), s) for s in items)
        return (d, s, d) if d <= limit else None
    monkeypatch.setattr(water, "nearest", nearest)
    monkeypatch.setattr(currents, "_noaa_series", lambda sid, b, *_: [(h(k / 2), 7.0 if sid == "jet" else 1.0, 90, 270) for k in range(9)])
    currents.pass_station.cache_clear()
    yield
    currents.pass_station.cache_clear()


def test_the_current_of_a_narrow_pass_stays_in_it(waters):
    assert currents.station_current(48.0, -123.0, h(1)).speed_kn == 7.0
    beside = currents.station_current(48.01, -123.0, h(1))           # 0.6 nm off: the channel's, though the pass is nearer
    assert beside.speed_kn == 1.0 and "The Channel" in beside.source


def test_behind_a_point_the_pass_is_not_near(waters, monkeypatch):
    """0.2 nm from the pass's station in a straight line, but farther than its radius by water."""
    assert currents.pass_station(48.0 + 0.2 / 60, -123.0) is not None
    currents.pass_station.cache_clear()
    monkeypatch.setattr(water, "distance", lambda *a: 700.0)
    assert currents.pass_station(48.0 + 0.2 / 60, -123.0) is None


def test_no_station_within_10_km_no_current(waters):
    assert currents.station_current(48.08 + 9900 / 111_195, -123.0, h(1)) is not None
    assert currents.station_current(48.08 + 10_100 / 111_195, -123.0, h(1)) is None


def test_the_model_first_then_the_station_point_by_point(waters, monkeypatch):
    model_ = currents.Current(h(1), 2.2, 10, "SSCOFS run 03-01 03z")
    monkeypatch.setattr(currents, "sscofs_currents", lambda q: [model_, None])
    a, b = currents.currents_at([(48.08, -123.0, h(1)), (48.08, -123.0, h(2))])
    assert a is model_ and b.source.startswith("NOAA The Channel")


@pytest.mark.parametrize("set_deg, course, along", [(90, 90, 3.0), (90, 270, -3.0), (90, 0, 0.0), (30, 330, 1.5), (350, 20, 3 * math.cos(math.pi / 6))])
def test_the_part_of_the_current_along_the_course(set_deg, course, along):
    assert currents.along_course(currents.Current(T0, 3.0, set_deg, ""), course) == pytest.approx(along, abs=1e-9)


def test_a_slack_exactly_on_a_predicted_time_is_listed_once():
    """Predictions are given to 0.01 kn, so 0.00 comes up: 2, 0, -2 kn is one slack, and so is 2, 0, 0, -2."""
    def slacks(*v):
        return [e.t for e in gates.events([(h(k / 2), x, 0.0) for k, x in enumerate(v)], noaa=True) if e.kind == "slack"]
    assert slacks(1, 2, 0, -2, -1) == [h(1)]
    assert slacks(-1, -2, 0, 2, 1) == [h(1)]
    assert len(slacks(1, 2, 0, 0, -2, -1)) == 1
