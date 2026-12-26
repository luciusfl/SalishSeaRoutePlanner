"""Retries: how often a failed download is asked again, and how long between. Every retry of the
planner goes through here (common.http_bytes for every web request, and the tools' own loops for an
answer that came back wrong), so the rules are in one place.

Two kinds of failure, two rules:

  the request    an answer that came back wrong (an error answer to a good query, a blank chart
                 image, a corrupt block) or a failure of this request only: asked once more
                 (`attempts`), in a plan and in the background download alike. When a retry fails,
                 the next one seldom works (the user, 2026-12-25).
  the server     the server does not answer or refuses (no connection, 429, 502, 503, 504; 403 in
                 the background download): in a plan asked once more, then the plan goes on without
                 it (PLAN). In the background download (`set_background`) the server's gate
                 (`GATE`) holds every request to it, waiting 2 s, 4 s, 8 s ... doubling up to an hour,
                 then hourly, until the server answers again (BACKGROUND); a success resets it.

A wait is at least what the server asks (Retry-After), spread by a little chance (JITTER) so
repeated waits do not fall on the same second, and is cut short when the background download is
asked to stop (`sleep` raises Stopped).
"""
from __future__ import annotations

import random
import threading
import time
from dataclasses import dataclass, replace

JITTER = 0.1                 # each wait between 90 and 100 % of its value


class Stopped(BaseException):
    """A wait cut short: the background download was asked to stop. A BaseException, so the tools'
    `except Exception` around a fetch (go on without it) lets it through to the download's loop."""


@dataclass(frozen=True)
class Policy:
    """first_s: the wait before the first retry; max_s: the longest wait (the waits double up to it,
    then stay there); tries: tries in all, None for no limit."""
    first_s: float = 1.0
    max_s: float = 3600.0
    tries: int | None = 2

    def delay(self, n: int) -> float:
        """The wait before retry n + 1 (n retries made before): first_s x 2^n, at most max_s."""
        d = min(self.max_s, self.first_s * 2 ** min(n, 40))
        return d * random.uniform(1 - JITTER, 1)

    def with_first(self, first_s: float | None) -> "Policy":
        return self if first_s is None else replace(self, first_s=max(self.first_s, first_s))


PLAN = Policy(first_s=1.0, max_s=60.0, tries=2)          # one retry, then go on without it
BACKGROUND = Policy(first_s=2.0, max_s=3600.0, tries=None)   # 2, 4, 8 ... s, up to an hour, then hourly (the user, 2026-12-25)

_state = {"background": False, "stop": None, "log": None}


def set_background(stop=None, log=None) -> None:
    """This process is the background download: a server that does not answer is waited for
    (BACKGROUND). stop() -> bool: when true, a wait raises Stopped. log(message): where each wait is
    written (the job's log, jobs.logger); else stderr."""
    _state["background"] = True
    _state["stop"] = stop
    _state["log"] = log


def say(message: str) -> None:
    """A wait, in the background download's log (set_background), else on stderr."""
    log = _state["log"]
    if log is not None:
        log(message)
    else:
        import sys
        print(message, file=sys.stderr, flush=True)


def background() -> bool:
    return _state["background"]


def server_policy() -> Policy:
    """The policy for a server that does not answer, in this process."""
    return BACKGROUND if _state["background"] else PLAN


def sleep(seconds: float) -> None:
    """Wait, in steps of at most 5 s, raising Stopped when the background download is asked to stop."""
    end = time.monotonic() + max(0.0, seconds)
    while True:
        stop = _state["stop"]
        if stop is not None and stop():
            raise Stopped()
        left = end - time.monotonic()
        if left <= 0:
            return
        time.sleep(min(5.0, left))


def attempts(first_s: float = 1.0, tries: int = 2):
    """The tries of a request whose answer can come back wrong: yields 0, 1, ... (tries in all),
    waiting first_s, then double, between them. Use: `for attempt in retry.attempts(): ... return`,
    and after the loop what to do when every try came back wrong."""
    p = Policy(first_s=first_s, max_s=60.0, tries=tries)
    for n in range(tries):
        if n:
            sleep(p.delay(n - 1))
        yield n


class Gate:
    """Per server (host), shared by the threads of a process: after a failure every request to the
    server waits until the server's next try is due; the wait doubles with each failure in a row
    (Policy.delay) and a success resets it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._fails: dict[str, int] = {}
        self._due: dict[str, float] = {}

    def wait(self, host: str) -> None:
        while True:
            with self._lock:
                left = self._due.get(host, 0.0) - time.monotonic()
            if left <= 0:
                return
            sleep(left)

    def failed(self, host: str, policy: Policy, at_least: float = 0.0) -> float:
        """A failure: the server's next try put off by the next wait (at least at_least, what the
        server asked). Returns the wait."""
        with self._lock:
            n = self._fails.get(host, 0)
            self._fails[host] = n + 1
            wait = min(policy.max_s, max(policy.delay(n), at_least))
            self._due[host] = time.monotonic() + wait
        return wait

    def ok(self, host: str) -> None:
        with self._lock:
            self._fails.pop(host, None)
            self._due.pop(host, None)

    def failures(self, host: str) -> int:
        with self._lock:
            return self._fails.get(host, 0)


GATE = Gate()


def say_wait(seconds: float) -> str:
    """A wait in words: "4 s", "8 min", "1 h"."""
    if seconds < 90:
        return f"{seconds:.0f} s"
    if seconds < 5400:
        return f"{seconds / 60:.0f} min"
    return f"{seconds / 3600:.1f} h"
