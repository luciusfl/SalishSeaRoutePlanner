"""The boat: settings from a boat file in boats/ (e.g. "boats/Tartan 4100.md").

A boat file is Markdown. Its settings are a table whose first column is headed "Setting":

    | Setting | Value | What it means |
    |---|---|---|
    | vessel_name | Chance | The boat's name, shown on the plan |
    | model | Tartan 4100 | Make and model |
    | draft_ft | 6 | Depth of the keel below the waterline, in feet |
    | polar_filename | Tartan 4100 Polar.xlsx | ... |

The third column is for the reader; the planner reads the first two. An empty value keeps the
default. The setting names and their defaults are the fields of Boat below. The text around the
table is notes for the planner.

Which boat (the "active" boat), first match wins:
  1. --boat NAME on the command line of any tool (this run only);
  2. the BOAT environment variable;
  3. boat.txt in the project folder: one line, the boat file's name without .md. Not in git, so each
     owner keeps their own. Write it with:  uv run -m tools.boat --use "Tartan 4100"
  4. the only boat file in boats/.

Without a polar, avg_speed_under_sail_no_polar (knots) is the boat speed on every point of sail between
beat_angle_deg and max_true_wind_angle_deg, scaled down linearly below light_air_kn. With a polar these
three are ignored, unless the polar file is not found: then the boat sails at that speed (polar_missing
says so, and the plan has a note).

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
import sys
from dataclasses import dataclass, field, fields, replace
from pathlib import Path

from .common import PROJECT_DIR, utf8_console

BOATS_DIR = PROJECT_DIR / "boats"
CHOICE_FILE = PROJECT_DIR / "boat.txt"


@dataclass
class Boat:
    file: Path
    vessel_name: str = ""              # the boat's own name ("Chance")
    model: str = ""                    # make and model ("Tartan 4100")
    boat_type: str = "sailboat"        # or "powerboat": motor_speed_kn all the way, the settings for sailing ignored
    length_ft: float | None = None     # length over all: a park's mooring buoys take boats up to a length
    draft_ft: float = 6.0
    air_draft_ft: float = 65.0
    polar_filename: Path | None = None     # spreadsheet with the polar table (see polar.py for its layout)
    polar_sheet_name: str = ""
    avg_speed_under_sail_no_polar: float | None = None   # knots: when there is no polar (or it is not found)
    beat_angle_deg: float = 45.0       # fixed speed only; a polar has its own beat angles
    max_true_wind_angle_deg: float = 150.0   # deeper than this: gybe (never dead downwind)
    light_air_kn: float = 6.0          # fixed speed only: scaled down linearly below this TWS
    min_depth_ft: float = 20.0         # every course line keeps at least this much water (MLLW)
    anchorage_margin_ft: float = 4.0   # anchorage: under the keel at the lowest predicted low water
    pass_margin_ft: float = 6.0        # narrow pass (stored line and its channel): under the keel at MLLW
    motor_speed_kn: float = 6.0        # under motor: always in a narrow pass, elsewhere where the plan motors
    fuel_type: str = ""                # "diesel" or "gasoline": which marinas can refuel her
    notes: str = field(default="", repr=False)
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
    def anchor_depth_ft(self) -> float:
        return self.draft_ft + self.anchorage_margin_ft

    @property
    def pass_depth_ft(self) -> float:
        """The depth at MLLW a stored line through a narrow pass must keep (draft + pass margin)."""
        return self.draft_ft + self.pass_margin_ft

    def summary(self) -> str:
        speed = (f"powerboat, cruises at {self.motor_speed_kn:g} kn" if self.power else
                 f"polar {self.polar_filename.name} ({self.polar_sheet_name})"
                 if self.polar_filename else f"fixed {self.avg_speed_under_sail_no_polar:g} kn, beat {self.beat_angle_deg:g}°"
                 + (f" (polar {self.polar_missing} not found)" if self.polar_missing else ""))
        return (f"{self.name}: draft {self.draft_ft:g} ft, air draft {self.air_draft_ft:g} ft; {speed}; "
                f"min depth {self.min_depth_ft:g} ft")


BOAT_TYPES = {"sailboat": "sailboat", "sail": "sailboat", "powerboat": "powerboat", "power": "powerboat",
              "motorboat": "powerboat", "motor": "powerboat"}      # as written in the boat file -> boat_type
SAIL_ONLY = ("polar_filename", "polar_sheet_name", "avg_speed_under_sail_no_polar", "beat_angle_deg",
             "max_true_wind_angle_deg", "light_air_kn")            # ignored for a powerboat
TEXT_FIELDS = {"vessel_name", "model", "boat_type", "polar_filename", "polar_sheet_name", "fuel_type"}
FUEL_TYPES = ("diesel", "gasoline")
OLD_NAMES = {"fixed_speed_kn": "avg_speed_under_sail_no_polar"}   # boat files written before the rename
RETIRED = {"polar_speed_factor"}   # settings no longer used (the planner's own speed losses replaced it, 2026-12-18): ignored


def _cells(line: str) -> list[str]:
    return [c.strip().strip("`").strip() for c in line.strip().strip("|").split("|")]


def read(path: Path) -> Boat:
    lines = path.read_text(encoding="utf-8").splitlines()
    head = next((i for i, l in enumerate(lines) if l.lstrip().startswith("|")
                 and _cells(l)[0].lower() == "setting"), None)
    if head is None:
        raise ValueError(f"{path.name}: no settings table (a table whose first column is headed \"Setting\")")
    end = head + 1
    while end < len(lines) and lines[end].lstrip().startswith("|"):
        end += 1
    known = {f.name for f in fields(Boat)} - {"file", "notes", "polar_missing", "constant"}
    vals: dict = {}
    for l in lines[head + 1:end]:
        c = _cells(l)
        if not c[0] or set(c[0]) <= set("-: "):          # the |---|---| line
            continue
        k, v = c[0], (c[1] if len(c) > 1 else "")
        k = OLD_NAMES.get(k, k)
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
                    beat_angle_deg=0.0, max_true_wind_angle_deg=180.0)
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
        raise ValueError(f"{path.name}: give a polar_filename or avg_speed_under_sail_no_polar")
    notes = "\n".join(lines[:head] + lines[end:]).strip()
    return Boat(file=path, notes=notes, **vals)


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


def constant_speed(kn: float) -> Boat:
    """For this run the boat makes kn through the water, under sail and motor, whatever the wind: no polar and
    no losses (route.py --speed). A sailboat still tacks and gybes, at the boat file's angles without a polar;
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
        if f.name not in ("notes", "file", "polar_missing", "constant") and not (b.power and f.name in SAIL_ONLY):
            print(f"  {f.name}: {getattr(b, f.name)}")


if __name__ == "__main__":
    main()
