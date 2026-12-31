"""How much of the planner the test cases run: the share of the lines of code in tools/, in percent, in all and
per file, measured by coverage.py, and kept in tests/coverage.json (in git: it is the same on every computer), so a
drop shows.

    uv run --group test -m tools.covered            run every test case, compare with the last record, keep the result
    uv run --group test -m tools.covered depth pathfinder        the same, and list the lines of these files not run

A line that was run is not a line whose answer was checked: break a rule in a copy to see that (design/Testing.md).
The automatic check and the sample plans run more; they are not part of the figure. tools/selftest.py, a test
itself, is left out."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path

from .common import PROJECT_DIR, utf8_console, write_atomic

RECORD = PROJECT_DIR / "tests" / "coverage.json"      # [{date, total, files: {name: percent}}], oldest first
KEEP = 50                                             # records, one a day
LESS = 1.0                                            # a drop worth a word: more than this many points
LEFT_OUT = "tools/selftest.py"


def figures(report: dict) -> dict:
    """{total, files: {name: percent}} from coverage.py's JSON report."""
    return {"total": round(report["totals"]["percent_covered"], 1),
            "files": {Path(f.replace("\\", "/")).stem: round(d["summary"]["percent_covered"], 1)
                      for f, d in sorted(report["files"].items()) if d["summary"]["num_statements"]}}


def drops(before: dict | None, now: dict) -> list[str]:
    """What is run less than in the record before, in words."""
    if not before:
        return []
    out = [f"{n} {before['files'][n]:g} -> {p:g} %" for n, p in now["files"].items() if before["files"].get(n, 0) - p > LESS]
    return ([f"in all {before['total']:g} -> {now['total']:g} %"] if before["total"] - now["total"] > LESS else []) + out


def kept_with(records: list[dict], now: dict, day: str) -> list[dict]:
    """The records with today's: a second run on a day takes the first one's place."""
    return ([r for r in records if r["date"] != day] + [{"date": day, **now}])[-KEEP:]


def ranges(lines: list[int]) -> str:
    """[3, 4, 5, 9] -> "3-5, 9"."""
    out: list[list[int]] = []
    for n in lines:
        if out and n == out[-1][1] + 1:
            out[-1][1] = n
        else:
            out.append([n, n])
    return ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in out)


def measure() -> dict:
    """Run every test case under coverage.py; its report. Stops when a case fails: the figure would be of a broken run."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        data, report = f"--data-file={Path(d) / 'data'}", Path(d) / "report.json"
        run = [sys.executable, "-m", "coverage"]
        if code := subprocess.run([*run, "run", data, "--source=tools", f"--omit={LEFT_OUT}", "-m", "pytest"], cwd=PROJECT_DIR).returncode:
            sys.exit(f"The test cases did not all pass (code {code}): nothing kept. "
                     "\"No module named coverage\": run it with  uv run --group test -m tools.covered")
        subprocess.run([*run, "json", data, "-q", "-o", str(report)], cwd=PROJECT_DIR, check=True)
        return json.loads(report.read_text(encoding="utf-8"))


def main() -> None:
    utf8_console()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="*", metavar="FILE", help="list the lines of tools/FILE.py no test case runs")
    a = ap.parse_args()
    report = measure()
    now = figures(report)
    records = json.loads(RECORD.read_text(encoding="utf-8")) if RECORD.exists() else []
    before = records[-1] if records else None
    print("\n  run  before")
    for name, p in sorted(now["files"].items(), key=lambda x: (x[1], x[0])):
        was = (before or {"files": {}})["files"].get(name)
        print(f"{p:5.1f}  {'' if was is None else f'{was:5.1f}':>6}  {name}")
    print(f"\nThe test cases run {now['total']:g} % of the code" + (f"; {before['total']:g} % on {before['date']}." if before else "."))
    if less := drops(before, now):
        print("LESS than before, look for the cause: " + "; ".join(less))
    for f, d in sorted(report["files"].items()):
        if Path(f.replace("\\", "/")).stem in [x.removesuffix(".py") for x in a.files]:
            print(f"\nNot run in {f}: {ranges(d['missing_lines'])}")
    write_atomic(RECORD, json.dumps(kept_with(records, now, date.today().isoformat()), indent=1) + "\n")


if __name__ == "__main__":
    main()
