"""Summarize a py-spy profile of a plan and keep a log of the runs, to see a slowdown at once.

Run a plan under the sampling profiler, log its time and compare it with its earlier runs, all in one:
    uv run -m tools.profiles --run sample-Shilshole-Port-Townsend [--out prof.json] -- tools.route ...
Or on a profile already recorded (by --run with --out):
    uv run -m tools.profiles prof.json --label Shilshole-Port-Townsend [--log]

Where py-spy can't be used (a Mac, unless as administrator) --run times the run without a profile.

Prints the wall time and where it goes (time on the stack per function of tools/, summed over
threads; time at the top of the stack; per file or library). With --log, adds one row to the log
(date, computer, label, wall time, the largest stages) and says how the wall time compares with the
last row of the same label on the same computer. --run also keeps the sizes of the files the run wrote
(.cache/file_sizes.json) and compares them the same way, so a PDF or map page that suddenly grows shows.
Every test plan is run so (AGENTS.md, "Working on the tools")."""
from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from collections import Counter
from datetime import date
from pathlib import Path

LOG = Path(__file__).resolve().parent.parent / ".cache" / "run_times.md"   # local only (.gitignore), never in git
SIZES = LOG.with_name("file_sizes.json")     # label -> option (pdf, map, json, html) -> its last KEEP_SIZES sizes (bytes), local only
KEEP_SIZES = 10
OUTPUTS = ("pdf", "map", "json", "html")      # the options of route.py and multiday.py that name a file to write (--map of a trip: a folder)
BIGGER_FRACTION, BIGGER_BYTES = 0.25, 100_000   # bigger than usual: by more than both
HEADER = ("# Run times of the test plans\n\nKept on this computer only, not in git. Run times compare only on the same computer: each row names it.\n\nEach test plan run under py-spy (`uv run -m tools.profiles`): wall time, and the "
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
                    if key not in seen and key != "progress._beat":   # the progress timer only waits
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


USUAL_RUNS = 5                               # a run is compared with the median of the last this many
SLOWER_FRACTION, SLOWER_S = 0.25, 5.0        # slower than usual: by more than both
ENTRY = {"profiles.main", "profiles._child", "selftest.main", "selftest.run", "route.main", "route.<module>", "<module>"}   # on the stack the whole run: no news


def largest(s: dict, n: int = 6) -> list[tuple[str, float]]:
    return [(k, v) for k, v in s["total"].most_common(40) if k not in ENTRY and not k.endswith("<module>")][:n]


def log_row(s: dict, label: str, log: Path = LOG) -> str:
    """Add the run to the log; returns a line comparing its wall time with the last run of the label
    on this computer (computer()), and with the median of the last USUAL_RUNS: SLOWER when it takes
    over SLOWER_FRACTION and SLOWER_S longer than that."""
    text = log.read_text(encoding="utf-8") if log.exists() else HEADER
    before = []
    host = computer()
    for m in re.finditer(r"^\| [\d-]+ \| (.+?) \| (.+?) \| ([\d.]+) s \|", text, re.M):
        if m.group(1) == host and m.group(2) == label:
            before.append(float(m.group(3)))
    parts = ", ".join(f"{k} {v:.0f}" for k, v in largest(s)) or "not profiled"
    row = f"| {date.today().isoformat()} | {host} | {label} | {s['wall']:.0f} s | {parts} |\n"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
    with log.open("a", encoding="utf-8") as f:
        f.write(row)
    if not before:
        return f"{label}: {s['wall']:.0f} s (first run of it on this computer)"
    prev, usual = before[-1], statistics.median(before[-USUAL_RUNS:])
    d = s["wall"] - prev
    slower = s["wall"] > usual * (1 + SLOWER_FRACTION) and s["wall"] - usual > SLOWER_S
    return (f"{label}: {s['wall']:.0f} s, {d:+.0f} s against the last run on this computer ({prev:.0f} s); "
            f"usually {usual:.0f} s" + ("  SLOWER: look for the cause" if slower else ""))


def _size(path: Path) -> int:
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file()) if path.is_dir() else path.stat().st_size


def _mb(n: float) -> str:
    return f"{n / 1e6:.2f} MB"


def size_row(label: str, args: list[str], since: float, store: Path | None = None) -> str | None:
    """Keep the sizes of the files the run's arguments name (OUTPUTS) and it wrote (changed after since, epoch
    seconds); returns a line with each against the median of its last USUAL_RUNS: BIGGER when it is over
    BIGGER_FRACTION and BIGGER_BYTES larger than that. None when it wrote none."""
    store = store or SIZES
    try:
        kept = json.loads(store.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        kept = {}
    mine, parts, bigger = kept.setdefault(label, {}), [], []
    for i, arg in enumerate(args):
        opt, eq, value = arg.partition("=")
        if opt.removeprefix("--") not in OUTPUTS or not opt.startswith("--") or not (eq or i + 1 < len(args)):
            continue
        path, name = Path(value if eq else args[i + 1]), opt.removeprefix("--")
        files = [f for f in path.rglob("*") if f.is_file()] if path.is_dir() else [path] if path.exists() else []
        if not files or max(f.stat().st_mtime for f in files) < since - 2:   # 2 s: a file system's coarse times
            continue
        size, before = _size(path), mine.get(name, [])
        part = f"{name} {_mb(size)}"
        if before:
            usual = statistics.median(before[-USUAL_RUNS:])
            part += f" (usually {_mb(usual)})"
            if size > usual * (1 + BIGGER_FRACTION) and size - usual > BIGGER_BYTES:
                bigger.append(name)
        parts.append(part)
        mine[name] = (before + [size])[-KEEP_SIZES:]
    if not parts:
        return None
    from .common import write_atomic
    write_atomic(store, json.dumps(kept, indent=1))
    return f"{label}: " + ", ".join(parts) + (f"  BIGGER: look for the cause ({', '.join(bigger)})" if bigger else "")


def _print_sizes(label: str, args: list[str], since: float) -> None:
    if row := size_row(label, args, since):
        print(row)


def _child(module: str, args: list[str], ended: str) -> None:
    """The run itself, inside py-spy: `python -m module args`, its exit code written to the file ended."""
    import runpy
    import traceback
    sys.argv = [module, *args]
    code = 1
    try:
        runpy.run_module(module, run_name="__main__", alter_sys=True)
        code = 0
    except SystemExit as ex:
        code = ex.code if isinstance(ex.code, int) else 0 if ex.code is None else 1
        if isinstance(ex.code, str):
            print(ex.code, file=sys.stderr)
    except BaseException:
        traceback.print_exc()
    finally:
        Path(ended).write_text(str(code))


def _timed(label: str, module: str, args: list[str], exe: str, env: dict) -> int:
    """The run without the profiler, its time kept and compared all the same: on a Mac py-spy may watch
    a process only as administrator."""
    print("py-spy can't be used here: the run is timed, not profiled", file=sys.stderr)
    since, t0 = time.time(), time.monotonic()
    code = subprocess.run([exe, "-m", module, *args], env=env).returncode
    if code:
        print(f"{label}: ended with code {code}, its time not logged")
    else:
        print(log_row({"wall": time.monotonic() - t0, "total": Counter()}, label))
        _print_sizes(label, args, since)
    return code


def record(label: str, module: str, args: list[str], out: str | None = None) -> int:
    """Run `python -m module args` under py-spy, log its time and the sizes of its files under label and say how they compare.
    Returns the run's exit code. out: keep the profile there."""
    from .jobs import python_exe
    spy = shutil.which("py-spy") or shutil.which("py-spy", path=str(Path(sys.executable).parent))
    exe, env = python_exe()
    if not spy or (sys.platform == "darwin" and os.geteuid() != 0):
        return _timed(label, module, args, exe, env)
    since = time.time()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        prof = Path(out) if out else Path(d) / "prof.json"
        ended = Path(d) / "exit"                 # py-spy ends with 0 whatever the run's exit code: kept in a file
        subprocess.run([spy, "record", "--idle", "-r", "50", "-f", "speedscope", "-o", str(prof), "--",
                        exe, "-m", "tools.profiles", "--child", str(ended), "--", module, *args], env=env)
        if not ended.exists():                   # py-spy could not start or watch it
            return _timed(label, module, args, exe, env)
        code = int(ended.read_text())
        if not prof.exists():
            print("no profile was written", file=sys.stderr)
        elif code:
            print(f"{label}: ended with code {code}, its time not logged")
        else:
            print(log_row(summarize(prof), label))
        if not code:
            _print_sizes(label, args, since)
        return code


def main(argv=None) -> None:
    from .common import utf8_console
    utf8_console()
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("profile", nargs="?", help="speedscope JSON written by py-spy record -f speedscope")
    ap.add_argument("--run", metavar="LABEL", help="run what follows -- (tools.route and its arguments) under py-spy, log and compare it")
    ap.add_argument("--out", help="with --run: keep the profile in this file")
    ap.add_argument("--label", help="the plan's name in the log (e.g. Shilshole-Port-Townsend)")
    ap.add_argument("--log", nargs="?", const=str(LOG), help=f"add the run to this log (default {LOG.relative_to(LOG.parent.parent)})")
    ap.add_argument("-n", type=int, default=25, help="rows per table")
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv[argv.index("--") + 1:] if "--" in argv else []
    ap.add_argument("--child", help=argparse.SUPPRESS)
    a = ap.parse_args(argv[:argv.index("--")] if "--" in argv else argv)
    if a.child:
        _child(cmd[0], cmd[1:], a.child)
        return
    if a.run:
        if not cmd:
            ap.error("--run needs the module and its arguments after --")
        sys.exit(record(a.run, cmd[0], cmd[1:], a.out))
    if not a.profile:
        ap.error("give a profile, or --run")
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
