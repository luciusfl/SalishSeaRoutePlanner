"""The boat: settings from a boat file in boats/ (e.g. "boats/Tartan 4100.md").

A boat file is Markdown. Its settings are a table whose first column is headed "Setting":

    | Setting | Value | What it means |
    |---|---|---|
    | vessel_name | Chance | The boat's name, shown on the plan |
    | model | Tartan 4100 | Make and model |
    | draft_ft | 6 | Depth of the keel below the waterline, in feet |
    | sail_configuration | 1 | ... |

The third column is for the reader; the planner reads the first two. An empty value keeps the
default. The setting names and their defaults are the fields of Boat below. The text around the
table is notes for the planner.

Which boat (the "active" boat), first match wins:
  1. --boat NAME on the command line of any tool (this run only);
  2. the BOAT environment variable;
  3. boat.txt in the project folder: one line, the boat file's name without .md. Not in git, so each
     owner keeps their own. Write it with:  uv run -m tools.boat --use "Tartan 4100"
  4. the only boat file in boats/.

Her speed under sail is in the file's sail configurations, one section each at its end: a heading
"### Sail Configuration 1", a line that says which sails, a small settings table (downwind_safety_angle_deg:
how far she stays off dead downwind, 0 = she may sail it; max_true_wind_kn, max_gust_kn: the most wind for
these sails, sail_configuration_above: the sails for more) and the speed table (a column per true wind speed,
rows "Beat angle", "Beat speed" and one per true wind angle). sail_configuration names the one to plan with
(route.py --sails N: another for one plan). A configuration with an empty speed table is not filled in yet.
A polar spreadsheet beside the file (polar_filename, polar_sheet_name; see polar.py) works in their place.

Without a speed table, avg_speed_under_sail_no_polar (knots) is the boat speed on every point of sail between
beat_angle_deg and downwind_safety_angle_deg off dead downwind, scaled down linearly below light_air_kn. With a
speed table these are ignored, unless a polar spreadsheet is not found: then the boat sails at that speed
(polar_missing says so, and the plan has a note).

A powerboat (boat_type "powerboat"): she runs at motor_speed_kn, her cruising speed, straight along every
course whatever the wind and waves: no polar, no tacks or gybes. The settings for sailing are ignored.
New boat: copy a boat file (e.g. boats/Tartan 4100.md) to boats/<Boat name>.md and change its values.

CLI:  uv run -m tools.boat                  the active boat, why it is active, and its settings
      uv run -m tools.boat --list           all boat files, the active one marked
      uv run -m tools.boat --use NAME       make NAME the active boat (writes boat.txt)
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from dataclasses import dataclass, field, fields, replace
from pathlib import Path

from .common import PROJECT_DIR, utf8_console

BOATS_DIR = PROJECT_DIR / "boats"
CHOICE_FILE = PROJECT_DIR / "boat.txt"


@dataclass
class Sails:
    """A sail configuration of the boat file: which sails, and how fast she sails with them."""
    number: int
    description: str = ""              # "130% genoa and main sail, no spinnaker"
    downwind_safety_angle_deg: float | None = None    # None: the boat's own
    max_true_wind_kn: float | None = None      # more wind than this, or stronger gusts: the sails of
    max_gust_kn: float | None = None           # sail_configuration_above, to the end of the passage
    sail_configuration_above: int | None = None
    tws: list[float] = field(default_factory=list)    # the table's true wind speeds; empty: not filled in yet
    beat_angles: list[float] = field(default_factory=list)
    beat_speeds: list[float] = field(default_factory=list)
    rows: list[tuple[float, list[float]]] = field(default_factory=list)   # (true wind angle, speed per wind speed)

    @property
    def name(self) -> str:
        return f"Sail Configuration {self.number}"

    def too_much(self, tws: float, gust: float | None) -> str:
        """Why these sails must come down in this wind ("wind over 15 kn", "gusts over 20 kn"), else ""."""
        if self.max_true_wind_kn is not None and tws > self.max_true_wind_kn:
            return f"wind over {self.max_true_wind_kn:g} kn"
        if self.max_gust_kn is not None and gust is not None and gust > self.max_gust_kn:
            return f"gusts over {self.max_gust_kn:g} kn"
        return ""


@dataclass
class Boat:
    file: Path
    vessel_name: str = ""              # the boat's own name ("Chance")
    model: str = ""                    # make and model ("Tartan 4100")
    boat_type: str = "sailboat"        # or "powerboat": motor_speed_kn all the way, the settings for sailing ignored
    length_ft: float | None = None     # length over all: a park's mooring buoys take boats up to a length
    draft_ft: float = 6.0
    air_draft_ft: float = 65.0
    sail_configuration: int | None = None  # the number of the sail configuration in use
    polar_filename: Path | None = None     # in its place: a spreadsheet with the polar table (see polar.py for its layout)
    polar_sheet_name: str = ""
    avg_speed_under_sail_no_polar: float | None = None   # knots: when there is no polar (or it is not found)
    beat_angle_deg: float = 45.0       # fixed speed only; a speed table has its own beat angles
    downwind_safety_angle_deg: float = 30.0  # this far off dead downwind she gybes; 0: she may sail dead downwind
    light_air_kn: float = 6.0          # fixed speed only: scaled down linearly below this TWS
    depth_margin_ft: float = 11.0      # every course line: under the keel at MLLW (min_depth_ft)
    anchorage_margin_ft: float = 4.0   # anchorage: under the keel at the lowest predicted low water
    pass_margin_ft: float = 6.0        # narrow pass (stored line and its channel): under the keel at MLLW
    motor_speed_kn: float = 6.0        # under motor: always in a narrow pass, elsewhere where the plan motors
    fuel_type: str = ""                # "diesel" or "gasoline": which marinas can refuel her
    notes: str = field(default="", repr=False)
    sail_configurations: dict[int, Sails] = field(default_factory=dict, repr=False)   # every one in the file
    polar_missing: str = ""            # the polar file named but not found (the fixed speed is used)
    constant: bool = False             # one speed whatever the wind (route.py --speed, a powerboat): no loss to waves, headwind or light air

    @property
    def name(self) -> str:
        """As the plan names the boat: "Chance (Tartan 4100)", or the one that is given."""
        if self.vessel_name and self.model:
            return f"{self.vessel_name} ({self.model})"
        return self.vessel_name or self.model or self.file.stem

    @property
    def power(self) -> bool:
        return self.boat_type == "powerboat"

    @property
    def sails(self) -> Sails | None:
        """The sail configuration in use (None: a spreadsheet, or one average speed)."""
        return self.sail_configurations[self.sail_configuration] if self.sail_configuration else None

    @property
    def has_polar(self) -> bool:
        """Whether her speed under sail comes from a speed table."""
        return not self.constant and bool(self.sail_configuration or self.polar_filename)

    @property
    def max_true_wind_angle_deg(self) -> float:
        """The deepest angle to the true wind she sails: deeper, she gybes at it (180: never)."""
        return 180.0 - self.downwind_safety_angle_deg

    @property
    def min_depth_ft(self) -> float:
        """The water at MLLW every course line keeps: draft + depth margin (the user, 2026-12-26: the lowest
        tide recorded, 5 ft below MLLW, 1 ft of error in the prediction, 4 in the chart, 1 to spare)."""
        return self.draft_ft + self.depth_margin_ft

    @property
    def anchor_depth_ft(self) -> float:
        return self.draft_ft + self.anchorage_margin_ft

    @property
    def pass_depth_ft(self) -> float:
        """The depth at MLLW a stored line through a narrow pass must keep (draft + pass margin)."""
        return self.draft_ft + self.pass_margin_ft

    def header(self) -> str:
        """The boat as a plan's header names her: "“Chance” · draft 6 ft · … · 130% genoa and main sail, no spinnaker."
        (the user, 2026-12-26: the name in quotes, as boat names can be odd)."""
        name = f'"{self.vessel_name}"' if self.vessel_name else self.name
        how = (f"powerboat, {self.motor_speed_kn:g} kn" if self.power else
               ", ".join(x for x in (self.sails.description if self.sails else "",
                                     f"a fixed {self.avg_speed_under_sail_no_polar:g} kn" if self.constant else
                                     "" if self.has_polar else f"{self.avg_speed_under_sail_no_polar:g} kn under sail") if x))
        return " · ".join([name, f"draft {self.draft_ft:g} ft", f"air draft {self.air_draft_ft:g} ft"] + ([how + "."] if how else []))

    def summary(self) -> str:
        speed = (f"powerboat, cruises at {self.motor_speed_kn:g} kn" if self.power else
                 f"{self.sails.name}: {self.sails.description}" if self.sails and not self.constant else
                 f"polar {self.polar_filename.name} ({self.polar_sheet_name})"
                 if self.polar_filename else f"fixed {self.avg_speed_under_sail_no_polar:g} kn, beat {self.beat_angle_deg:g}°"
                 + (f" (polar {self.polar_missing} not found)" if self.polar_missing else ""))
        return (f"{self.name}: draft {self.draft_ft:g} ft, air draft {self.air_draft_ft:g} ft; {speed}; "
                f"min depth {self.min_depth_ft:g} ft")


BOAT_TYPES = {"sailboat": "sailboat", "sail": "sailboat", "powerboat": "powerboat", "power": "powerboat",
              "motorboat": "powerboat", "motor": "powerboat"}      # as written in the boat file -> boat_type
SAIL_ONLY = ("sail_configuration", "polar_filename", "polar_sheet_name", "avg_speed_under_sail_no_polar", "beat_angle_deg",
             "downwind_safety_angle_deg", "light_air_kn")          # ignored for a powerboat
TEXT_FIELDS = {"vessel_name", "model", "boat_type", "polar_filename", "polar_sheet_name", "fuel_type"}
FUEL_TYPES = ("diesel", "gasoline")
OLD_NAMES = {"fixed_speed_kn": "avg_speed_under_sail_no_polar"}   # boat files written before the rename
RETIRED = {"polar_speed_factor"}   # settings no longer used (the planner's own speed losses replaced it, 2026-12-18): ignored


def _cells(line: str) -> list[str]:
    return [c.strip().strip("`").strip() for c in line.strip().strip("|").split("|")]


SAILS_HEAD = re.compile(r"^#+\s*sail configuration\s+(\d+)\s*$", re.I)


SAILS_SETTINGS = ("downwind_safety_angle_deg", "max_true_wind_kn", "max_gust_kn", "sail_configuration_above")


def _number(where: str, text: str) -> float:
    try:
        return float(text.replace("°", "").replace("kn", "").strip())
    except ValueError:
        raise ValueError(f"{where}: {text!r} is not a number") from None


def read_sails(lines: list[str], file: str, default_safety: float) -> dict[int, Sails]:
    """The sail configurations of a boat file by number: each section from its heading to the next heading."""
    out: dict[int, Sails] = {}
    now, table = None, False
    for line in lines:
        if line.startswith("#"):
            m = SAILS_HEAD.match(line)
            if not m and re.match(r"#+\s*sail\s*config(?!urations\s*$)", line, re.I):
                raise ValueError(f'{file}: the heading "{line.strip("# ").strip()}" must be "Sail Configuration" and a '
                                 "number, nothing else")
            now, table = (Sails(int(m[1])) if m else None), False
            if now:
                if now.number in out:
                    raise ValueError(f"{file}: {now.name} is there twice")
                out[now.number] = now
            continue
        if now is None or not line.strip():
            continue
        if not line.lstrip().startswith("|"):
            if not now.description:
                now.description = line.strip().rstrip(".")
            continue
        head, *cells = _cells(line)
        key, where = head.lower(), f"{file}, {now.name}, {head}"
        if set(head) <= set("-: ") or key == "setting":
            continue
        if key == "true wind angle":
            now.tws, table = [_number(where, c) for c in cells], True
            if now.tws != sorted(set(now.tws)):
                raise ValueError(f"{file}, {now.name}: the wind speeds must grow from left to right")
        elif not table:
            if key not in SAILS_SETTINGS:
                raise ValueError(f"{file}, {now.name}: unknown setting {head!r}; known: {', '.join(SAILS_SETTINGS)}")
            if cells and cells[0]:
                setattr(now, key, _number(where, cells[0]))
        elif any(cells):
            vals = [_number(where, c) for c in cells]
            if len(vals) != len(now.tws):
                raise ValueError(f"{where}: {len(vals)} values for {len(now.tws)} wind speeds")
            if key == "beat angle":
                now.beat_angles = vals
            elif key == "beat speed":
                now.beat_speeds = vals
            else:
                now.rows.append((_number(where, head), vals))
    for s in out.values():
        if not (s.beat_angles or s.beat_speeds or s.rows):        # not filled in yet
            s.tws = []
            continue
        if not (s.beat_angles and s.beat_speeds and s.rows):
            raise ValueError(f"{file}, {s.name}: the speed table needs the rows Beat angle, Beat speed and the angles below them")
        if s.downwind_safety_angle_deg is None:
            s.downwind_safety_angle_deg = default_safety
        safety = s.downwind_safety_angle_deg
        if not 0 <= safety < 90:
            raise ValueError(f"{file}, {s.name}: downwind_safety_angle_deg must be from 0 to less than 90")
        if max(a for a, _ in s.rows) < 180 - safety:
            raise ValueError(f"{file}, {s.name}: she may sail down to {180 - safety:g}° to the wind, but the speed table "
                             f"ends at {max(a for a, _ in s.rows):g}°")
    for s in out.values():                                        # the sails for more wind, once all are read
        limited = lambda x: x.max_true_wind_kn is not None or x.max_gust_kn is not None
        if not s.tws or not limited(s):
            continue
        if s.sail_configuration_above is None:
            raise ValueError(f"{file}, {s.name}: with a most wind (max_true_wind_kn, max_gust_kn) it needs "
                             "sail_configuration_above, the sails for more wind")
        above = out.get(int(s.sail_configuration_above))
        if above is None or not above.tws or limited(above):
            raise ValueError(f"{file}, {s.name}: sail_configuration_above must be a sail configuration that is filled in "
                             f"and has no most wind of its own, not {s.sail_configuration_above:g}")
        s.sail_configuration_above = above.number
    return out


def _use_sails(b: Boat, number: float) -> Boat:
    """The boat with that sail configuration: its speeds and its angle off dead downwind."""
    s = b.sail_configurations.get(int(number)) if number == int(number) else None
    if s is None or not s.tws:
        have = ", ".join(str(n) for n, x in sorted(b.sail_configurations.items()) if x.tws) or "none"
        raise ValueError(f"{b.file.name}: Sail Configuration {number:g} is " + ("not there" if s is None else
                         "not filled in yet") + f" (filled in: {have})")
    return replace(b, sail_configuration=s.number, downwind_safety_angle_deg=s.downwind_safety_angle_deg, polar_filename=None,
                   polar_sheet_name="", polar_missing="")


def read(path: Path) -> Boat:
    lines = path.read_text(encoding="utf-8").splitlines()
    head = next((i for i, l in enumerate(lines) if l.lstrip().startswith("|")
                 and _cells(l)[0].lower() == "setting"), None)
    if head is None:
        raise ValueError(f"{path.name}: no settings table (a table whose first column is headed \"Setting\")")
    end = head + 1
    while end < len(lines) and lines[end].lstrip().startswith("|"):
        end += 1
    known = {f.name for f in fields(Boat)} - {"file", "notes", "polar_missing", "constant", "sail_configurations"}
    vals: dict = {}
    old_min = None
    for l in lines[head + 1:end]:
        c = _cells(l)
        if not c[0] or set(c[0]) <= set("-: "):          # the |---|---| line
            continue
        k, v = c[0], (c[1] if len(c) > 1 else "")
        k = OLD_NAMES.get(k, k)
        if k == "max_true_wind_angle_deg":               # written before 2026-12-26: the angle from the bow
            k, v = "downwind_safety_angle_deg", f"{180 - _number(f'{path.name}: {k}', v):g}" if v else ""
        if k == "min_depth_ft":                          # written before 2026-12-26: the depth itself, not the margin
            old_min = _number(f"{path.name}: {k}", v) if v else None
            continue
        if k in RETIRED:
            continue
        if k not in known:
            raise ValueError(f"{path.name}: unknown setting {k!r}; known: {', '.join(sorted(known))}")
        if v == "":
            continue
        if k in TEXT_FIELDS:
            vals[k] = v
        else:
            try:
                vals[k] = float(v)
            except ValueError:
                raise ValueError(f"{path.name}: {k} must be a number, not {v!r}") from None
    if old_min is not None and "depth_margin_ft" not in vals:
        vals["depth_margin_ft"] = old_min - vals.get("draft_ft", Boat.draft_ft)
    if vals.get("fuel_type"):
        vals["fuel_type"] = vals["fuel_type"].lower()
        if vals["fuel_type"] not in FUEL_TYPES:
            raise ValueError(f"{path.name}: fuel_type must be one of {', '.join(FUEL_TYPES)}, not {vals['fuel_type']!r}")
    if vals.get("boat_type"):
        kind = BOAT_TYPES.get(vals["boat_type"].lower())
        if kind is None:
            raise ValueError(f"{path.name}: boat_type must be sailboat or powerboat, not {vals['boat_type']!r}")
        vals["boat_type"] = kind
    if vals.get("boat_type") == "powerboat":
        if not vals.get("motor_speed_kn", 0) > 0:
            raise ValueError(f"{path.name}: a powerboat needs her cruising speed in knots (motor_speed_kn)")
        for k in SAIL_ONLY:
            vals.pop(k, None)
        vals.update(constant=True, avg_speed_under_sail_no_polar=vals["motor_speed_kn"], light_air_kn=0.0,
                    beat_angle_deg=0.0, downwind_safety_angle_deg=0.0)
    elif vals.get("sail_configuration"):
        pass                                             # below, once the boat is there
    elif vals.get("polar_filename"):
        vals["polar_filename"] = (path.parent / str(vals["polar_filename"])).resolve()
        if not vals["polar_filename"].exists():
            if vals.get("avg_speed_under_sail_no_polar") is None:
                raise ValueError(f"{path.name}: polar file not found: {vals['polar_filename']}, "
                                 "and no avg_speed_under_sail_no_polar to sail at instead")
            vals["polar_missing"] = vals.pop("polar_filename").name
            print(f"{path.name}: polar file {vals['polar_missing']} not found: "
                  f"timed at {vals['avg_speed_under_sail_no_polar']:g} kn under sail instead", file=sys.stderr)
    elif vals.get("avg_speed_under_sail_no_polar") is None:
        raise ValueError(f"{path.name}: give a sail_configuration (its number) or avg_speed_under_sail_no_polar")
    if not 0 <= vals.get("downwind_safety_angle_deg", 0) < 90:
        raise ValueError(f"{path.name}: downwind_safety_angle_deg must be from 0 to less than 90")
    notes = "\n".join(lines[:head] + lines[end:]).strip()
    number = vals.pop("sail_configuration", None)
    b = Boat(file=path, notes=notes, **vals)
    if not b.power:
        b.sail_configurations = read_sails(lines, path.name, b.downwind_safety_angle_deg)
    return _use_sails(b, number) if number else b


def boat_files() -> list[Path]:
    return sorted(BOATS_DIR.glob("*.md"))


def find(name: str) -> Path:
    """A boat file by file name, with or without .md, or by the start of its name."""
    p = Path(name)
    if p.suffix == ".md" and p.exists():
        return p
    files = boat_files()
    for f in files:
        if f.stem.lower() == name.lower() or f.name.lower() == name.lower():
            return f
    hits = [f for f in files if f.stem.lower().startswith(name.lower())]
    if len(hits) == 1:
        return hits[0]
    raise SystemExit(f"No boat file {name!r} in boats/ (have: {', '.join(f.stem for f in files) or 'none'})")


_current: Boat | None = None
_why = ""


def select(name: str | None) -> Boat:
    """Choose the boat for this run (from --boat); None keeps the default choice."""
    global _current, _why
    _current, _why = (read(find(name)), "--boat") if name else (None, "")
    return current()


def use_sails(number: int) -> Boat:
    """For this run the boat sails with another sail configuration of her file (route.py --sails)."""
    global _current
    if current().power:
        raise SystemExit("A powerboat has no sail configurations")
    try:
        _current = _use_sails(current(), number)
    except ValueError as ex:
        raise SystemExit(str(ex)) from None
    return _current


def constant_speed(kn: float) -> Boat:
    """For this run the boat makes kn through the water, under sail and motor, whatever the wind: no polar and
    no losses (route.py --speed). A sailboat still tacks and gybes, at the boat file's angle upwind without a speed
    table and the angle off dead downwind (and the most wind) of her sail configuration;
    a powerboat cruises at kn."""
    global _current
    if not kn > 0:
        raise SystemExit("The speed must be more than 0 knots")
    _current = replace(current(), polar_filename=None, polar_sheet_name="", polar_missing="", constant=True,
                       avg_speed_under_sail_no_polar=kn, motor_speed_kn=kn, light_air_kn=0.0)
    return _current


def current() -> Boat:
    global _current, _why
    if _current is None:
        if os.environ.get("BOAT"):
            _current, _why = read(find(os.environ["BOAT"])), "BOAT environment variable"
        elif CHOICE_FILE.exists() and CHOICE_FILE.read_text(encoding="utf-8").strip():
            _current, _why = read(find(CHOICE_FILE.read_text(encoding="utf-8").strip())), "boat.txt"
        else:
            files = boat_files()
            if len(files) != 1:
                raise SystemExit("Several boat files in boats/: choose one with  uv run -m tools.boat --use NAME  "
                                 f"({', '.join(f.stem for f in files)})" if files
                                 else "No boat file in boats/: copy a boat file from the planner's repository into boats/")
            _current, _why = read(files[0]), "the only boat file in boats/"
    return _current


def use(name: str) -> Boat:
    """Make a boat the active one: write its name to boat.txt."""
    b = read(find(name))
    CHOICE_FILE.write_text(b.file.stem + "\n", encoding="utf-8")
    return select(None)


def add_argument(ap: argparse.ArgumentParser) -> None:
    ap.add_argument("--boat", help="boat file in boats/ (default: boat.txt, or the only boat file)")


def main() -> None:
    utf8_console()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_argument(ap)
    ap.add_argument("--list", action="store_true", help="list the boat files, the active one marked")
    ap.add_argument("--use", metavar="NAME", help="make NAME the active boat (writes boat.txt)")
    a = ap.parse_args()
    if a.use:
        use(a.use)
    if a.list:
        try:
            active = select(a.boat).file.resolve()
        except SystemExit as e:
            active = None
            print(e)
        for f in boat_files():
            print(("* " if f.resolve() == active else "  ") + f.stem)
        return
    b = select(a.boat)
    print(f"Active boat: {b.file.relative_to(PROJECT_DIR) if b.file.is_relative_to(PROJECT_DIR) else b.file}"
          f"  (chosen by {_why})")
    print(b.summary())
    for f in fields(Boat):
        if f.name not in ("notes", "file", "polar_missing", "constant", "sail_configurations") and not (b.power and f.name in SAIL_ONLY):
            print(f"  {f.name}: {getattr(b, f.name)}")
    for n, s in sorted(b.sail_configurations.items()):
        print(f"{'* ' if n == b.sail_configuration else '  '}{s.name}: {s.description}{'' if s.tws else ' (no speeds)'}")


if __name__ == "__main__":
    main()
