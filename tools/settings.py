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


def from_args(a) -> Settings:
    """The settings of a plan from route.py's command line (argparse's Namespace)."""
    b = boat_mod.chosen(a.boat)
    if a.sails is not None:
        b = boat_mod.with_sails(b, a.sails)
    s = Settings(b, a.motor_below, a.motor_speed, max(0.0, a.motor_sog), a.night_ok, max(0.0, a.time_overhead) / 100)
    speed = a.speed
    if b.power:                          # one speed all the way: no threshold for motoring
        speed = a.speed if a.speed is not None else a.motor_speed
        s = replace(s, motor_speed=None, motor_below=None, motor_sog=0.0)
    return s if speed is None else replace(s, boat=boat_mod.at_speed(b, speed))
