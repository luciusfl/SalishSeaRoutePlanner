"""What one plan is made with: the boat and the choices of its request (route.py's options), in one value
that is passed to every function that needs it. It cannot be changed: another try (more motoring, an earlier
start) gets a changed copy (`dataclasses.replace`), so no part of the planner can change what another one sees.
"""
from __future__ import annotations

from dataclasses import dataclass, replace

from . import boat as boat_mod


@dataclass(frozen=True)
class Settings:
    boat: boat_mod.Boat
    motor_below: float | None = None    # --motor-below: motor in less wind than this (kn)
    motor_speed: float | None = None    # --motor-speed: under motor (kn), in place of the boat file's
    motor_sog: float = 0.0              # --motor-sog: motor where the speed made good under sail (current included) would fall below this
    night_ok: bool = False              # --night-ok: no motoring to beat sunset, departures and arrivals in the dark
    time_overhead: float = 0.0          # --time-overhead: every step takes this share longer (0.1 = 10 %)
    daylight_sog: float = 0.0           # found by route.propose_departure: motor below this instead of route.AUTO_MOTOR_SOG, for a passage only an early start and more motoring bring in by the end of twilight

    @property
    def motor_speed_kn(self) -> float:
        """Her speed under motor for this plan."""
        return self.motor_speed or self.boat.motor_speed_kn


def _check(a, power: bool) -> None:
    """A number on the command line that can't be, or that no boat makes, stops the plan: "nan" compares as neither
    more nor less, so it would pass unnoticed."""
    fastest = boat_mod.most_speed(power)
    for option, x, least, most in (("--speed", a.speed, 0.1, fastest),
                                   ("--motor-speed", a.motor_speed, 0.1, fastest),
                                   ("--motor-below", a.motor_below, 0, boat_mod.MOST_WIND_KN),
                                   ("--motor-sog", a.motor_sog, 0, fastest),
                                   ("--time-overhead", a.time_overhead, 0, 200)):
        if x is not None and not least <= x <= most:
            raise SystemExit(f"{option} must be from {least:g} to {most:g}, not {x:g}")


def from_args(a) -> Settings:
    """The settings of a plan from route.py's command line (argparse's Namespace)."""
    b = boat_mod.chosen(a.boat)
    _check(a, b.power)
    if a.sails is not None:
        b = boat_mod.with_sails(b, a.sails)
    s = Settings(b, a.motor_below, a.motor_speed, a.motor_sog, a.night_ok, a.time_overhead / 100)
    speed = a.speed
    if b.power:                          # one speed all the way: no threshold for motoring
        speed = a.speed if a.speed is not None else a.motor_speed
        s = replace(s, motor_speed=None, motor_below=None, motor_sog=0.0)
    return s if speed is None else replace(s, boat=boat_mod.at_speed(b, speed))
