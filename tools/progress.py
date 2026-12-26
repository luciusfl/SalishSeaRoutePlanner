"""What a plan says while it is made, so whoever waits sees that it goes on and what it does.

A line per step in plain words, "Finding a safe route from Poulsbo to Blake Island …", and while a step
takes long a line every HEARTBEAT_S seconds with how far it is: "Still comparing departure times (6 timed,
34 s so far) …". The assistant passes the lines on to the user (instructions/Planning.md). A tool that is
not a plan starts no steps, and nothing is printed.

A plan is quiet (`quiet`; the user, 2026-12-26): everything else the tools print, the plan as text too,
goes to a log file, and only the lines given to `tell` reach the console as well.
"""
from __future__ import annotations

import contextlib
import re
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

HEARTBEAT_S = 15.0
LOG_KEEP_DAYS = 30.0

_steps: list[str] = []
_at = -1                       # the step now, -1 before the first
_detail = None                 # text, or a function that gives it: how far the step is
_began = _last = 0.0
_lock = threading.Lock()
_done = threading.Event()
_console = None                # the real console while a plan is quiet
_log_file: Path | None = None  # the last quiet plan's log


# ---------------------------------------------------------------- the console and the log

def tell(text: str) -> None:
    """A line for the user: on the console, quiet or not, and in the log."""
    sys.stdout.flush()                          # the report's text first, when both go to one file
    print(text, file=sys.stderr, flush=True)
    if _console is not None:
        print(text, file=_console, flush=True)


def log(text: str) -> None:
    """A line after the plan: in its log, or on the console when it had none."""
    if _log_file is None:
        print(text, file=sys.stderr)
        return
    with contextlib.suppress(OSError), open(_log_file, "a", encoding="utf-8") as f:
        f.write(text + "\n")


def new_log(folder: Path, name: str) -> Path:
    """A new log's path in the folder, named for the plan and the time; logs past LOG_KEEP_DAYS deleted."""
    folder.mkdir(parents=True, exist_ok=True)
    for f in folder.glob("*.txt"):
        with contextlib.suppress(OSError):
            if time.time() - f.stat().st_mtime > LOG_KEEP_DAYS * 86400:
                f.unlink()
    name = re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-")[:80]
    return folder / f"{name}-{datetime.now():%Y%m%d-%H%M%S-%f}.txt"


@contextlib.contextmanager
def quiet(path: Path):
    """What is printed inside goes to the log at path; tell's lines go to the console (stdout) as well. An
    error that ends the plan is shown on the console, as the streams are put back before it gets out."""
    global _console, _log_file
    path.parent.mkdir(parents=True, exist_ok=True)
    # left open: a thread still running may print to it after the plan
    out = open(path, "w", encoding="utf-8", errors="replace", buffering=1)
    _console, _log_file = sys.stdout, path
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                yield
            except BaseException as ex:
                print(f"The plan stopped: {type(ex).__name__}: {ex}", file=out)
                raise
    finally:
        _console = None


# ---------------------------------------------------------------- the steps

def start(steps: list[str]) -> None:
    """The plan's steps, in order ("finding a safe route": as they read after "Still"), and the first begun."""
    global _steps, _at, _began
    _steps, _at, _began = list(steps), -1, time.monotonic()
    _done.clear()
    threading.Thread(target=_beat, daemon=True).start()
    step(steps[0])


def step(name: str) -> None:
    """The step begins (nothing for one that is not among the plan's steps)."""
    global _at, _detail
    if name not in _steps or _steps.index(name) == _at:
        return
    with _lock:
        _at, _detail = _steps.index(name), None
        _say(f"{name[0].upper()}{name[1:]} …")


def detail(text) -> None:
    """How far the step is, for its next line: text, or a function giving it then."""
    global _detail
    _detail = text


def finish() -> None:
    """The plan is ready."""
    if _steps and not _done.is_set():
        _done.set()
        tell(f"Your plan is ready after {time.monotonic() - _began:.0f} s.")


def stop() -> None:
    """No more lines (the plan ended early)."""
    _done.set()


def _say(text: str) -> None:
    global _last
    _last = time.monotonic()
    tell(text)


def _beat() -> None:
    while not _done.wait(1.0):
        with _lock:
            if _at < 0 or time.monotonic() - _last < HEARTBEAT_S:
                continue
            try:
                d = _detail() if callable(_detail) else _detail
            except Exception:
                d = None
            _say(f"Still {_steps[_at]} ({d + ', ' if d else ''}{time.monotonic() - _began:.0f} s so far) …")
