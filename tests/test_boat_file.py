"""A boat file in boats/: read as its owner wrote it, or refused with the setting named; and the speeds of its
tables. Every depth, bridge and time of a plan rests on it, and other owners write their own."""
import math
import re

import pytest

from tools import boat, polar

FILE = boat.BOATS_DIR / "Tartan 4100.md"
TEXT = FILE.read_text(encoding="utf-8")


@pytest.fixture
def written(tmp_path):
    """written(old, new, ...): the Tartan's file with each old text replaced once by the new one, read."""
    def read(*changes):
        text = TEXT
        for old, new in zip(changes[::2], changes[1::2]):
            assert old in text, old
            text = text.replace(old, new, 1)
        f = tmp_path / "Test.md"
        f.write_text(text, encoding="utf-8")
        return boat.read(f)
    return read


def row(name):
    """The row of a setting at the top of the file."""
    return re.search(rf"^\| {name} \|.*$", TEXT, re.M)[0]


# ---------------------------------------------------------------- the Tartan's own file

def test_the_tartans_settings(the_boat):
    b = the_boat
    assert (b.name, b.boat_type, b.length_ft, b.fuel_type) == ("Chance (Tartan 4100)", "sailboat", 41.25, "diesel")
    assert (b.motor_speed_kn, b.sail_configuration, b.downwind_safety_angle_deg) == (6, 1, 30)
    assert b.has_polar and not b.power and not b.constant
    assert b.header() == '"Chance" · draft 6 ft · air draft 65 ft · 130% genoa and main sail, no spinnaker.'


@pytest.mark.parametrize("number", [1, 2])
def test_every_speed_of_the_tables_as_written(number):
    """Read here a second time, straight from the text: each number at its own angle and wind."""
    section = TEXT.split(f"### Sail Configuration {number}\n")[1].split("###")[0]
    table = [[c.strip(" °kn") for c in l.strip("|").split("|")] for l in section.splitlines() if re.match(r"\| (True|Beat|\d)", l)]
    winds = [float(w) for w in table[0][1:]]
    p = polar.load(boat.with_sails(boat.read(FILE), number))
    assert len(table) == {1: 11, 2: 12}[number] and winds == [6, 8, 10, 12, 14, 16, 20]
    for name, *values in table[1:]:
        for w, v in zip(winds, map(float, values)):
            got = p.beat_angle(w) if name == "Beat angle" else p.speed(p.beat_angle(w), w) if name == "Beat speed" else p.speed(float(name), w)
            assert got == pytest.approx(v), (name, w)


# ---------------------------------------------------------------- between and beyond the table's numbers

def test_between_the_numbers(the_boat):
    p = polar.load(the_boat)
    assert p.speed(100, 12) == pytest.approx((7.72 + 7.48) / 2)          # half way from 90° to 110°
    assert p.speed(90, 13) == pytest.approx((7.72 + 8.06) / 2)           # half way from 12 to 14 kn
    assert p.beat_angle(7) == pytest.approx((44 + 41.5) / 2)


def test_beyond_the_numbers(the_boat):
    p = polar.load(the_boat)
    assert p.speed(90, 3) == pytest.approx(5.53 / 2) and p.speed(90, 0) == 0     # light air: in proportion
    assert p.speed(90, 45) == p.speed(90, 20) == 8.72                            # strong wind: held
    assert p.speed(20, 12) == 6.66 and p.speed(180, 12) == 6.16                  # beat angle, 150°
    assert p.speed(-90, 12) == p.speed(90, 12)
    assert p.speed(20, 7) == p.speed(p.beat_angle(7), 7)                         # between two winds, at that wind's own beat angle


def test_never_a_jump_in_speed(the_boat):
    p = polar.load(the_boat)
    for tws in (0.5, 5.9, 6, 11, 19.9, 20, 30):
        v = [p.speed(a, tws) for a in range(0, 181)]
        assert min(v) > 0 and max(abs(a - b) for a, b in zip(v, v[1:])) < 0.15


def test_without_a_table_one_speed(written):
    b = written("| sail_configuration | 1 |", "| sail_configuration |  |")
    p = polar.load(b)
    assert not b.has_polar and b.max_true_wind_angle_deg == 150 and p.beat_angle(12) == 45
    assert [p.speed(a, 12) for a in (45, 90, 150)] == [5, 5, 5] and p.speed(90, 3) == 2.5


def test_a_spreadsheet_that_is_missing(written):
    b = written("| sail_configuration | 1 |", "| sail_configuration |  |\n| polar_filename | gone.xlsx |")
    assert b.polar_missing == "gone.xlsx" and polar.load(b).speed(90, 12) == 5
    with pytest.raises(ValueError, match="polar file not found"):
        written("| sail_configuration | 1 |", "| sail_configuration |  |\n| polar_filename | gone.xlsx |",
                "| avg_speed_under_sail_no_polar | 5 |", "| avg_speed_under_sail_no_polar |  |")


# ---------------------------------------------------------------- other owners' files

def test_the_depths_and_heights_follow_the_file(written):
    b = written("| draft_ft | 6 |", "| draft_ft | 7.5 |", "| depth_margin_ft | 11 |", "| depth_margin_ft | 9 |",
                "| anchorage_margin_ft | 4 |", "| anchorage_margin_ft | 3 |", "| pass_margin_ft | 6 |", "| pass_margin_ft | 5 |",
                "| air_draft_ft | 65 |", "| air_draft_ft | 48.5 |")
    assert (b.min_depth_ft, b.anchor_depth_ft, b.pass_depth_ft, b.air_draft_ft) == (16.5, 10.5, 12.5, 48.5)


def test_words_and_old_names(written):
    assert written("| boat_type | sailboat |", "| boat_type | Motorboat |").power
    assert written("| fuel_type | diesel |", "| fuel_type | Gasoline |").fuel_type == "gasoline"
    assert written("| fuel_type | diesel |", "| fuel_type | |\n| polar_speed_factor | 0.9 |").fuel_type == ""       # retired: ignored
    old = written("| sail_configuration | 1 |", "| sail_configuration |  |", "| avg_speed_under_sail_no_polar | 5 |", "| fixed_speed_kn | 5.5 |",
                  "| depth_margin_ft | 11 |", "| min_depth_ft | 20 |", "| light_air_kn | 6 |", "| max_true_wind_angle_deg | 160 |")
    assert (old.avg_speed_under_sail_no_polar, old.min_depth_ft, old.max_true_wind_angle_deg) == (5.5, 20, 160)


@pytest.mark.parametrize("old, new, said", [
    ("| draft_ft |", "| draught_ft |", "unknown setting 'draught_ft'"),
    ("| draft_ft | 6 |", "| draft_ft | 6 ft |", "draft_ft must be a number"),
    ("| boat_type | sailboat |", "| boat_type | raft |", "boat_type must be"),
    ("| fuel_type | diesel |", "| fuel_type | coal |", "fuel_type must be"),
    ("| Setting | Value | What", "| Name | Value | What", "no settings table"),
    ("| sail_configuration | 1 |", "| sail_configuration | 3 |", "not filled in yet"),
    ("| sail_configuration | 1 |", "| sail_configuration | 1.5 |", "is not there"),
    ("| sail_configuration | 1 |", "| sail_configuration | 0 |", "sail_configuration must be more than 0"),
    ("| sail_configuration_above | 1 |", "| sail_configuration_above | 1.5 |", "must be a sail configuration that is filled in"),
    ("| sail_configuration_above | 1 |", "| sail_configuration_above | 1 |\n| max_gust_kn | 40 |", "max_gust_kn is there twice"),
    ("### Sail Configuration 2", "### Sail Configuration 1", "is there twice"),
    ("### Sail Configuration 2", "### Sail Configuration 2: spinnaker", "nothing else"),
    ("| sail_configuration_above | 1 |", "", "it needs sail_configuration_above"),
    ("| sail_configuration_above | 1 |", "| sail_configuration_above | 2 |", "must be a sail configuration that is filled in"),
    ("| downwind_safety_angle_deg | 30 |", "| downwind_safety_angle_deg | 90 |", "from 0 to less than 90"),
    ("| downwind_safety_angle_deg | 30 |", "| gybe_angle | 30 |", "unknown setting 'gybe_angle'"),
    ("| Beat speed | 4.69 | 5.53 | 6.28 | 6.66 | 6.85 | 6.98 | 7.02 |", "", "needs the rows"),
    ("| 6 kn | 8 kn |", "| 8 kn | 6 kn |", "grow from left to right"),
    ("| 90° | 5.53 | 6.58 |", "| 90° | 5.53 |  |", "is not a number"),
])
def test_a_mistake_is_refused_and_named(written, old, new, said):
    with pytest.raises(ValueError, match=said):
        written(old, new)


def test_no_speed_at_all(written):
    with pytest.raises(ValueError, match="give a sail_configuration"):
        written("| sail_configuration | 1 |", "| sail_configuration | |", "| avg_speed_under_sail_no_polar | 5 |", "| avg_speed_under_sail_no_polar | |")


def test_a_command_says_what_is_wrong_and_stops(tmp_path):
    f = tmp_path / "Test.md"
    f.write_text(TEXT.replace("| draft_ft | 6 |", "| draft_ft | -6 |"), encoding="utf-8")
    with pytest.raises(SystemExit, match="Test.md: draft_ft must be more than 0, not -6"):
        boat.chosen(str(f))


# ---------------------------------------------------------------- numbers that cannot be

@pytest.mark.parametrize("setting", ["draft_ft", "air_draft_ft", "depth_margin_ft", "anchorage_margin_ft", "pass_margin_ft",
                                     "length_ft", "motor_speed_kn", "avg_speed_under_sail_no_polar", "beat_angle_deg", "light_air_kn"])
@pytest.mark.parametrize("value", ["-6", "nan", "inf"])
def test_a_number_that_cannot_be(written, setting, value):
    """A depth that is not a number compares as neither deep nor shallow, a negative one as deep enough."""
    with pytest.raises(ValueError, match=setting):
        written(row(setting), f"| {setting} | {value} |")


@pytest.mark.parametrize("setting, allowed", [("draft_ft", False), ("air_draft_ft", False), ("motor_speed_kn", False), ("length_ft", False),
                                              ("avg_speed_under_sail_no_polar", False), ("depth_margin_ft", True), ("light_air_kn", True)])
def test_nothing_where_it_can_be(written, setting, allowed):
    change = row(setting), f"| {setting} | 0 |"
    if allowed:
        assert getattr(written(*change), setting) == 0
    else:
        with pytest.raises(ValueError, match=setting):
            written(*change)


@pytest.mark.parametrize("setting, slip", [("length_ft", 4125), ("draft_ft", 60), ("air_draft_ft", 650), ("depth_margin_ft", 110),
                                          ("anchorage_margin_ft", 400), ("pass_margin_ft", 66), ("motor_speed_kn", 20.1),
                                          ("avg_speed_under_sail_no_polar", 20.1), ("light_air_kn", 60)])
def test_a_number_no_boat_has(written, setting, slip):
    """Possible, but not real: a digit too many. A deep draft would only lose routes, a speed too high the daylight."""
    with pytest.raises(ValueError, match=f"{setting}: .*not realistic"):
        written(row(setting), f"| {setting} | {slip} |")


@pytest.mark.parametrize("draft, air, length, speed", [(0.7, 20, 14, 3), (6, 65, 41.25, 6), (13, 150, 110, 12), (3, 12, 40, 45)])
def test_a_real_boat_is_never_refused(written, draft, air, length, speed):
    """A sailing dinghy, the Tartan, a very large yacht, a fast motorboat."""
    b = written("| boat_type | sailboat |", "| boat_type | powerboat |" if speed > 20 else "| boat_type | sailboat |", row("draft_ft"), f"| draft_ft | {draft} |", row("air_draft_ft"), f"| air_draft_ft | {air} |",
                row("length_ft"), f"| length_ft | {length} |", row("motor_speed_kn"), f"| motor_speed_kn | {speed} |")
    assert (b.draft_ft, b.air_draft_ft, b.length_ft, b.motor_speed_kn) == (draft, air, length, speed)


@pytest.mark.parametrize("kind", ["sailboat", "powerboat"])
@pytest.mark.parametrize("setting", ["draft_ft", "air_draft_ft"])
@pytest.mark.parametrize("empty", [True, False])
def test_no_draft_or_air_draft_is_never_assumed(written, kind, setting, empty):
    """The user, 2026-12-31: another boat's draft or mast height would put her aground or into a bridge."""
    with pytest.raises(ValueError, match=f": {setting} is missing"):
        written("| boat_type | sailboat |", f"| boat_type | {kind} |", row(setting) + "\n", f"| {setting} |  |\n" if empty else "")


def test_an_old_files_minimum_depth_under_the_draft(written):
    with pytest.raises(ValueError, match="less than the draft; give depth_margin_ft"):
        written("| depth_margin_ft | 11 |", "| min_depth_ft | 5 |")


def test_a_setting_given_twice(written):
    with pytest.raises(ValueError, match="draft_ft is there twice"):
        written(row("draft_ft"), row("draft_ft") + "\n| draft_ft | 3 |")


@pytest.mark.parametrize("old, new, said", [
    ("| 90° | 5.53 | 6.58 | 7.31 | 7.72", "| 90° | 5.53 | 6.58 | 7.31 | -7.72", "speed"),
    ("| 90° | 5.53 | 6.58 | 7.31 | 7.72", "| 90° | 5.53 | 6.58 | 7.31 | nan", "not a number"),
    ("| 90° | 5.53 | 6.58 | 7.31 | 7.72", "| 90° | 5.53 | 6.58 | 7.31 | 20.1", "not realistic"),
    ("| Beat speed | 4.69", "| Beat speed | 469", "not realistic"),
    ("| 16 kn | 20 kn |", "| 16 kn | 200 kn |", "not realistic"),
    ("| max_gust_kn | 20 |", "| max_gust_kn | 200 |", "max_gust_kn"),
    ("| 90° | 5.53", "| 900° | 5.53", "angle"),
    ("| 75° | 5.64", "| 90° | 5.64", "twice"),
    ("| Beat angle | 44°", "| Beat angle | 144°", "Beat angle"),
    ("| Beat speed | 4.69", "| Beat speed | 0", "speed"),
    ("| max_true_wind_kn | 15 |", "| max_true_wind_kn | -15 |", "max_true_wind_kn"),
    ("| Beat angle | 44°", "| Beat angle | 90°", "less than 90"),
    ("| 75° | 5.64", "| 90.0 | 5.64", "twice"),
    ("| 6 kn | 8 kn |", "| 0 kn | 8 kn |", "wind speed must be more than 0"),
])
def test_a_speed_table_that_cannot_be(written, old, new, said):
    with pytest.raises(ValueError, match=said):
        written(old, new)


# ---------------------------------------------------------------- a polar spreadsheet

SHEET = [("My boat",), ("TWA / TWS", 6, 10), ("Beat angle (TWA)", 45, 40), ("Beat speed", 4, 5), (None,),
         ("Boat speed (kt) by true wind angle",), (90, 5, 7), (150, 4, 6), ("Notes", "none"), (20, 1, 1)]


def test_a_spreadsheets_polar():
    p = polar.from_rows(SHEET, 150, "p.xlsx")
    assert (p.speed(90, 8), p.speed(120, 10), p.beat_angle(8), p.speed(30, 6)) == (6, 6.5, 42.5, 4) and len(p.rows) == 2


@pytest.mark.parametrize("i, new, said", [
    (1, ("Wind", 6, 10), 'no row "TWA / TWS"'), (3, ("Speed", 4, 5), 'no row "Beat speed"'), (5, (None,), "no row"),
    (1, ("TWA / TWS", 10, 6), "grow"), (1, ("TWA / TWS", 0, 6), "more than 0"), (1, ("TWA / TWS",), "wind speeds"),
    (2, ("Beat angle (TWA)", 45, 95), "less than 90"), (3, ("Beat speed", 4, 0), "more than 0"), (3, ("Beat speed", 4, None), "not a number"),
    (6, (90, 5, -7), "more than 0"), (6, (90, 5, 70), "not realistic"), (1, ("TWA / TWS", 6, 1000), "at most 60"), (6, (90, 5, "x"), "not a number"), (6, (90, 5), "1 values for 2"), (6, (190, 5, 7), "at most 180"),
    (7, (90, 4, 6), "twice"), (6, ("none",), "no speeds")])
def test_a_spreadsheet_that_cannot_be(i, new, said):
    with pytest.raises(ValueError, match=said):
        polar.from_rows(SHEET[:i] + [new] + SHEET[i + 1:], 150, "p.xlsx")


def test_a_table_for_one_wind_speed():
    p = polar.Polar([10], [40], [5], [(90, [7]), (150, [6])])
    assert [p.speed(90, w) for w in (5, 10, 20)] == [3.5, 7, 7]


def test_a_powerboat(written):
    b = written("| boat_type | sailboat |", "| boat_type | powerboat |", "| motor_speed_kn | 6 |", "| motor_speed_kn | 14 |")
    p = polar.load(b)
    assert written("| boat_type | sailboat |", "| boat_type | powerboat |", row("beat_angle_deg"), "| beat_angle_deg | -1 |").power    # ignored for her
    assert b.constant and not b.sail_configurations and {p.speed(a, w) for a in (0, 90, 180) for w in (0, 12, 40)} == {14}
    with pytest.raises(ValueError, match="cruising speed"):
        written("| boat_type | sailboat |", "| boat_type | powerboat |", row("motor_speed_kn") + "\n", "")


def test_the_reason_a_configuration_is_changed(the_boat):
    s = the_boat.sail_configurations[2]                                   # up to 15 kn, gusts of 20
    assert [s.too_much(*w) for w in ((15, 20), (15, None), (15.1, 10), (10, 20.1))] == ["", "", "wind over 15 kn", "gusts over 20 kn"]
    assert the_boat.sails.too_much(50, 70) == "" and math.isfinite(the_boat.min_depth_ft)
