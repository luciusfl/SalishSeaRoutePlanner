"""The boat and the choices of a plan: read once from the command line, then passed on. Two boats, or two
ways to plan the same passage, never change each other's answers."""
import itertools
from argparse import Namespace
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone

import pytest

from tools import boat, depth, polar, route, settings, wind
from tools.settings import Settings
from tools.units import feet_from_metres

T0 = datetime(2027, 6, 21, 17, tzinfo=timezone.utc)          # 10:00 PDT
A, B = route.Waypoint(47.70, -122.44, "A"), route.Waypoint(47.80, -122.44, "B")
POWER = "| Setting | Value |\n|---|---|\n| boat_type | powerboat |\n| draft_ft | 3 |\n| air_draft_ft | 12 |\n| motor_speed_kn | 12 |\n"


def args(**given):
    return Namespace(**{"boat": "Tartan 4100", "sails": None, "speed": None, "motor_below": None, "motor_speed": None,
                        "motor_sog": 0.0, "night_ok": False, "time_overhead": 0.0, **given})


@pytest.fixture
def powerboat(tmp_path):
    f = tmp_path / "Power.md"
    f.write_text(POWER, encoding="utf-8")
    return str(f)


# ---------------------------------------------------------------- from the command line

def test_without_options_the_boat_as_her_file_says():
    s = settings.from_args(args())
    assert s == Settings(s.boat) and s.boat.vessel_name == "Chance" and not s.boat.constant
    assert (s.boat.sail_configuration, s.motor_speed_kn) == (1, s.boat.motor_speed_kn)


def test_every_option_arrives():
    s = settings.from_args(args(motor_below=5.0, motor_speed=7.0, motor_sog=3.0, night_ok=True, time_overhead=10.0, sails=2))
    assert (s.motor_below, s.motor_speed_kn, s.motor_sog, s.night_ok, s.boat.sail_configuration) == (5.0, 7.0, 3.0, True, 2)
    assert s.time_overhead == pytest.approx(0.1)


@pytest.mark.parametrize("option, most", [("speed", 20), ("motor_speed", 20), ("motor_below", 60), ("motor_sog", 20), ("time_overhead", 200)])
def test_a_number_no_plan_can_have(option, most):
    for x in (-1.0, float("nan"), float("inf"), most + 1.0):
        with pytest.raises(SystemExit, match="--" + option.replace("_", "-")):
            settings.from_args(args(**{option: x}))
    settings.from_args(args(**{option: float(most)}))


def test_a_powerboat_may_be_faster(powerboat):
    assert settings.from_args(args(boat=powerboat, speed=25.0)).motor_speed_kn == 25
    with pytest.raises(SystemExit, match="--speed must be from 0.1 to 60"):
        settings.from_args(args(boat=powerboat, speed=61.0))


@pytest.mark.parametrize("given, kn", [({}, 12), ({"motor_speed": 9.0}, 9), ({"speed": 7.0}, 7), ({"speed": 7.0, "motor_speed": 9.0}, 7)])
def test_a_powerboat_has_one_speed_and_no_threshold(powerboat, given, kn):
    s = settings.from_args(args(boat=powerboat, motor_sog=2.0, motor_below=5.0, **given))
    assert (s.boat.motor_speed_kn, s.motor_speed_kn, s.motor_sog, s.motor_below, s.motor_speed) == (kn, kn, 0.0, None, None)


def test_what_cannot_be_is_refused(powerboat):
    for bad in (args(boat=powerboat, sails=1), args(sails=9), args(speed=0.0), args(boat="No such boat")):
        with pytest.raises(SystemExit):
            settings.from_args(bad)


def test_which_boat_file(monkeypatch, tmp_path):
    """--boat, else BOAT, else boat.txt, else the only file; several and none chosen: asked, never guessed."""
    for n in ("One", "Two"):
        (tmp_path / f"{n}.md").write_text(POWER, encoding="utf-8")
    monkeypatch.setattr(boat, "BOATS_DIR", tmp_path)
    monkeypatch.setattr(boat, "CHOICE_FILE", tmp_path / "boat.txt")
    monkeypatch.delenv("BOAT", raising=False)
    with pytest.raises(SystemExit, match="Several boat files"):
        boat.choose()
    boat.use("One")
    assert boat.choose()[0].stem == "One"
    monkeypatch.setenv("BOAT", "Two")
    assert boat.choose()[0].stem == "Two"
    assert boat.choose("One")[0].stem == "One"
    monkeypatch.delenv("BOAT")
    (tmp_path / "boat.txt").unlink()
    (tmp_path / "Two.md").unlink()
    assert boat.choose()[0].stem == "One"


# ---------------------------------------------------------------- never changed

def test_nobody_can_change_them(the_boat):
    s = Settings(the_boat)
    with pytest.raises(FrozenInstanceError):
        s.night_ok = True
    with pytest.raises(FrozenInstanceError):
        s.boat.draft_ft = 3.0


def test_other_sails_or_a_fixed_speed_make_another_boat(the_boat):
    fast, spinnaker = boat.at_speed(the_boat, 9.0), boat.with_sails(the_boat, 2)
    assert polar.load(fast).speed(90, 12) == 9.0 and spinnaker.max_true_wind_angle_deg == 180
    assert (the_boat.constant, the_boat.sail_configuration, the_boat.max_true_wind_angle_deg) == (False, 1, 150)


# ---------------------------------------------------------------- two plans in one run

@pytest.fixture
def sea(monkeypatch):
    """10 kn of wind on the beam, no current, no narrow pass."""
    monkeypatch.setattr(wind, "fetch", lambda *a, **k: None)
    monkeypatch.setattr(wind, "wind_at", lambda la, lo, t: wind.Wind(t, 10.0, 270.0, None, "HRRR"))
    monkeypatch.setattr(route, "plan_currents", lambda q: [None] * len(q))
    monkeypatch.setattr(route, "narrow_pass_at", lambda la, lo: "")
    monkeypatch.setattr(route, "pass_records", lambda: [])
    monkeypatch.setattr(route, "_TIMED", {})
    monkeypatch.setattr(route, "NO_ROOM", set())


def ways(b):
    return {"as she is": Settings(b), "5 kn": Settings(boat.at_speed(b, 5.0)), "10 kn": Settings(boat.at_speed(b, 10.0)),
            "10 % longer": Settings(b, time_overhead=0.1), "motored": Settings(b, motor_sog=20.0, motor_speed=9.0)}


def minutes(cfg):
    return (route.timed(cfg, [A, B], T0)[-1].end - T0) / timedelta(minutes=1)


def test_each_plan_has_its_own_times(sea, the_boat):
    w = ways(the_boat)
    got = {k: minutes(cfg) for k, cfg in w.items()}
    assert got["5 kn"] == pytest.approx(2 * got["10 kn"], abs=0.01)
    assert got["10 % longer"] == pytest.approx(1.1 * got["as she is"], abs=0.01)
    assert len({round(m, 2) for m in got.values()}) == len(w)
    assert got["motored"] == pytest.approx(got["10 kn"] * 10 / 9, abs=0.01)
    assert {k: minutes(cfg) for k, cfg in reversed(w.items())} == got       # asked again, in another order


def test_two_plans_side_by_side(sea, the_boat):
    w = ways(the_boat)
    alone = {k: minutes(cfg) for k, cfg in w.items()}
    route._TIMED.clear()
    with ThreadPoolExecutor(max_workers=5) as ex:
        assert dict(zip(w, ex.map(minutes, w.values()))) == alone


def test_a_departure_is_timed_once_for_the_same_settings(sea, the_boat, monkeypatch):
    n, build = itertools.count(), route.build_legs
    monkeypatch.setattr(route, "build_legs", lambda wps: (next(n), build(wps))[1])
    cfg = Settings(the_boat)
    for c in (cfg, Settings(the_boat), replace(cfg, night_ok=False)):
        route.timed(c, [A, B], T0)
    assert next(n) == 1


def test_motoring_in_light_wind_needs_no_speed_given(sea, the_boat):
    """--motor-below alone: at the boat file's motor speed (10 kn of wind here)."""
    b = replace(the_boat, motor_speed_kn=8.0)
    mode = lambda cfg: route.sail(cfg, polar.load(b), 10.0, 270.0, 0.0)[0]
    assert [mode(Settings(b, motor_below=w)) for w in (12.0, 10.0)] == ["motor", mode(Settings(b))]
    assert mode(Settings(b)) != "motor"
    assert minutes(Settings(b, motor_below=12.0)) == minutes(Settings(b, motor_below=12.0, motor_speed=8.0))
    assert minutes(Settings(b, motor_below=12.0, motor_speed=4.0)) > minutes(Settings(b, motor_below=12.0))


def test_a_powerboat_never_uses_a_polar(sea, tmp_path, monkeypatch):
    """Polars are for sailing yachts (the user, 2026-12-31): the tables and the spreadsheet left in a copied file are not
    even read, and she runs at her cruising speed in any wind, whatever its angle."""
    def never(*a, **k):
        raise AssertionError("a polar was used for a powerboat")
    f = tmp_path / "Power.md"
    f.write_text((boat.BOATS_DIR / "Tartan 4100.md").read_text(encoding="utf-8")
                 .replace("| boat_type | sailboat |", "| boat_type | powerboat |\n| polar_filename | polar.xlsx |")
                 .replace("| motor_speed_kn | 6 |", "| motor_speed_kn | 12 |"), encoding="utf-8")
    for what in ("Polar", "_read"):
        monkeypatch.setattr(polar, what, never)
    monkeypatch.setattr(boat, "read_sails", never)
    cfg = settings.from_args(args(boat=str(f)))
    p = polar.load(cfg.boat)
    assert {route.sail(cfg, p, tws, twd, 0.0)[0::4] for tws in (0, 3, 15, 40) for twd in (0, 40, 90, 180)} == {("motor", 12)}
    assert minutes(cfg) == pytest.approx(30, abs=0.1)                  # 6 nm


# ---------------------------------------------------------------- the depth of each boat

@pytest.fixture
def kept(monkeypatch):
    """kept(boat, in a pass's channel) -> (feet, metres from dangers) a course line is checked to keep."""
    def ask(b, channel):
        got = []
        monkeypatch.setattr(depth, "in_pass_channel", lambda *a: channel)
        monkeypatch.setattr(depth, "check_at", lambda *a: got.append(a[4:6]))
        depth.check_leg(47.6, -122.4, 47.7, -122.4, b)
        (m, buffer_m), = got
        return round(feet_from_metres(m), 6), buffer_m
    return ask


def test_the_depth_a_course_line_keeps(kept, the_boat):
    deeper = replace(the_boat, draft_ft=8.0)
    assert [kept(b, channel) for b in (the_boat, deeper) for channel in (False, True)] == [(17, 100), (12, 50), (19, 100), (14, 50)]


def test_a_pass_never_asks_for_more_than_open_water(kept, the_boat):
    assert kept(replace(the_boat, depth_margin_ft=3.0), True) == (9, 50)


def test_the_same_water_for_two_boats(monkeypatch, the_boat):
    """An area charted 5.4 m (18 ft) to 5.9 m (19 ft) deep: enough for 17 ft, too little for 20."""
    monkeypatch.setattr(depth, "in_pass_channel", lambda *a: False)
    monkeypatch.setattr(depth, "_area", None)
    monkeypatch.setattr(depth, "_in_salish_box", lambda *a: False)
    monkeypatch.setattr(depth, "_query_all", lambda *a, **k: {("enc_harbour", "coverage"): [1], ("enc_harbour", "depth"): [{"DRVAL1": 5.4, "DRVAL2": 5.9}]})
    monkeypatch.setattr(depth, "_covers", lambda feats, pts: bool(feats))
    boats = [the_boat, replace(the_boat, draft_ft=9.0)] * 20
    with ThreadPoolExecutor(max_workers=4) as ex:                          # legs are checked side by side
        got = [r.status for r in ex.map(lambda b: depth.check_leg(47.60, -122.45, 47.61, -122.45, b), boats)]
    assert got == ["PASS", "FAIL"] * 20
