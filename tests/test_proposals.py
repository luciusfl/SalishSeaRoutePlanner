"""The departure proposed and the window under the plan, with a made-up passage: what it takes, what the wind does and
which hours are ruled out are given for each departure, so the right answer follows from the written rules
(instructions/Planning.md, "Proposed departure"). The day: 1 March 2027 off Seattle, sunrise about 06:49, sunset 17:57 PST."""
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest

from tools import gates, route, settings
from tools.common import LOCAL_TZ

DAY = date(2027, 3, 1)
WPS = [route.Waypoint(47.60, -122.45, "Alki"), route.Waypoint(47.90, -122.45, "North End")]


def at(hh, mm=0, day=1):
    return datetime(2027, 3, day, hh, mm, tzinfo=LOCAL_TZ).astimezone(UTC)


def clock(t):
    return t.astimezone(LOCAL_TZ).strftime("%H:%M")


@pytest.fixture
def cfg(the_boat):
    return settings.Settings(the_boat)


@pytest.fixture
def passage(monkeypatch):
    """passage(hours=f, tws=f, gust=f, bridge=f, shoal=f, gate=f): each f(local hour of the departure, as 9.5)."""
    def use(hours=lambda d: 5.0, tws=lambda d: 10.0, gust=lambda d: 12.0, bridge=lambda d: False, shoal=lambda d: False, gate=None, now=at(0), beyond=99):
        def timed(cfg, wps, d):
            h = (d - at(0)) / timedelta(hours=1)
            if h > beyond:
                raise SystemExit("beyond the forecast")
            n = hours(h)
            return [route.Leg(*WPS, 0.0, 18.0, steps=[route.Step(47.6 + 0.3 * k / 4, -122.45, d + timedelta(hours=n * k / 4), 4.5, tws=tws(h), gust=gust(h),
                                                                 sog=18 / n, dt_h=n / 4) for k in range(4)])]
        left = lambda ls: (ls[0].steps[0].t - at(0)) / timedelta(hours=1)
        monkeypatch.setattr(route, "timed", timed)
        monkeypatch.setattr(route, "now_utc", lambda: now)
        monkeypatch.setattr(route, "official_gales", lambda ls: [])
        monkeypatch.setattr(route, "_bridges_low", lambda b, br, ls: ["Test Bridge at 10:00 (-2.0 ft)"] if bridge(left(ls)) else [])
        monkeypatch.setattr(route, "shallow_pass_check", lambda b, ls: [
            {"name": "Test Pass", "ok": not shoal(left(ls)), "t0": ls[0].steps[1].t, "at": 1.0, "least": 8.5, "tide_need": 1.5, "spans": [(at(8), at(12))]}])
        monkeypatch.setattr(route, "critical_passes", lambda ls: [] if gate is None else [gate(ls)])
        monkeypatch.setattr(gates, "along_route", lambda steps: [])
        monkeypatch.setattr(gates, "station_of", lambda name: {"lat": 47.7, "lng": -122.45})
        return timed
    return use


def propose(cfg, **change):
    return route.propose_departure(replace(cfg, **change), WPS, DAY)


# ================================================================ the one proposed

def test_the_fastest_of_equally_safe_ones(passage, cfg):
    passage(hours=lambda d: 4.0 if 9.9 < d < 10.1 else 5.0)
    d, note, warn, _ = propose(cfg)
    assert clock(d) == "10:00" and warn is None and note == "Proposed departure 10:00: the fastest that arrives before sunset."


def test_all_alike_the_first_full_hour_after_sunrise(passage, cfg):
    passage()
    assert clock(propose(cfg)[0]) == "07:00"


def test_not_in_the_past(passage, cfg):
    passage(now=at(9, 30))
    assert clock(propose(cfg)[0]) == "10:00"
    passage(now=at(23))
    assert propose(cfg)[:3] == (None, None, None)


def test_safety_before_speed_and_why(passage, cfg):
    passage(hours=lambda d: 4.0 if d < 8 else 5.0, tws=lambda d: 25.0 if d < 8 else 10.0)
    d, note, warn, _ = propose(cfg)
    assert clock(d) == "08:00" and warn is None
    assert "the safest of the day, arriving before sunset: leaving at 07:00 is faster but meets wind up to 25 kn" in note


@pytest.mark.parametrize("what, words", [("bridge", "too little room under Test Bridge"), ("shoal", "Test Pass too shallow")])
def test_the_impossible_is_passed_over_and_named(passage, cfg, what, words):
    passage(hours=lambda d: 4.0 if d < 9 else 5.0, **{what: lambda d: d < 9})
    d, note, warn, _ = propose(cfg)
    assert clock(d) == "09:00" and warn is None and words in note


def test_every_one_unsafe_is_warned_of(passage, cfg):
    passage(gust=lambda d: 30.0)
    d, note, warn, _ = propose(cfg)
    assert warn == "No departure on Mon 01 Mar avoids every safety factor: the proposed 07:00 meets gusts of 25 kn or more (30 kn)."


def test_none_possible_still_gives_one_with_a_warning(passage, cfg):
    passage(shoal=lambda d: True)
    d, note, warn, _ = propose(cfg)
    assert clock(d) == "07:00" and warn == ("No departure on Mon 01 Mar can make the passage: leaving at 07:00, Test Pass too shallow. "
                                            "The Notes give the ways through.")
    passage(bridge=lambda d: True)
    assert propose(cfg)[2].endswith("See Bridge Height for the room under it.")


def test_none_possible_by_the_least_current_at_the_critical_pass(passage, cfg):
    """Up to 1 kn counts as slack (the user, 2026-12-26): of 0.9, 0.5 and more, the fastest with at most 1 kn."""
    kn = {7: 4.0, 8: 0.9, 9: 0.5}
    g = lambda ls: {"name": "The Narrows", "t": ls[0].steps[1].t.isoformat(), "miss": 50.0, "slack": None, "kn": kn.get(ls[0].steps[0].t.astimezone(LOCAL_TZ).hour, 3.0)}
    passage(hours=lambda d: {7: 3.0, 8: 4.0}.get(d, 5.0), shoal=lambda d: True, gate=g)
    d, note, _, _ = propose(cfg)
    assert clock(d) == "08:00" and "50 min from slack, 0.9 kn of current" in note


def test_beyond_the_forecast_nothing_is_made_up(passage, cfg):
    passage(beyond=8.5, hours=lambda d: 5.0 - d / 10)
    assert clock(propose(cfg)[0]) == "08:00"
    passage(beyond=0)
    assert propose(cfg)[:3] == (None, None, None)


def test_timed_to_the_slack_of_a_critical_pass(passage, cfg, monkeypatch):
    """The pass is reached 1.5 h after leaving; slack at 11:40: of the hours 10:00 is 10 min off, so 10:10 is tried and taken."""
    slack = at(11, 40)
    def gate(ls):
        t = ls[0].steps[0].t + timedelta(hours=1.5)
        return {"name": "The Narrows", "t": t.isoformat(), "miss": abs((t - slack).total_seconds()) / 60, "slack": slack.isoformat(), "kn": 1.0}
    passage(hours=lambda d: 6.0, gate=gate)
    monkeypatch.setattr(gates, "along_route", lambda steps: [{"name": "The Narrows", "slacks": [slack.isoformat()]}])
    d, note, warn, _ = propose(cfg)
    assert clock(d) in ("10:00", "10:10") and warn is None and "min from slack (11:40)" in note
    assert clock(d) == "10:10" and "The Narrows at 11:40, 0 min from slack" in note


def test_the_passing_time_moves_with_the_departure(passage, cfg, monkeypatch):
    """Each hour later the way to the pass takes a quarter of an hour more: for slack at 11:40 she leaves at 09:35
    (1 h 30 + 39 min underway: there at 11:44, within the 5 min aimed for), not at 10:10 as by the time from 07:00."""
    slack = at(11, 40)
    def gate(ls):
        d = ls[0].steps[0].t
        t = d + timedelta(hours=1.5) + (d - at(7)) / 4
        return {"name": "The Narrows", "t": t.isoformat(), "miss": abs((t - slack).total_seconds()) / 60, "slack": slack.isoformat(), "kn": 1.0}
    passage(hours=lambda d: 6.0, gate=gate)
    monkeypatch.setattr(gates, "along_route", lambda steps: [{"name": "The Narrows", "slacks": [slack.isoformat()]}])
    assert clock(propose(cfg)[0]) == "09:35"


# ================================================================ days too short

def test_in_the_light_before_safer_in_the_dark_but_not_into_a_gale():
    """The user's rule of 2026-12-27, for a day when no full hour arrives before sunset."""
    row = lambda h, **k: {"depart": at(h), "arrive": at(18), "minutes": 660, "after_sunset": 10.0, "twilight_min": 30.0, "tws_max": 10, "gust": 12, "passes": [],
                          "gates": [], "slack_miss": 0.0, "bridges_low": [], "gale_warn": [], "planned": False, "motor_nm": 0, **k}
    early, dark = row(6, tws_max=25, gust=30), row(8, after_sunset=120.0)          # weights 1 + 2 + 1 and 3
    assert route.rank_departures([early, dark], False) is dark and route.rank_departures([early, dark], False, light=True) is early
    assert route.rank_departures([{**early, "tws_max": 36}, dark], False, light=True) is dark



def test_at_sunrise_when_no_full_hour_arrives_before_sunset(passage, cfg):
    """11 h: from 07:00 it arrives at 18:00, 3 min after sunset; from sunrise (06:49) at 17:49."""
    passage(hours=lambda d: 11.0)
    d, note, warn, got = propose(cfg)
    assert at(6, 45) < d < at(6, 53) and "at sunrise, as no departure at a full hour after it arrives before sunset; arrives before sunset" in note
    assert got.daylight_sog == 0


def test_in_first_light_when_sunrise_is_too_late(passage, cfg):
    """11.5 h: from sunrise it arrives in twilight, 22 min after sunset; from first light (about 06:20) before it."""
    passage(hours=lambda d: 11.5)
    d, note, warn, _ = propose(cfg)
    assert at(6, 10) < d < at(6, 30) and "in first light, sunrise is at 06:50" in note and "arrives before sunset" in note


def test_motoring_just_enough_to_arrive_before_sunset(passage, cfg, monkeypatch):
    """13 h under sail fits nowhere: with the least motoring that brings it in, used for the whole plan."""
    real = passage()
    monkeypatch.setattr(route, "sunset_motoring", lambda cfg, wps, legs, d: {"sog": 2.7, "arrive": at(17, 30), "possible": True})
    def timed(cfg, wps, d):
        n = 10.9 if cfg.daylight_sog == 2.7 else 13.0
        ls = real(cfg, wps, d)
        for k, s in enumerate(ls[0].steps):
            s.t, s.dt_h = d + timedelta(hours=n * k / 4), n / 4
        return ls
    monkeypatch.setattr(route, "timed", timed)
    d, note, _, got = propose(cfg)
    assert got.daylight_sog == 2.7 and route.timed(got, WPS, d)[-1].end <= at(17, 58)
    d, note, _, got = propose(cfg, motor_sog=2.0)                 # the motoring asked for stays as asked
    assert got.daylight_sog == 0 and "none arrives before" in note


def test_night_sailing_keeps_the_hours(passage, cfg):
    passage(hours=lambda d: 13.0)
    d, note, warn, _ = propose(cfg, night_ok=True)
    assert clock(d) == "07:00" and warn is None and note.endswith("the fastest of the day.")


# ================================================================ the window under the plan

def window(cfg, timed, hh=9, **change):
    c = replace(cfg, **change)
    return route.departure_window(c, WPS, timed(c, WPS, at(hh)), at(hh))


def test_the_window_lists_what_arrives_before_sunset(passage, cfg):
    win = window(cfg, passage(hours=lambda d: 4.0 if d == 11 else 5.0))
    assert [clock(r["depart"]) for r in win["rows"]] == ["07:00", "08:00", "09:00", "10:00", "11:00", "12:00"]       # 13:00 arrives at 18:00
    tags = {k: [clock(r["depart"]) for r in win["rows"] if r.get(k)] for k in ("planned", "recommended", "fastest")}
    assert tags == {"planned": ["09:00"], "recommended": ["11:00"], "fastest": ["11:00"]} and not win["dark"]
    assert win["rows"][4]["sog"] == 4.5 and "Recommended 11:00: no critical pass to time; arrives 15:00, before sunset, 4 h 00 min underway." in win["summary"]


def test_the_window_leaves_out_what_cannot_be_done(passage, cfg):
    win = window(cfg, passage(bridge=lambda d: d == 8, shoal=lambda d: d == 10))
    assert [clock(r["depart"]) for r in win["rows"]] == ["07:00", "09:00", "11:00", "12:00"]


@pytest.mark.parametrize("what, words", [("shoal", "No departure on this day reaches Test Pass (charted 8.5 ft, needs a tide of at least +1.5 ft; too shallow 08:00–12:00)"),
                                         ("bridge", "No departure on this day passes under Test Bridge with room for the 65 ft air draft")])
def test_a_window_with_no_way_through(passage, cfg, the_boat, what, words):
    win = window(cfg, passage(**{what: lambda d: True}))
    assert win["rows"] == [] and words in route.none_text(the_boat, win) and words in route.window_lines(the_boat, win)[2]
    assert words in route.window_json(the_boat, win)["none_pass"]


def test_a_window_longer_than_the_day(passage, cfg, the_boat):
    win = window(cfg, passage(hours=lambda d: 14.0))
    assert win["dark"] and [clock(r["depart"]) for r in win["rows"]][0] == "07:00" and len(win["rows"]) == 11
    assert clock(next(r for r in win["rows"] if r["recommended"])["depart"]) == "07:00"                     # the least time after sunset
    lines = route.window_lines(the_boat, win)
    assert "The passage is longer than the daylight: none arrives before sunset." in lines and "After sunset" in lines[4]


def test_no_window_without_a_choice(passage, cfg, the_boat):
    assert window(cfg, passage(now=at(13))) is None and route.window_lines(the_boat, None) == [] and route.window_json(the_boat, None) is None


# ================================================================ the finished plan against its proposal

def test_a_proposal_holds_while_its_factors_do(passage, cfg):
    timed = passage(gust=lambda d: 30.0)
    d, _, warn, _ = propose(cfg)
    legs = timed(cfg, WPS, d)
    assert route.proposal_holds(cfg, legs, d, DAY) and route.final_warning(cfg, warn, legs, d, DAY) == warn
    legs[0].steps[-1].dt_h += 7                                   # found to have no room to tack: now after dark
    assert not route.proposal_holds(cfg, legs, d, DAY) and "arrives after dark" in route.final_warning(cfg, warn, legs, d, DAY)
    assert route.final_warning(cfg, "Another warning", legs, d, DAY) == "Another warning"


@pytest.mark.parametrize("prompt, asks", [
    ("Plan Shilshole to Kingston tomorrow. Propose departure time.", True), ("Recommend best departure time.", True), ("When should we leave?", True),
    ("We leave at 9:00. Recommend marinas to start with.", False), ("Plan a trip for tomorrow.", False), ("What is the best time to depart by 9 am?", False), (None, False)])
def test_whether_a_request_asks_for_the_time(prompt, asks):
    assert route.asks_departure(prompt) is asks
