"""Jobs that run as their own process: started detached, so they outlive the window or the agent's
session that started them (and its usage limit), at the lowest priority, one copy at a time.

A Job keeps three files in .cache/busy/ (local only):
  NAME.log    its output (cut to its last common.LOG_KEEP_BYTES when it is started)
  NAME.run    its process id, touched every HEARTBEAT_S while it runs (older than common.BUSY_STALE_S:
              it ended without removing it, as when the computer was turned off)
  NAME.state  how it last ended, or that it was started: {"state", "t", "summary", "args"}
and stop-NAME, written to ask it to stop. A job writes its log by printing: Job.start sends its output
there. Every line has the same form (`logger`): the clock time, the part of the job, the message,
"10:50:12 NONNA  3549 squares to have". Each job's own rules (when a plan starts it again) stay with
the tool that runs it (tools/prime.py: the chart fill and the background download).
"""
from __future__ import annotations

import json
import threading
import time

HEARTBEAT_S = 20
_print_lock = threading.Lock()


def logger(part: str):
    """A function that writes one log line: "HH:MM:SS PART  message", flushed at once (a job's output
    goes to its log, jobs.Job.start), one thread at a time."""
    def log(msg: str) -> None:
        with _print_lock:
            print(f"{time.strftime('%H:%M:%S')} {part:6} {msg}", flush=True)
    return log


def low_priority() -> None:
    """Run this process in the background: on Windows its CPU, disk and memory priority lowered
    (PROCESS_MODE_BACKGROUND_BEGIN, then the idle class), elsewhere nice 19, so the computer and any
    plan come first (the user, 2026-12-23)."""
    import os
    import sys
    try:
        if sys.platform == "win32":
            import ctypes
            k = ctypes.windll.kernel32
            k.GetCurrentProcess.restype = ctypes.c_void_p      # a 64-bit handle: without these it is cut to 32 bits
            k.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
            h = ctypes.c_void_p(k.GetCurrentProcess())
            k.SetPriorityClass(h, 0x00100000)     # PROCESS_MODE_BACKGROUND_BEGIN: CPU, I/O and memory (first:
            k.SetPriorityClass(h, 0x00000040)     # it resets the class) then IDLE_PRIORITY_CLASS
        else:
            os.nice(19)
    except (OSError, AttributeError):
        pass


def python_exe() -> tuple[str, dict]:
    """(the Python to start a process of the tools with, its environment). On Windows the Python of uv's
    environment (.venv) is a small launcher that starts the real one: that one is started directly, told
    its environment as the launcher does, so its process id is its own and py-spy sees it."""
    import os
    import sys
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    if sys.platform == "win32" and sys.prefix != sys.base_prefix:
        return sys._base_executable, {**env, "__PYVENV_LAUNCHER__": sys.executable}
    return sys.executable, env


def _tail(path, n: int) -> list[str]:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return [x for x in lines if x.strip()][-n:]


class Job:
    """One job: name (its files' name), title (in words, for --status and messages), module (the
    `python -m` module that runs it)."""

    def __init__(self, name: str, title: str, module: str) -> None:
        self.name, self.title, self.module = name, title, module

    def _file(self, suffix: str):
        from .common import BUSY_DIR
        return BUSY_DIR / f"{self.name}.{suffix}"

    @property
    def log_file(self):
        return self._file("log")

    @property
    def stop_file(self):
        from .common import BUSY_DIR
        return BUSY_DIR / f"stop-{self.name}"

    def running(self) -> bool:
        """Whether it runs now (its run file touched in the last common.BUSY_STALE_S)."""
        from .common import BUSY_STALE_S
        try:
            return time.time() - self._file("run").stat().st_mtime < BUSY_STALE_S
        except OSError:
            return False

    def state(self) -> dict:
        try:
            return json.loads(self._file("state").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def set_state(self, state: str | None, summary: str = "", args: list[str] | None = None) -> None:
        """Write its state (None: remove it); args None keeps those of the state before."""
        f = self._file("state")
        try:
            if state is None:
                f.unlink(missing_ok=True)
                return
            if args is None:
                args = self.state().get("args", [])
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(json.dumps({"state": state, "t": time.time(), "summary": summary, "args": args}),
                         encoding="utf-8")
        except OSError:
            pass

    def heartbeat(self) -> None:
        """Mark this process as the job running: its id in the run file, touched every HEARTBEAT_S by a
        thread, removed at exit."""
        import atexit
        import os
        run = self._file("run")
        run.parent.mkdir(parents=True, exist_ok=True)
        run.write_text(str(os.getpid()), encoding="utf-8")

        def beat():
            while True:
                time.sleep(HEARTBEAT_S)
                try:
                    os.utime(run)
                except OSError:
                    return
        threading.Thread(target=beat, daemon=True).start()
        atexit.register(lambda: run.unlink(missing_ok=True))

    def start(self, args: list[str]) -> int | None:
        """Start `python -u -m MODULE ARGS` as its own process, detached from this one, its output
        appended to the log (cut first, a line with the time); None when it runs already. Returns its
        process id."""
        import subprocess
        import sys
        from .common import PROJECT_DIR, trim_log
        if self.running():
            return None
        log = self.log_file
        log.parent.mkdir(parents=True, exist_ok=True)
        trim_log(log)
        with open(log, "a", encoding="utf-8") as f:
            f.write(f"--- {self.title} started {time.strftime('%Y-%m-%d %H:%M')}\n")
        out = open(log, "ab")
        exe, env = python_exe()
        kw = {"cwd": PROJECT_DIR, "stdout": out, "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL,
              "env": env}
        if sys.platform == "win32":
            kw["creationflags"] = 0x00000008 | 0x00000200 | 0x08000000   # DETACHED, NEW_PROCESS_GROUP, NO_WINDOW
        else:
            kw["start_new_session"] = True
        return subprocess.Popen([exe, "-u", "-m", self.module, *args], **kw).pid

    def ask_stop(self) -> None:
        self.stop_file.parent.mkdir(parents=True, exist_ok=True)
        self.stop_file.write_text("stop", encoding="utf-8")

    def stop_asked(self, clear: bool = True) -> bool:
        """Whether a stop was asked (and the request removed, when clear)."""
        if self.stop_file.exists():
            if clear:
                self.stop_file.unlink(missing_ok=True)
            return True
        return False

    def status(self, n: int = 3, cut_off: str = "cut off") -> list[str]:
        """Running (with the process id) or how it last ended, and the last n lines of its log.
        cut_off: what a "started" state with no process running is called."""
        st = self.state()
        if self.running():
            try:
                pid = self._file("run").read_text(encoding="utf-8").strip()
            except OSError:
                pid = "?"
            head = f"running (process {pid})"
        elif st.get("state"):
            what = cut_off if st["state"] == "started" else st["state"]
            head = f"{what} {time.strftime('%Y-%m-%d %H:%M', time.localtime(st.get('t', 0)))}"
            if st.get("summary"):
                head += f": {st['summary']}"
        else:
            head = "not running" if self.log_file.exists() else "never run"
        return [f"{self.title[0].upper() + self.title[1:]}: {head}"] + [f"    {x}" for x in _tail(self.log_file, n)]
