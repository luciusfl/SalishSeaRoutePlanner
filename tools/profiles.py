"""Summarize a py-spy profile of a plan and keep a log of the runs, to see a slowdown at once.

Record a plan under the sampling profiler:
    py-spy record --idle -r 50 -f speedscope -o prof.json -- python -m tools.route ...
then
    python -m tools.profiles prof.json --label Shilshole-Port-Townsend [--log]

Prints the wall time and where it goes (time on the stack per function of tools/, summed over
threads; time at the top of the stack; per file or library). With --log, adds one row to the log
(date, computer, label, wall time, the largest stages) and says how the wall time compares with the
last row of the same label on the same computer. Every test plan is run so (AGENTS.md, "Test plans under the profiler")."""
from __future__ import annotations

import argparse
import json
import platform
import re
import sys
from collections import Counter
from datetime import date
from pathlib import Path

LOG = Path(__file__).resolve().parent.parent / ".cache" / "run_times.md"   # local only (.gitignore), never in git
HEADER = ("# Run times of the test plans\n\nKept on this computer only, not in git. Run times compare only on the same computer: each row names it.\n\nEach test plan run under py-spy (`python -m tools.profiles`): wall time, and the "
          "functions of tools/ with the most time on the stack, summed over threads (threads overlap, so these add "
          "up to more than the wall time).\n\n| Date | Computer | Plan | Wall | Largest (s on the stack) |\n|---|---|---|---|---|\n")


def summarize(path: str | Path) -> dict:
    """{wall, total, own, files}: wall time (the longest thread, idle included: the main one) and Counters
    of seconds per function on the stack (project code), at the top of the stack, and per file/library."""
    p = json.loads(Path(path).read_text(encoding="utf-8"))
    frames = p["shared"]["frames"]
    tot, own, files = Counter(), Counter(), Counter()
    wall = 0.0
    for prof in p["profiles"]:                 # threads in no set order: the run is the longest one
        unit = 1.0 if prof.get("unit") in (None, "none", "seconds") else 1e-3
        wall = max(wall, (prof.get("endValue", 0) - prof.get("startValue", 0)) * unit)
        for stack, w in zip(prof["samples"], prof["weights"]):
            w *= unit
            seen, seen_f = set(), set()
            for i in stack:
                f = frames[i]
                file = f.get("file", "").replace("\\", "/")
                if "/tools/" in file and "site-packages" not in file:
                    rel = "tools/" + file.split("/tools/")[-1]
                    key = f"{rel.removeprefix('tools/').removesuffix('.py')}.{f['name']}"
                    if key not in seen:
                        tot[key] += w
                        seen.add(key)
                else:
                    rel = file.split("site-packages/")[-1].split("/")[0] if "site-packages" in file else Path(file).name
                if rel not in seen_f:
                    files[rel] += w
                    seen_f.add(rel)
            if stack:
                f = frames[stack[-1]]
                own[f"{f['name']} ({Path(f.get('file', '')).name}:{f.get('line', '')})"] += w
    return {"wall": wall, "total": tot, "own": own, "files": files}


def computer() -> str:
    """The computer, by what decides its speed and not by its name (a computer's name often carries its
    owner's): the processor's model and its number of cores."""
    import os
    name = ""
    try:
        if sys.platform == "win32":
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
                name = winreg.QueryValueEx(k, "ProcessorNameString")[0]
        elif sys.platform == "darwin":
            import subprocess
            name = subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True, text=True).stdout
        else:
            for line in Path("/proc/cpuinfo").read_text().splitlines():
                if line.startswith("model name"):
                    name = line.split(":", 1)[1]
                    break
    except Exception:
        pass
    name = " ".join((name or platform.processor() or platform.machine() or "unknown").split())
    return f"{name.replace('|', '/')}, {os.cpu_count()} cores"


ENTRY = {"route.main", "route.<module>", "<module>"}   # on the stack the whole run: no news


def largest(s: dict, n: int = 6) -> list[tuple[str, float]]:
    return [(k, v) for k, v in s["total"].most_common(40) if k not in ENTRY and not k.endswith("<module>")][:n]


def log_row(s: dict, label: str, log: Path = LOG) -> str:
    """Add the run to the log; returns a line comparing its wall time with the last run of the label
    on this computer (computer())."""
    text = log.read_text(encoding="utf-8") if log.exists() else HEADER
    prev = None
    host = computer()
    for m in re.finditer(r"^\| [\d-]+ \| (.+?) \| (.+?) \| ([\d.]+) s \|", text, re.M):
        if m.group(1) == host and m.group(2) == label:
            prev = float(m.group(3))
    parts = ", ".join(f"{k} {v:.0f}" for k, v in largest(s))
    row = f"| {date.today().isoformat()} | {host} | {label} | {s['wall']:.0f} s | {parts} |\n"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
    with log.open("a", encoding="utf-8") as f:
        f.write(row)
    if prev is None:
        return f"{label}: {s['wall']:.0f} s (first run of it on this computer)"
    d = s["wall"] - prev
    return f"{label}: {s['wall']:.0f} s, {d:+.0f} s ({d / prev:+.0%}) against the last run on this computer, {prev:.0f} s"


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("profile", help="speedscope JSON written by py-spy record -f speedscope")
    ap.add_argument("--label", help="the plan's name in the log (e.g. Shilshole-Port-Townsend)")
    ap.add_argument("--log", nargs="?", const=str(LOG), help=f"add the run to this log (default {LOG.relative_to(LOG.parent.parent)})")
    ap.add_argument("-n", type=int, default=25, help="rows per table")
    a = ap.parse_args(argv)
    s = summarize(a.profile)
    print(f"wall {s['wall']:.0f} s")
    for title, c in (("on the stack, tools/", s["total"]), ("top of the stack", s["own"]), ("per file or library", s["files"])):
        print(f"\n== {title}")
        for k, v in c.most_common(a.n):
            print(f"{v:8.1f} s  {k}")
    if a.log:
        if not a.label:
            sys.exit("--log needs --label")
        print("\n" + log_row(s, a.label, Path(a.log)))


if __name__ == "__main__":
    main()
