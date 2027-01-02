"""Shared helpers: HTTP with retries and caching, time parsing, geometry, DeepZoom position links."""
from __future__ import annotations

import json
import math
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from zoneinfo import ZoneInfo

PROJECT_DIR = Path(__file__).resolve().parent.parent
CACHE_DIR = Path(os.environ.get("PLANNER_CACHE") or PROJECT_DIR / ".cache")   # another folder: a recorded plan made again (tools/replay.py)
LOCAL_TZ = ZoneInfo("America/Los_Angeles")
UTC = timezone.utc

M_PER_NM = 1852.0
FT_PER_M = 3.28084


def charted_m(m: float) -> float:
    """A depth as the ENCs write it, in metres rounded down to 0.1 m (18 ft, 5.486 m, is charted 5.4):
    what a charted depth is compared with (design/Charts.md)."""
    return math.floor(m * 10 + 1e-6) / 10

M_PER_DEG_LAT = 111_320.0      # metres in a degree of latitude (and of longitude at the equator)
KN_PER_MS = 1.94384
USER_AGENT = "RoutePlanner/1.0"


# ---------------------------------------------------------------- HTTP

class Service:
    """What the shared web code (http_bytes) needs to know about one server: how many requests at
    once, the least time between two, how many tries, the least wait after a 429, the windows of its
    request limit and what a request counts as there, and whether its failures are logged. The
    defaults suit a server with no known limit. tools/services.py has a subclass for each server
    with a limit or a quirk of its own, its numbers taken from datasources.md ("Request limit"):
    change both together. The quirks (a server that answers a good request with an error now and
    then, a blank image, a mirror) are methods of that subclass, used by the tools that ask it."""
    hosts: tuple[str, ...] = ()
    name = "other servers"
    at_once = 6               # requests in flight at once (threads), the rest wait their turn
    interval_s = 0.0          # least seconds between the starts of two requests of a run
    tries = 2                 # tries per request at most (fewer where a server asks for retries far apart)
    retry_wait_s = 0.0        # least wait before asking again after 429
    windows: tuple[tuple[float, float], ...] = ()   # (at most N, within so many seconds), counted across runs
    watched = False           # failures and refusals logged in SERVICE_LOG with the requests before
    gives_up_s = 0.0             # > 0: a plan asks it nothing more once requests in a row failed over this long (_note_answer)
    skip_after_failure_s = 0.0   # a plan asks it nothing for this long after the last check that found it down
                                 # (what it serves is fetched by the background download meanwhile)

    def cost(self, url: str) -> float:
        """What one request counts as in the windows."""
        return 1.0


_services: dict[str, Service] = {}
_default_service = Service()
_services_loaded = False


def register(svc: Service) -> Service:
    """Make svc the settings of its hosts (tools/services.py registers one instance per server)."""
    for h in svc.hosts:
        _services[h] = svc
    return svc


# A slow mode for long unattended runs (the user's request, 2026-12-18): with the environment variable
# PLANNER_SLOWDOWN set to a factor F > 1, every server takes one request at a time, at least F seconds
# apart (or F times its own spacing, if longer), and the allowances of its windows shorter than a day are
# divided by F; a day's allowance stays as published (it caps the day's use, not the pace).
# Unset (or 1), every server keeps the limits of datasources.md.
try:
    SLOWDOWN = max(1.0, float(os.environ.get("PLANNER_SLOWDOWN") or 1))
except ValueError:
    SLOWDOWN = 1.0


def _slow_down(svcs) -> None:
    for s in svcs:
        s.at_once = 1
        s.interval_s = max(s.interval_s * SLOWDOWN, SLOWDOWN)
        s.windows = tuple((max(1.0, n / SLOWDOWN) if w < 86400 else n, w) for n, w in s.windows)


def service(host_or_url: str) -> Service:
    """The settings of a server, by host or address."""
    global _services_loaded
    if not _services_loaded:
        _services_loaded = True
        from . import services  # noqa: F401  (registers the servers)
        if SLOWDOWN > 1:
            _slow_down(set(_services.values()) | {_default_service})
    host = urllib.parse.urlsplit(host_or_url).hostname if "/" in host_or_url else host_or_url
    return _services.get(host or "", _default_service)


_host_last: dict[str, float] = {}
_host_slots: dict[str, "threading.BoundedSemaphore"] = {}
_host_lock = threading.Lock()


def _slot(url: str):
    """The semaphore that limits parallel requests to url's host."""
    host = urllib.parse.urlsplit(url).hostname or ""
    with _host_lock:
        if host not in _host_slots:
            _host_slots[host] = threading.BoundedSemaphore(service(host).at_once)
        return _host_slots[host]


def _pace(url: str) -> None:
    """Wait until the server's interval_s has passed since the last request to it began."""
    host = urllib.parse.urlsplit(url).hostname or ""
    gap = service(host).interval_s
    if not gap:
        return
    while True:
        with _host_lock:
            now = time.monotonic()
            due = _host_last.get(host, 0.0) + gap
            if now >= due:
                _host_last[host] = now
                return
        time.sleep(due - now)


# The windows of the request limits (Service.windows) are counted in REQUEST_LOG (local only), which
# every run on this computer shares, so two plans at once, or one right after another, stay within
# them together; interval_s spaces the requests of one run, the windows hold the totals. A request
# whose window would need more than WINDOW_MAX_WAIT_S of waiting (an hour's or a day's allowance used
# up) is not sent: QuotaUsed says when the allowance frees again.
WINDOW_MAX_WAIT_S = 90.0
REQUEST_LOG = CACHE_DIR / "request_log.sqlite"


class QuotaUsed(RuntimeError):
    """A server's allowance (datasources.md) is used up for longer than a run can wait."""
    free_at = ""


_log_db = None
_log_lock = threading.Lock()
_log_broken = False


def _window_wait(host: str, windows, cost: float) -> None:
    """Wait until a request of this cost keeps every window of the host; then count it. Raises
    QuotaUsed when that would take longer than WINDOW_MAX_WAIT_S. If the count file can't be used,
    says so once and counts nothing (the run's own spacing still applies)."""
    import sqlite3
    global _log_db, _log_broken
    longest = max(w for _, w in windows)
    while True:
        with _log_lock:
            if _log_broken:
                return
            try:
                if _log_db is None:
                    REQUEST_LOG.parent.mkdir(parents=True, exist_ok=True)
                    _log_db = sqlite3.connect(REQUEST_LOG, timeout=30, check_same_thread=False, isolation_level=None)
                    _log_db.execute("CREATE TABLE IF NOT EXISTS hits (host TEXT, t REAL, n REAL)")
                    _log_db.execute("CREATE INDEX IF NOT EXISTS hits_host_t ON hits (host, t)")
                db = _log_db
                db.execute("BEGIN IMMEDIATE")            # one run at a time reads and adds: the count is shared
                now = time.time()
                db.execute("DELETE FROM hits WHERE host = ? AND t < ?", (host, now - longest))
                wait = 0.0
                for limit, span in windows:
                    rows = db.execute("SELECT t, n FROM hits WHERE host = ? AND t >= ? ORDER BY t",
                                      (host, now - span)).fetchall()
                    used = sum(n for _, n in rows)
                    if used + cost > limit:
                        free = used + cost - limit       # the oldest requests must leave the window
                        for t, n in rows:
                            free -= n
                            if free <= 0:
                                wait = max(wait, t + span - now + 0.05)
                                break
                        else:
                            wait = max(wait, span)       # a single request costs more than the window holds
                if wait <= 0:
                    db.execute("INSERT INTO hits VALUES (?, ?, ?)", (host, now, cost))
                db.execute("COMMIT")
            except sqlite3.Error as e:
                try:
                    _log_db.execute("ROLLBACK")
                except Exception:
                    pass
                _log_broken = True
                import sys
                print(f"request count file not usable ({e}): requests are spaced within this run only", file=sys.stderr)
                return
        if wait <= 0:
            return
        if wait > WINDOW_MAX_WAIT_S:
            when = datetime.fromtimestamp(time.time() + wait, LOCAL_TZ).strftime("%H:%M")
            e = QuotaUsed(f"{host}: its allowance of requests is used up (datasources.md); "
                          f"free again at about {when}")
            e.free_at = when
            raise e
        time.sleep(wait)


def retry_after(value: str | None) -> float:
    """Seconds to wait from a Retry-After header: delay-seconds or an HTTP date; 0 if absent or bad."""
    if not value:
        return 0.0
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        from email.utils import parsedate_to_datetime
        when = parsedate_to_datetime(value)
        return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError, IndexError):
        return 0.0


# Open connections kept per server and reused (HTTP keep-alive): a new HTTPS connection costs a
# TCP connect and a TLS handshake, about 0.2 s, and a plan makes hundreds of requests.
MAX_IDLE_PER_HOST = 8
# The time limits of a request (the user, 2026-12-25), as WinHTTP's four: finding the server's address
# (_resolve), connecting (TCP and TLS) and sending the request are fast whatever the answer's size, and
# get HTTP_SETUP_TIMEOUT_S each; receiving gets HTTP_RECEIVE_TIMEOUT_S for each wait for the next part
# of the answer (the server's work before its first reply, then each pause in the answer), not for the
# whole answer: a large answer that keeps coming takes as long as it needs. In the sample plans the
# longest of these waits was 2.8 s; every longer one was a stalled connection (steps of about 42 s, up to
# 197 s), which the retry on a new connection got through. The background download, which nobody waits
# for, gives receiving HTTP_RECEIVE_BACKGROUND_S. A caller may ask for less (timeout), never for more.
HTTP_SETUP_TIMEOUT_S = 10
HTTP_RECEIVE_TIMEOUT_S = 30         # the NOAA chart service took 19 s on 2026-12-25 (the user: 20 s too close)
HTTP_RECEIVE_BACKGROUND_S = 60
# A server whose connection fails this many times in a row (refused, not found or not connected within
# HTTP_SETUP_TIMEOUT_S, or closed before any reply) is asked nothing more in this run: every later request to it fails at once.
# A server that refuses this computer, or is down, then costs seconds, not every request's tries.
HOST_DOWN_AFTER = 3
_connect_fails: dict[str, int] = {}
_host_down: dict[str, str] = {}
_answer_fails: dict[str, tuple[int, float]] = {}      # host -> (requests in a row that failed, when the first did)


def _note_answer(host: str, svc: Service, ok: bool, why: str = "") -> None:
    """A request of a plan answered, or failed after its tries though the server was reached (502, 503, 504 or no
    answer in time). HOST_DOWN_AFTER failures in a row over at least Service.gives_up_s: the server is down for the
    rest of the run (_host_down). Shorter, it may be a hiccup."""
    if not svc.gives_up_s:
        return
    with _host_lock:
        if ok:
            _answer_fails.pop(host, None)
            return
        n, since = _answer_fails.get(host, (0, time.monotonic()))
        _answer_fails[host] = (n + 1, since)
        if n + 1 < HOST_DOWN_AFTER or time.monotonic() - since < svc.gives_up_s or host in _host_down:
            return
        _host_down[host] = f"{n + 1} requests in a row failed ({why})"
    import sys
    print(f"{host} is not answering: asked nothing more in this run", file=sys.stderr)
    _note_failure(host, f"not answering ({_host_down[host]})")

# The Canadian servers have stopped answering this computer for hours (the CHS chart service on
# 2026-12-16, NONNA on 2026-12-17). To tell whether that follows our own bursts of requests, every
# request to them is timed, and SERVICE_LOG (local only) gets a line when one of them fails or
# refuses (with the requests sent to it in the minutes before) and, at the end of each run that
# asked them anything, the run's count and its busiest minute.
SERVICE_LOG = CACHE_DIR / "service_log.txt"
_requests: dict[str, list[float]] = {}
_logged_down: set[str] = set()


REPLACE_TRIES = 5               # Windows: another process may have the file open for a moment


@contextmanager
def atomic_file(path):
    """Write a file whole or not at all: yields a temporary path beside path, unique to this process
    and thread (so two runs, a plan and the background download, never share one), which replaces path
    when the block ends without an error (tried REPLACE_TRIES times, as Windows refuses while another
    process reads the file); on an error it is removed and path is left as it was. Its name ends in
    .tmp, which the readers of a folder skip. Use: `with atomic_file(p) as tmp: tmp.write_bytes(b)`."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        yield tmp
        for i in range(REPLACE_TRIES):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if i == REPLACE_TRIES - 1:
                    raise
                time.sleep(0.2 * (i + 1))
    finally:
        tmp.unlink(missing_ok=True)


def write_atomic(path, data: bytes | str) -> None:
    """Write bytes, or text as UTF-8, to path whole or not at all (atomic_file)."""
    with atomic_file(path) as tmp:
        tmp.write_bytes(data.encode("utf-8") if isinstance(data, str) else data)


def save_npz(path, compressed: bool = True, **arrays) -> None:
    """numpy arrays to an .npz file whole or not at all (atomic_file); written through an open file, as
    numpy adds .npz to a name that lacks it."""
    import numpy as np
    with atomic_file(path) as tmp, open(tmp, "wb") as f:
        (np.savez_compressed if compressed else np.savez)(f, **arrays)


# The records written by hand in .cache/ (passes.json, bridges.json ...): every tool reads them here, so
# a trial copy (records_from: the pass line editor's drawn line) is seen by all of them at once.
_record_paths: dict[str, Path] = {}
_records_mem: dict[Path, tuple[float, object]] = {}


def record_path(name: str) -> Path:
    """The file of the records NAME ("passes" -> .cache/passes.json), or its trial copy (records_from)."""
    return _record_paths.get(name, CACHE_DIR / f"{name}.json")


def records(name: str, key: str | None = None):
    """The hand-written records of .cache/NAME.json: the list under key (default NAME, "passes" for
    passes.json), read once and again only when the file changes; [] when it is missing or unreadable.
    Shared: copy a record before changing it."""
    path = record_path(name)
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return []
    hit = _records_mem.get(path)
    if hit and hit[0] == mtime:
        doc = hit[1]
    else:
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        _records_mem[path] = (mtime, doc)
    return doc.get(key or name, []) if isinstance(doc, dict) else []


@contextmanager
def records_from(name: str, path):
    """Within the block every tool reads the records NAME from path (a trial copy)."""
    old = _record_paths.get(name)
    _record_paths[name] = Path(path)
    try:
        yield
    finally:
        if old is None:
            _record_paths.pop(name, None)
        else:
            _record_paths[name] = old


LOG_KEEP_BYTES = 200_000        # the background jobs' logs: the last this many bytes kept (several full runs)
SERVICE_LOG_KEEP_DAYS = 90      # service_log.txt: the lines of the last this many days kept
_service_log_trimmed = False


def trim_log(path, keep_bytes: int = LOG_KEEP_BYTES) -> None:
    """Cut a log file to its last keep_bytes, from a line start (no half line kept); nothing when smaller."""
    try:
        if path.stat().st_size <= keep_bytes:
            return
        with open(path, "rb") as f:
            f.seek(-keep_bytes, 2)
            tail = f.read()
        nl = tail.find(b"\n")
        path.write_bytes(tail[nl + 1:] if nl >= 0 else b"")
    except OSError:
        pass


def trim_log_days(path, days: int) -> None:
    """Drop the lines of a log older than DAYS, each line starting with its time "YYYY-MM-DD HH:MM:SS";
    a line without one (a continuation) goes with the line before it."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
    except OSError:
        return
    cut = time.strftime("%Y-%m-%d", time.localtime(time.time() - days * 86400))
    keep, on = [], False
    for ln in lines:
        if len(ln) >= 10 and ln[4] == "-" and ln[7] == "-" and ln[:4].isdigit():
            on = ln[:10] >= cut
        if on:
            keep.append(ln)
    if len(keep) < len(lines):
        try:
            path.write_text("".join(keep), encoding="utf-8")
        except OSError:
            pass


def _log_service(line: str) -> None:
    global _service_log_trimmed
    if not _service_log_trimmed:                 # once a run: the last SERVICE_LOG_KEEP_DAYS days kept
        _service_log_trimmed = True
        trim_log_days(SERVICE_LOG, SERVICE_LOG_KEEP_DAYS)
    try:
        with open(SERVICE_LOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + line + "\n")
    except OSError:
        pass


def _recent(host: str) -> str:
    now = time.time()
    ts = _requests.get(host, [])
    return ", ".join(f"{sum(1 for t in ts if now - t <= m * 60)} in the last {m} min" for m in (1, 5, 15, 60)) + \
        f", {len(ts)} in this run"


def _note_failure(host: str, what: str) -> None:
    if service(host).watched:
        _log_service(f"{host}: {what}; requests before: {_recent(host)}")


def _service_summary() -> None:
    for host, ts in _requests.items():
        if ts:
            per_min: dict[int, int] = {}
            for t in ts:
                per_min[int(t // 60)] = per_min.get(int(t // 60), 0) + 1
            _log_service(f"{host}: run ended, {len(ts)} requests over {(ts[-1] - ts[0]) / 60:.0f} min, "
                         f"busiest minute {max(per_min.values())}" + (f"; stopped answering: {_host_down[host]}" if host in _host_down else ""))


import atexit
atexit.register(_service_summary)


class _ConnectError(OSError):
    """No answer from the server: the connection could not be made, or a new one was closed before
    any reply. Not a failure in the middle of an answer (a large answer the server drops)."""
_idle: dict[tuple[str, str, int], list] = {}
_pool_lock = None
_tls = None
_proxied: bool | None = None


def _resolve(host: str, port: int, timeout: float) -> None:
    """Find the server's address within timeout, once a run per server (the system keeps the answer,
    so the connection's own lookup then returns at once). Python's lookup has no time limit of its
    own: it runs in a thread, and one that takes longer is left to finish while this raises
    _ConnectError. Through a proxy the proxy looks the name up: nothing to do."""
    import socket
    import threading
    if host in _resolved:
        return
    out: dict = {}

    def look():
        try:
            socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            out["ok"] = True
        except OSError as e:
            out["err"] = e
    t = threading.Thread(target=look, daemon=True)
    t.start()
    t.join(timeout)
    if "ok" in out:
        _resolved.add(host)
        return
    raise _ConnectError(f"{host}: " + (f"name not found ({out['err']})" if "err" in out else
                                       f"name not found within {timeout:g} s"))


_resolved: set[str] = set()


def tls_context():
    """The checks of a secure connection: the computer's root certificates, or, where Python finds none
    (python.org's Python on a Mac until its certificate step is run), those of the certifi package."""
    import ssl
    ctx = ssl.create_default_context()
    if not ctx.cert_store_stats()["x509_ca"]:
        import certifi
        ctx.load_verify_locations(certifi.where())
    return ctx


def _connection(scheme: str, host: str, port: int, timeout: float):
    """An idle connection to the server, or a new one: (connection, reused). Finding the address and
    connecting (TCP and TLS) are given min(timeout, HTTP_SETUP_TIMEOUT_S); _fetch sets the limits of
    sending and receiving on it."""
    import http.client
    import threading
    global _pool_lock, _tls
    if _pool_lock is None:
        _pool_lock = threading.Lock()
    with _pool_lock:
        idle = _idle.get((scheme, host, port))
        if idle:
            c = idle.pop()
            return c, True
        if scheme == "https" and _tls is None:
            _tls = tls_context()
    setup = min(timeout, HTTP_SETUP_TIMEOUT_S)
    _resolve(host, port, setup)
    if scheme == "https":
        c = http.client.HTTPSConnection(host, port, timeout=setup, context=_tls)
    else:
        c = http.client.HTTPConnection(host, port, timeout=setup)
    try:
        c.connect()
    except OSError as e:
        c.close()
        raise _ConnectError(f"{host}: {e or type(e).__name__}") from e
    return c, False


def _step_timeout(c, seconds: float) -> None:
    """The limit of the connection's next sends or reads."""
    c.timeout = seconds
    if c.sock is not None:
        c.sock.settimeout(seconds)


def _release(key, c) -> None:
    with _pool_lock:
        idle = _idle.setdefault(key, [])
        if len(idle) < MAX_IDLE_PER_HOST:
            idle.append(c)
            return
    c.close()


def _fetch(url: str, body: bytes | None, timeout: float) -> bytes:
    """One request on a kept-alive connection, following redirects. HTTP errors are raised as
    urllib.error.HTTPError, like urlopen does. A kept connection the server has closed meanwhile
    is replaced by a new one, once."""
    import http.client
    import io
    method = "POST" if body is not None else "GET"
    for _ in range(6):                                   # redirects
        u = urllib.parse.urlsplit(url)
        scheme = u.scheme.lower()
        port = u.port or (443 if scheme == "https" else 80)
        key = (scheme, u.hostname or "", port)
        path = (u.path or "/") + (f"?{u.query}" if u.query else "")
        headers = {"User-Agent": USER_AGENT, "Accept-Encoding": "identity"}
        if body is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        for fresh in range(2):
            c, reused = _connection(*key, timeout)
            dropped = (http.client.RemoteDisconnected, http.client.BadStatusLine, ConnectionResetError,
                       BrokenPipeError, ConnectionAbortedError)
            try:
                _step_timeout(c, min(timeout, HTTP_SETUP_TIMEOUT_S))      # sending
                c.request(method, path, body=body, headers=headers)
                _step_timeout(c, receive_timeout(timeout))               # each wait for the answer
                r = c.getresponse()
            except dropped as e:
                c.close()
                if reused and fresh == 0:
                    continue                             # the server closed the idle connection
                # a new connection closed before any reply: the server refuses (counts as no answer)
                raise _ConnectError(f"{key[1]}: closed before any reply ({type(e).__name__})") from e
            except BaseException:
                c.close()
                raise
            try:
                data = r.read()
            except dropped:
                c.close()
                if reused and fresh == 0:
                    continue
                raise                                    # dropped in the middle of an answer
            except BaseException:
                c.close()
                raise
            if r.will_close:
                c.close()
            else:
                _release(key, c)
            break
        if r.status in (301, 302, 303, 307, 308) and r.getheader("Location"):
            url = urllib.parse.urljoin(url, r.getheader("Location"))
            if r.status == 303 or (r.status in (301, 302) and method == "POST"):
                method, body = "GET", None
            continue
        if r.status >= 400:
            raise urllib.error.HTTPError(url, r.status, r.reason, r.headers, io.BytesIO(data))
        return data
    raise urllib.error.URLError(f"too many redirects: {url}")


def _use_proxy() -> bool:
    """A proxy set in the environment (HTTPS_PROXY etc.): then urllib, which honours it."""
    global _proxied
    if _proxied is None:
        _proxied = bool(urllib.request.getproxies())
    return _proxied


BUSY_DIR = CACHE_DIR / "busy"   # local only: the background jobs' logs and heartbeat files
BUSY_STALE_S = 90                # a heartbeat file older than this: its job ended without removing it
BACKGROUND_GAP_S = 3.0           # the background download: at least this long between its requests
_background = {"on": False, "last": 0.0}
_bg_lock = threading.Lock()


def background_mode(stop=None, log=None) -> None:
    """This process is the background download: it keeps BACKGROUND_GAP_S between its requests, one
    at a time, and waits for a server that does not answer (retry.set_background; stop() -> bool cuts
    a wait short; log(message) writes each wait in the job's log, jobs.logger). It does not wait for plans: it runs at idle priority (prime._low_priority), so the
    computer's scheduler gives a plan the time it needs (the user, 2026-12-23)."""
    from . import retry
    _background["on"] = True
    retry.set_background(stop, log)


def _background_wait() -> None:
    with _bg_lock:                               # one request at a time
        gap = _background["last"] + BACKGROUND_GAP_S - time.time()
        if gap > 0:
            time.sleep(gap)
        _background["last"] = time.time()


def receive_timeout(timeout: float | None = None) -> float:
    """The limit of each wait for the answer: HTTP_RECEIVE_TIMEOUT_S, in the background download
    HTTP_RECEIVE_BACKGROUND_S; timeout, if shorter."""
    from . import retry
    most = HTTP_RECEIVE_BACKGROUND_S if retry.background() else HTTP_RECEIVE_TIMEOUT_S
    return min(timeout or most, most)


def http_bytes(url: str, params: dict | None = None, timeout: float | None = None, retries: int = 2,
               post: bool = False) -> bytes:
    """GET (or form POST) a URL and return the body, on a kept-alive connection to the server.
    At most its Service.at_once requests run at once per server; the rest wait their turn (its
    windows and interval_s). The retries follow tools/retry.py: a failure is asked once more at most
    (retries, the server's Service.tries, retry.PLAN), after about 1 s, or as long as the server's
    Retry-After asks (after a 429 at least its retry_wait_s), at most a minute; a 4xx other than 429
    is not asked again. After HOST_DOWN_AFTER failed connections in a row to a server, raises
    RuntimeError at once for every request to it in the rest of the run. In the background download
    (retry.set_background) a server that does not answer or refuses (no connection, 403, 429, 502,
    503, 504) is waited for instead, its gate doubling the wait from 2 s to an hour and then hourly
    (retry.BACKGROUND, retry.GATE), each wait a line in the download's log (retry.say).
    A server with gives_up_s is also left alone when it is reached but keeps failing (_note_answer)."""
    import http.client
    import sys
    from . import retry
    body = None
    if params and post:
        body = urllib.parse.urlencode(params).encode()
    elif params:
        url = url + ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    elif post:
        body = b""
    last: Exception | None = None
    timeout = receive_timeout(timeout)            # never longer; setup steps get at most HTTP_SETUP_TIMEOUT_S
    slot = _slot(url)
    host = urllib.parse.urlsplit(url).hostname or ""
    svc = service(host)
    tries = max(1, min(retries, svc.tries, retry.PLAN.tries))
    bg = retry.background()
    n = 0                                          # tries of this request since the server last failed it as a server
    if not bg and svc.skip_after_failure_s and (since := server_down(host, svc.skip_after_failure_s)) is not None:
        raise RuntimeError(f"{host} not answering at {time.strftime('%H:%M', time.localtime(since))}: "
                           "not asked again for now (the background download fetches its data)")
    while True:
        if not bg and host in _host_down:
            raise RuntimeError(f"{host} not answering: {_host_down[host]}")
        if bg:
            retry.GATE.wait(host)
            _background_wait()
        n += 1
        server_wait: float | None = None           # set: the server failed (not this request), at least this long
        try:
            with slot:
                if not bg and host in _host_down:
                    raise RuntimeError(f"{host} not answering: {_host_down[host]}")
                if svc.windows:
                    _window_wait(host, svc.windows, svc.cost(url))
                    if not bg and host in _host_down:      # given up while this one waited its turn
                        raise RuntimeError(f"{host} not answering: {_host_down[host]}")
                _pace(url)
                if svc.watched:
                    _requests.setdefault(host, []).append(time.time())
                if _use_proxy():
                    req = urllib.request.Request(url, data=body, headers={"User-Agent": USER_AGENT})
                    with urllib.request.urlopen(req, timeout=timeout, context=tls_context()) as r:
                        return r.read()
                data = _fetch(url, body, timeout)
            with _host_lock:
                _connect_fails.pop(host, None)
            if not bg:
                _note_answer(host, svc, True)
            if bg:
                retry.GATE.ok(host)
            if svc.skip_after_failure_s:
                _note_status(host, True)
            return data
        except _ConnectError as e:
            last, server_wait = e, 0.0
            if isinstance(e.__cause__, TimeoutError):
                _log_service(f"{host}: not connected within {HTTP_SETUP_TIMEOUT_S:g} s")
            if not bg:
                with _host_lock:
                    k = _connect_fails[host] = _connect_fails.get(host, 0) + 1
                    if k >= HOST_DOWN_AFTER and host not in _host_down:
                        _host_down[host] = f"{k} connections in a row failed ({str(e)[len(host) + 2:][:60]})"
                        print(f"{host} is not answering: asked nothing more in this run", file=sys.stderr)
                        _note_failure(host, f"not answering ({_host_down[host]})")
                    down = _host_down.get(host)
                if down:
                    raise RuntimeError(f"{host} not answering: {down}") from e
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (403, 429, 503):
                _note_failure(host, f"HTTP {e.code}")
            asked = retry_after(e.headers.get("Retry-After"))
            if e.code == 429:
                server_wait = max(asked, svc.retry_wait_s)
            elif e.code in (502, 503, 504) or (bg and e.code == 403):
                server_wait = asked
            elif e.code < 500:
                raise
        except (OSError, http.client.HTTPException) as e:   # timeouts, resets after a reply began, TLS
            last = e
            if isinstance(e, TimeoutError):           # every server: to see whether the limits fit (the user, 2026-12-25)
                _log_service(f"{host}: no answer within {timeout:g} s (HTTP_RECEIVE_TIMEOUT_S)")
        if bg and server_wait is not None:         # the background download waits for the server
            if svc.skip_after_failure_s:
                _note_status(host, False)          # each check, so plans know how fresh the result is
            wait = retry.GATE.failed(host, retry.BACKGROUND, server_wait)
            retry.say(f"{svc.name if svc.hosts else host}: {_why(last)}; asking again in {retry.say_wait(wait)}")
            n = 0
            continue
        if n >= tries:
            break
        retry.sleep(min(retry.PLAN.max_s, max(retry.PLAN.delay(n - 1), server_wait or 0.0)))
    _note_failure(host, f"failed after {n} tries ({type(last).__name__}: {str(last)[:80]})")
    if not bg and (isinstance(last, TimeoutError) or (isinstance(last, urllib.error.HTTPError) and last.code in (502, 503, 504))):
        _note_answer(host, svc, False, _why(last))
    if not bg and svc.skip_after_failure_s and not (isinstance(last, urllib.error.HTTPError) and last.code < 500
                                                    and last.code != 429):
        _note_status(host, False)                # the server failed, not this request: skipped for a while
    raise RuntimeError(f"GET failed after {n} tries: {url}") from last


SERVER_STATUS = CACHE_DIR / "busy" / "server_status.json"   # host -> {"up", "checked", "since"} (local only)
STATUS_EVERY_S = 60.0          # an unchanged "up" is written again at most this often (a download asks every 3 s)
_status: dict | None = None    # as this run last read or wrote it


def _status_read() -> dict:
    try:
        d = json.loads(SERVER_STATUS.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def server_status(host: str) -> dict | None:
    """The result of the last check of the server by any run, a plan or the background download: {"up",
    "checked": when (epoch s), "since": since when it has been up or down}; None when never checked.
    Read once a run."""
    global _status
    with _host_lock:
        if _status is None:
            _status = _status_read()
        return _status.get(host)


def server_down(host: str, within_s: float) -> float | None:
    """When the server was last found down, if that check is less than within_s old; else None: up, never
    checked, or a check too old to go by (the background download that renews it has stopped), so the
    caller asks the server itself."""
    st = server_status(host)
    if not st or st.get("up") or not 0 <= time.time() - st.get("checked", 0) < within_s:
        return None
    return st["checked"]


def _note_status(host: str, up: bool) -> None:
    """Write down the result of a check just made, with its time: every failure, every change, and an
    unchanged "up" once in STATUS_EVERY_S."""
    global _status
    now = time.time()
    old = server_status(host)
    if up and old and old.get("up") and 0 <= now - old.get("checked", 0) < STATUS_EVERY_S:
        return
    with _host_lock:
        d = _status_read()                      # another run may have written since
        old = d.get(host) or {}
        d[host] = {"up": up, "checked": now, "since": old["since"] if old.get("up") is up and "since" in old else now}
        _status = d
        try:
            write_atomic(SERVER_STATUS, json.dumps(d))
        except OSError:
            pass


def server_status_lines() -> list[str]:
    """The servers whose status is kept, for `prime --status`."""
    at = lambda t: time.strftime("%Y-%m-%d %H:%M", time.localtime(t))
    return [f"{service(h).name}: {'answering' if x['up'] else 'not answering'} since {at(x['since'])}, last checked {at(x['checked'])}"
            for h, x in _status_read().items()]


def _why(ex: Exception | None) -> str:
    """A failure in a few words, for the background download's log."""
    if isinstance(ex, urllib.error.HTTPError):
        return f"HTTP {ex.code}"
    return f"{type(ex).__name__}: {str(ex)[:60]}" if ex else "failed"


def http_head(url: str, timeout: float | None = None) -> dict:
    """The headers of url (HEAD request, redirects followed), e.g. Content-Length and Last-Modified
    of a PDF, to see whether it changed without downloading it."""
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": USER_AGENT})
    with _slot(url):
        host = urllib.parse.urlsplit(url).hostname or ""
        svc = service(host)
        if svc.windows:
            _window_wait(host, svc.windows, svc.cost(url))
        _pace(url)
        with urllib.request.urlopen(req, timeout=receive_timeout(timeout), context=tls_context()) as r:   # one limit for every step here
            return dict(r.headers.items())


def http_json(url: str, params: dict | None = None, timeout: float | None = None, post: bool = False, retries: int = 2):
    return json.loads(http_bytes(url, params, timeout, retries, post=post))


# ---------------------------------------------------------------- fetch cycle of the files in git
# Git does not keep a file's modification time: a clone or checkout dates every file to that moment,
# so a year-old file would look new. The files of .cache/ kept in git therefore have their fetch time
# in .cache/fetch_cycle.json (in git), by family: files fetched from one source and refreshed together
# (the 414 Canadian chart land tiles, the datums of every NOAA station ...). A family's age is that of
# its oldest file; when it is due, the whole family is fetched again.
# fetch_cycle.json holds the times of the data as it is in git, and only `tools.refresh --ship` changes
# it. What this computer fetched since is in fetch_cycle_local.json (local only); per family the later
# of the two counts (_cycle_read).
FETCH_CYCLE = CACHE_DIR / "fetch_cycle.json"
FETCH_CYCLE_LOCAL = CACHE_DIR / "fetch_cycle_local.json"
CYCLE_FILE_SLACK_S = 60          # a file may be this much younger than its noted fetch (written just before the note)
_MDAPI = "https://api.tidesandcurrents.noaa.gov/mdapi/prod/webapi"
_IWLS = "https://api-iwls.dfo-mpo.gc.ca/api/v1"
_ENCD = "https://gis.charttools.noaa.gov/arcgis/rest/services/encdirect"
# A family is a folder of .cache/ (its name ends in "/": every file in it) or a single file, named by
# its path in .cache/. name: (refresh days or None; the rule in words; for a family fetched by
# cached_json, the address of one of its files, {0} being the file's name without its extension)
FAMILIES = {
    "chs_land/": (365, "fetched again together by uv run -m tools.chs --build (about 10 min) or by the background download when due", None),
    "datums/": (90, None, (_MDAPI + "/stations/{0}/datums.json", None)),
    "chs_metadata/": (90, None, (_IWLS + "/stations/{0}/metadata", None)),
    "chs_height_types.json": (365, None, (_IWLS + "/height-types", None)),
    "enc_layers/": (30, None, (_ENCD + "/{0}/MapServer", {"f": "json"})),
    "noaa_tide_stations.json": (7, None, (_MDAPI + "/stations.json", {"type": "tidepredictions"})),
    "noaa_current_stations.json": (7, None, (_MDAPI + "/stations.json", {"type": "currentpredictions"})),
    "chs_stations.json": (7, None, (_IWLS + "/stations", {"chs-region-code": "PAC"})),
    "bluetopo_scheme.gpkg": (7, None, None),
    "enc_clearances.json": (90, None, None),
    "enc_surveys.json": (365, None, None),
    "chs_clearances.json": (90, "fetched by uv run -m tools.chs --clearances (about 11 min) or by the background download when due", None),
    "enc_named_waters.json": (365, None, None),
    "nws_zones.json": (365, None, None),
    "ec_marine_zones.json": (365, None, None),
    "osm_marinas.json": (365, None, None),
    "marinas.json": (365, "rebuilt by uv run -m tools.marinas --update; each marina's site read again after a year", None),
    "VHF.json": (365, "checked by hand against its sources (the pilots, 33 CFR 161.12); marinas.py --build reminds after a year", None),
    "coastpilot/": (30, "checked monthly against NOAA's PDF of each chapter (size and date); read again when it changed", None),
    "sailingdirections_pac201.json": (365, "checked yearly against the CHS listing (a new edition has a new address); read again when it changed", None),
    "sailingdirections_pac202.json": (365, "checked yearly against the CHS listing (a new edition has a new address); read again when it changed", None),
    "anchorages.json": (None, "written by hand; checked by uv run -m tools.anchorages --build after an edit or a new edition", None),
    "passes.json": (365, "written by hand; checked yearly by the background download (refresh.py: anchorages.check_bridge_quotes against the current pilot text; a quote not found is listed in .cache/busy/records_to_review.json)", None),
    "bridges.json": (365, "written by hand; checked yearly by the background download (refresh.py: anchorages.check_bridge_quotes against the current pilot text; a quote not found is listed in .cache/busy/records_to_review.json)", None),
    "mooring_buoys.json": (365, "fetched again yearly by the background download (refresh.py: anchorages.build_buoys, the Washington State Parks list); the Canadian parks written by hand from the BC Parks and Parks Canada pages", None),
    "magvar/": (None, "computed for each new year (WMM2025); old years go with refresh --ship", None),
    "sscofs_grid.npz": (None, "fetched again when the SSCOFS mesh changes (element count)", None),
    "leaflet/": (None, "never: a fixed version", None),
    "fonts/": (None, "never: a fixed version", None),
}
# where each family comes from, written into its entry in fetch_cycle.json (see datasources.md)
SOURCES = {
    "chs_land/": "CHS ENC Maritime Chart Service (egisp.dfo-mpo.gc.ca): land and chart coverage of the Canadian charts",
    "datums/": "NOAA CO-OPS metadata API (api.tidesandcurrents.noaa.gov/mdapi): datums of each tide station",
    "chs_metadata/": "CHS IWLS API (api-iwls.dfo-mpo.gc.ca): metadata and published heights of each CHS station",
    "chs_height_types.json": "CHS IWLS API (api-iwls.dfo-mpo.gc.ca): the height types (HHWLT …)",
    "enc_layers/": "NOAA ENC Direct (gis.charttools.noaa.gov/arcgis/rest/services/encdirect): the layer list of each chart scale",
    "noaa_tide_stations.json": "NOAA CO-OPS metadata API (api.tidesandcurrents.noaa.gov/mdapi): tide prediction stations",
    "noaa_current_stations.json": "NOAA CO-OPS metadata API (api.tidesandcurrents.noaa.gov/mdapi): current prediction stations",
    "chs_stations.json": "CHS IWLS API (api-iwls.dfo-mpo.gc.ca): stations of the Pacific region",
    "bluetopo_scheme.gpkg": "NOAA BlueTopo tile scheme (noaa-ocs-nationalbathymetry-pds.s3.amazonaws.com)",
    "enc_clearances.json": "NOAA ENC Direct (gis.charttools.noaa.gov): bridges and overhead cables, all scales",
    "enc_surveys.json": "NOAA ENC Direct (gis.charttools.noaa.gov): the waters graded poorly surveyed and those without a grade, harbour charts",
    "chs_clearances.json": "CHS ENC Maritime Chart Service (egisp.dfo-mpo.gc.ca): bridges, overhead cables and pipes of the Canadian charts",
    "enc_named_waters.json": "NOAA ENC Direct (gis.charttools.noaa.gov): named sea areas",
    "nws_zones.json": "NWS API (api.weather.gov/zones/marine): outlines of the US marine zones of the Salish Sea, thinned to 100 m",
    "ec_marine_zones.json": "Environment and Climate Change Canada (api.weather.gc.ca, marine-standard-forecast-zones): outlines of the marine forecast areas",
    "osm_marinas.json": "OpenStreetMap via the Overpass API (overpass-api.de): marinas, fuel and dump stations",
    "marinas.json": "built by marinas.py from osm_marinas.json, the Coast Pilot and PAC 201 text and the marinas' own web sites",
    "VHF.json": "written by hand from the US Coast Pilot, PAC 201 and 33 CFR 161.12 (ecfr.gov)",
    "coastpilot/": "NOAA US Coast Pilot 10, chapters 7 and 8 (nauticalcharts.noaa.gov/publications/coast-pilot/files/cp10/)",
    "sailingdirections_pac201.json": "CHS Sailing Directions PAC 201, from the link on charts.gc.ca/publications/sailingdirections-instructionsnautiques-eng.html",
    "sailingdirections_pac202.json": "CHS Sailing Directions PAC 202, from the link on charts.gc.ca/publications/sailingdirections-instructionsnautiques-eng.html",
    "anchorages.json": "written by hand from the US Coast Pilot and PAC 201",
    "passes.json": "written by hand from the US Coast Pilot 7, PAC 201 and the NOAA ENC: tidal-gate stations, areas, least depths and cautions of the passes",
    "bridges.json": "written by hand from the US Coast Pilot 7, PAC 201 and 33 CFR 117 (govinfo.gov annual edition; cited at ecfr.gov)",
    "mooring_buoys.json": "Washington State Parks buoy list (services5.arcgis.com/4LKAHwqnBooVDUlX/arcgis/rest/services/Parks_Mooring_Buoys) and moorage rules (parks.wa.gov); BC Parks (bcparks.ca) and Parks Canada (parks.canada.ca) park pages, written by hand",
    "magvar/": "World Magnetic Model WMM2025 (NOAA NCEI and BGS), computed with pygeomag",
    "sscofs_grid.npz": "NOAA SSCOFS model mesh (opendap.co-ops.nos.noaa.gov/thredds)",
    "leaflet/": "Leaflet 1.9.4, npm package (registry.npmjs.org/leaflet)",
    "fonts/": "Archivo v25 (SIL Open Font License), the WOFF2 files Google Fonts serves (fonts.gstatic.com)",
}
STALE_NOTES: list[str] = []      # families due that are refreshed by a command, not during a plan (for the plan's notes)
_stale: dict[str, dict] = {}     # what -> {fetched, server}: kept data used past its refresh because the server did not answer
STALE_USED = 0                   # how many times; a path-finder tile painted from such data is not kept


def stale_used(what: str, fetched: float | None, server: str) -> None:
    """Data due to be fetched again whose server did not answer was used as kept (the plan goes on with
    it): one warning per kind of data (stale_warnings), with the oldest fetch date used."""
    global STALE_USED
    with _cycle_lock:
        STALE_USED += 1
        server = server.split(" (")[0]                 # "NOAA chart server (ENC Direct, …)": the name only
        e = _stale.setdefault(what, {"fetched": fetched, "server": server, "said": None})
        if fetched is not None and (e["fetched"] is None or fetched < e["fetched"]):
            e["fetched"] = fetched
        first = e.get("said") is None
        e["said"] = True
    if first:
        print(f"{server} did not answer: {what} used as kept on this computer, though due to be fetched again",
              file=sys.stderr)


_missing: dict[str, str] = {}   # what -> server: data a server did not give, the plan made without it
SERVER_DOWN = (RuntimeError, OSError, ValueError)   # a request that got no usable answer (urllib errors are OSError)


def data_missing(what: str, url: str) -> None:
    """A server did not answer for data the plan can go on without (station predictions): one warning
    per kind (missing_warnings), one console line."""
    server = service(urllib.parse.urlsplit(url).hostname or "").name.split(" (")[0]
    with _cycle_lock:
        first = what not in _missing
        _missing.setdefault(what, server)
    if first:
        from .progress import tell
        tell(f"{server} did not answer: {what} left out of this plan")


def missing_warnings() -> list[str]:
    """For the plan's warnings: each kind of data left out because its server did not answer."""
    return [f"Data missing: {what} could not be fetched, as the {server} did not answer, so this plan was made "
            f"without them and what depends on them is left out or less exact. Plan again once it answers."
            for what, server in sorted(_missing.items())]


DUE_WARN_FRACTION = 0.10   # a plan warns of kept data overdue by more than this part of its refresh interval (the user, 2026-12-25)
_due_used: dict[str, dict] = {}   # what -> {fetched, since, days}: due data a plan used, overdue by more than that


def used_due(what: str, fetched: float | None, since: float | None, interval_days: float) -> None:
    """A plan used kept data that fell due at `since` (epoch s), refreshed every interval_days: a warning
    (due_warnings) only when it is overdue by more than DUE_WARN_FRACTION of that interval (100 days:
    none up to 110 days after its fetch), one per kind of data, with the oldest fetch used."""
    if since is None or not interval_days or time.time() - since <= DUE_WARN_FRACTION * interval_days * 86400:
        return
    with _cycle_lock:
        e = _due_used.setdefault(what, {"fetched": fetched, "since": since, "days": interval_days})
        if fetched is not None and (e["fetched"] is None or fetched < e["fetched"]):
            e["fetched"] = fetched
        e["since"] = min(e["since"], since)


def due_warnings() -> list[str]:
    """For the plan's warnings: each kind of kept data a plan used though overdue (used_due)."""
    out = []
    for what, e in sorted(_due_used.items()):
        when = f", fetched {time.strftime('%Y-%m-%d', time.localtime(e['fetched']))}" if e["fetched"] else ""
        late = (time.time() - e["since"]) / 86400
        ago = f"{late:.0f} day{'' if round(late) == 1 else 's'} ago"
        out.append(f"Out-of-date data used{when}: {what} were due to be fetched again {ago} (they are "
                   f"refreshed every {e['days']:g} days). The background download fetches them; this plan used the "
                   f"copy kept on this computer.")
    return out


REFRESH_WANTED = CACHE_DIR / "busy" / "refresh_wanted.json"   # what plans used as kept though due (local only)
_wanted: dict[str, dict] = {}
_wanted_registered = False


def want_refresh(kind: str, ident: str, item: dict | None = None) -> None:
    """A plan used kept data that is due (a family, a stored answer, a path finder tile, the hazard
    list): put it on the background download's list (refresh.py), written when the run ends."""
    global _wanted_registered
    with _cycle_lock:
        _wanted[f"{kind}|{ident}"] = {"kind": kind, "ident": ident, "item": item}
        if not _wanted_registered:
            _wanted_registered = True
            import atexit
            atexit.register(_flush_wanted)


def _wanted_read() -> dict:
    try:
        return json.loads(REFRESH_WANTED.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _flush_wanted() -> None:
    with _cycle_lock:
        if not _wanted:
            return
        d = _wanted_read()
        d.update(_wanted)
        _wanted.clear()
        try:
            write_atomic(REFRESH_WANTED, json.dumps(d))
        except OSError:
            pass


def refresh_wanted() -> list[dict]:
    """What plans used as kept though due, not refreshed yet: [{kind, ident, item}]."""
    return list(_wanted_read().values())


def refresh_done(kind: str, ident: str) -> None:
    """Take an entry off the list (refreshed, or no longer due)."""
    with _cycle_lock:
        d = _wanted_read()
        if d.pop(f"{kind}|{ident}", None) is not None:
            try:
                write_atomic(REFRESH_WANTED, json.dumps(d))
            except OSError:
                pass


def stale_warnings() -> list[str]:
    """For the plan's warnings: each kind of kept data used past its refresh, with when it was fetched."""
    out = []
    for what, e in sorted(_stale.items()):
        when = f" (fetched {time.strftime('%Y-%m-%d', time.localtime(e['fetched']))})" if e["fetched"] else ""
        out.append(f"Out-of-date data used{when}: {what} were due to be fetched again, but the {e['server']} did not "
                   f"answer, so this plan used the copy kept on this computer. Plan again once it answers.")
    return out


def _family_words(key: str, url: str) -> tuple[str, str]:
    """(what, server) in plain words for a family of FAMILIES / SOURCES, else from the address."""
    src = SOURCES.get(key, "")
    if ": " in src:
        server, what = src.split(": ", 1)
        return what, server.split(" (")[0]
    return key, service(url).name if url else "the server"


# folders of stored_json answers: (what they hold, in plain words)
STORED_WHAT = {"enc": "the NOAA chart answers (depths, land, hazards)", "predictions": "tide and current predictions",
               "chs": "the Canadian chart answers (depths, hazards, names)"}
_cycle: dict | None = None
_cycle_changes: dict[str, dict] = {}         # this run's family entries, applied to the local file on disk
_cycle_lock = threading.RLock()
_refreshing: set[str] = set()
_refresh_tried: set[str] = set()


def _rel(path: Path) -> str:
    return Path(path).resolve().relative_to(CACHE_DIR.resolve()).as_posix()


def family_of(path: Path) -> tuple[str, str] | None:
    """(family, the file's name without its extension) of a file in .cache/, or None."""
    rel = _rel(path)
    if rel in FAMILIES:
        return rel, Path(rel).stem
    if "/" in rel and rel.split("/")[0] + "/" in FAMILIES:
        return rel.split("/")[0] + "/", Path(rel).stem
    return None


def family_files(name: str) -> list[Path]:
    if name.endswith("/"):
        d = CACHE_DIR / name
        return sorted(f for f in d.glob("*") if f.is_file() and not f.name.endswith(".tmp")) if d.is_dir() else []
    f = CACHE_DIR / name
    return [f] if f.exists() else []


def _cycle_file(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("families", {})
    except (OSError, ValueError):
        return {}


def _local_holds(name: str, e: dict) -> bool:
    """A family's local entry still describes its files: none was written after the fetch it notes. Git
    (a pull, a discarded change) may have put another copy there, of which only fetch_cycle.json knows
    the age; an edit by hand counts the same."""
    if not e.get("oldest") or not e.get("newest"):
        return False
    files = family_files(name)
    until = datetime.fromisoformat(e["newest"]).timestamp() + CYCLE_FILE_SLACK_S
    return bool(files) and all(f.stat().st_mtime <= until for f in files)


def _cycle_read() -> dict:
    """The families' entries: those in git, and this computer's own where they are later and still hold."""
    fams = _cycle_file(FETCH_CYCLE)

    def times(e):
        return tuple(datetime.fromisoformat(e[k]).timestamp() if e.get(k) else 0.0 for k in ("oldest", "newest"))
    for name, e in _cycle_file(FETCH_CYCLE_LOCAL).items():
        if name in FAMILIES and times(e) > times(fams.get(name, {})) and _local_holds(name, e):
            fams[name] = e
    return fams


def _cycle_write(path: Path, about: str, fams: dict) -> None:
    write_atomic(path, json.dumps({"about": about, "families": {k: fams[k] for k in sorted(fams)}}, indent=1))


def ship_fetch_times() -> list[str]:
    """Bring this computer's fetch times into fetch_cycle.json, to be committed with the refreshed files
    (refresh.py --ship); returns the families whose entry changed."""
    with _cycle_lock:
        old, new = _cycle_file(FETCH_CYCLE), _cycle_read()
        changed = [k for k in sorted(new) if new[k] != old.get(k)]
        if changed:
            _cycle_write(FETCH_CYCLE, CYCLE_ABOUT, new)
        return changed


CYCLE_ABOUT = ("When each family of files in .cache/ kept in git was fetched (UTC: its oldest and newest file) "
               "and when it is fetched again. A family is a folder (name ending in /: every file in it) or a "
               "single file. Git does not keep file times, so the age of these files is "
               "counted from here, from the family's oldest file, not from the file's date. These are the times of "
               "the files as they are in git, written by uv run -m tools.refresh --ship before they are committed; "
               "what a computer fetched since is in its own fetch_cycle_local.json (not in git).")
CYCLE_ABOUT_LOCAL = ("When this computer itself fetched families of files in .cache/ (UTC), written by the tools; not in "
                     "git. An entry counts where it is later than the one in fetch_cycle.json and the family's files "
                     "were not replaced since.")


def _cycle_families() -> dict:
    global _cycle
    if _cycle is None:
        _cycle = _cycle_read()
    return _cycle


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _cycle_put(name: str, oldest: str | None = None, newest: str | None = None) -> None:
    """Update one family's entry and write the local file: re-read from disk first, so the entries another
    run wrote meanwhile are kept, then this run's changes on top."""
    global _cycle
    spec = FAMILIES[name]
    with _cycle_lock:
        e = dict(_cycle_families().get(name) or {})
        if oldest:
            e["oldest"] = oldest
        if newest:
            e["newest"] = newest
        e.setdefault("oldest", e.get("newest"))
        if spec[0] is not None:
            e["refresh_days"] = spec[0]
        if spec[1]:
            e["refresh"] = spec[1]
        if name in SOURCES:
            e["source"] = SOURCES[name]
        _cycle_changes[name] = e
        _cycle = {**_cycle_read(), **_cycle_changes}
        try:
            _cycle_write(FETCH_CYCLE_LOCAL, CYCLE_ABOUT_LOCAL, {**_cycle_file(FETCH_CYCLE_LOCAL), **_cycle_changes})
        except PermissionError:                 # another run kept it open: its next write carries this one's entries
            pass


def record_fetch(path: Path, refresh_days: float | None = None, refresh: str | None = None) -> None:
    """Note in fetch_cycle_local.json that a file of a family was fetched or built now (its interval and rule
    come from FAMILIES). A family of one file is then all new; in a larger family only its newest
    date moves, until the whole family has been fetched again (record_family)."""
    f = family_of(path)
    if f is None:
        return
    name = f[0]
    now = _now_iso()
    single = len(family_files(name)) <= 1
    _cycle_put(name, oldest=now if single or name not in _cycle_families() else None, newest=now)


def record_family(name: str, started: str) -> None:
    """The whole family was fetched again, from `started` (UTC ISO) to now."""
    _cycle_put(name, oldest=started, newest=_now_iso())


def forget_fetch(path: Path) -> None:
    """A file of a family was deleted on purpose (last year's variation grid): its count changes."""
    f = family_of(path)
    if f and f[0] in _cycle_families():
        _cycle_put(f[0])


def family_due(name: str) -> bool:
    e = _cycle_families().get(name)
    days = FAMILIES[name][0]
    if not e or days is None or not e.get("oldest"):
        return False
    return time.time() - datetime.fromisoformat(e["oldest"]).timestamp() >= days * 86400


def fetched_at(path: Path) -> float | None:
    """When the file's family was fetched (its oldest file, epoch s), from the fetch cycle; else the
    file's modification time (a file in no family); None if the file does not exist."""
    path = Path(path)
    if not path.exists():
        return None
    f = family_of(path)
    e = _cycle_families().get(f[0]) if f else None
    if e and e.get("oldest"):
        return datetime.fromisoformat(e["oldest"]).timestamp()
    return path.stat().st_mtime


def is_fresh(path: Path, max_age_days: float) -> bool:
    """The file exists and its family is not due. In a plan (PLAN) a due family counts as fresh: the
    plan uses it as kept and the background download refreshes it (refresh.py). Elsewhere a due family
    fetched by cached_json is fetched again as a whole here, once per run; the Canadian chart land
    stays in use and gets a note in STALE_NOTES."""
    path = Path(path)
    if not path.exists():
        return False
    f = family_of(path)
    if f is None or f[0] not in _cycle_families():
        return time.time() - path.stat().st_mtime < max_age_days * 86400
    name = f[0]
    if not family_due(name):
        return True
    if PLAN:                                     # a plan uses it as kept: the background download refreshes it
        want_refresh("family", name)
        e, days = _cycle_families()[name], FAMILIES[name][0]
        t = datetime.fromisoformat(e["oldest"]).timestamp()
        used_due(_family_words(name, "")[0], t, t + days * 86400, days)
        return True
    spec = FAMILIES[name]
    if name == "chs_land/" and name not in _refreshing:
        e = _cycle_families()[name]
        note = (f"The Canadian chart land (.cache/chs_land/) was fetched {e['oldest'][:10]}, more than "
                f"{spec[0]} days ago: fetch it again (uv run -m tools.chs --build); this plan used it as it is.")
        if note not in STALE_NOTES:
            STALE_NOTES.append(note)
        return True
    if name in _refreshing:                      # inside the family's own refresh: every file counts as old
        return False
    if spec[2] is not None and name not in _refresh_tried:
        _refresh_family(name)
        return not family_due(name)
    return False


def _refresh_family(name: str) -> None:
    """Fetch every file of a cached_json family again (its address from FAMILIES); if one fails, the
    old files stay and the family stays due, tried again next run."""
    with _cycle_lock:
        if name in _refresh_tried:
            return
        _refresh_tried.add(name)
        _refreshing.add(name)
    started = _now_iso()
    url_t, params = FAMILIES[name][2]
    from concurrent.futures import ThreadPoolExecutor

    def one(f):
        try:
            data = http_json(url_t.format(f.stem), params)
        except Exception:
            return False
        f.write_text(json.dumps(data), encoding="utf-8")
        _json_mem.pop(_rel(f), None)
        return True
    try:
        with ThreadPoolExecutor(4) as ex:            # the rate limiter keeps each server's own limit
            ok = all(list(ex.map(one, family_files(name))))
    finally:
        _refreshing.discard(name)
    if ok:
        record_family(name, started)


_json_mem: dict[str, tuple[float, object]] = {}


def cached_json(name: str, url: str, params: dict | None = None, max_age_days: float = 7):
    """Fetch JSON once and keep it in .cache/ (name: its path there, e.g. "datums/9447130.json";
    station lists, layer lists, ...). Within a run the
    parsed file is kept in memory too, and the file is not looked at again: treat it as read-only."""
    if name in _json_mem:
        return _json_mem[name][1]
    path = CACHE_DIR / name
    path.parent.mkdir(parents=True, exist_ok=True)
    if is_fresh(path, max_age_days):                    # age from fetch_cycle.json: the file is in git
        mtime = path.stat().st_mtime
        hit = _json_mem.get(name)
        if hit and hit[0] == mtime:
            return hit[1]
        data = json.loads(path.read_text(encoding="utf-8"))
        _json_mem[name] = (mtime, data)
        return data
    try:
        data = http_json(url, params)
    except Exception:
        if not path.exists():
            raise
        f = family_of(path)                          # due, and its server does not answer: the copy kept
        what, server = _family_words(f[0] if f else name, url)
        stale_used(what, fetched_at(path), server)
        data = json.loads(path.read_text(encoding="utf-8"))
        _json_mem[name] = (path.stat().st_mtime, data)
        return data
    path.write_text(json.dumps(data), encoding="utf-8")
    record_fetch(path, max_age_days)
    _json_mem[name] = (path.stat().st_mtime, data)
    return data


ENC_CACHE = CACHE_DIR / "enc"     # NOAA ENC query answers: local only (in .gitignore), never in git
ENC_MAX_AGE_DAYS = 90             # at most; fetched again sooner when NOAA's charts change (tools/encupdates.py)
PRED_CACHE = CACHE_DIR / "predictions"   # tide and current station predictions: local only (in .gitignore)
PRED_MAX_AGE_DAYS = 30                   # harmonic predictions don't change; constants are revised rarely
_pruned: set[str] = set()
_key_locks: dict[str, "threading.Lock"] = {}


def _key_lock(key: str):
    """One lock per cached query: threads asking the same question wait for the first answer
    instead of fetching it again (and writing the same file at once, which fails on Windows)."""
    import threading
    global _host_lock
    if _host_lock is None:
        _host_lock = threading.Lock()
    with _host_lock:
        return _key_locks.setdefault(key, threading.Lock())


STORED_KEEP = 2      # stored_json answers past their age are kept this many times longer, to fall back on
PLAN = False         # set by route.main: the run is a plan, which does no upkeep of the stores (the background download does)
PRUNE_EVERY_DAYS = 7                     # the answer stores cleared of old answers this often, by the background download
PRUNED_FILE = CACHE_DIR / "busy" / "answers_pruned.json"   # when they last were (local only)


ANSWER_DB = "answers.sqlite"   # the stored_json answers of a folder, all in one file
_answer_dbs: dict[str, tuple] = {}


def _answer_db(folder: Path, max_age_days: float):
    """The folder's answer store, made ready once per run (created, pruned outside a plan, loose files
    moved in), then a connection per thread, so the threads read at once (WAL) without waiting on each
    other. Table answers: key (hash of the query), fetched (epoch s), data (the JSON, zlib-compressed).
    One file instead of one per answer: tens of thousands of small files cost more to open (each
    scanned by the virus checker on Windows) than to read. When made ready, answers still kept as loose
    files (<hash>.json) are moved in, with their file times, and, unless the run is a plan (PLAN),
    answers older than STORED_KEEP * max_age_days are deleted (_prune_answers); a plan leaves that to
    the background download (prune_answers), as it scans the whole store (1.5 s for the 500 MB of
    .cache/enc/, the plan's threads waiting)."""
    import sqlite3
    import threading
    name = str(folder)
    local = _answer_dbs.get(name)
    if local is None:
        with _key_lock("db:" + name):
            if name not in _answer_dbs:
                _answer_db_ready(folder, max_age_days)
                _answer_dbs[name] = threading.local()
        local = _answer_dbs[name]
    con = getattr(local, "con", None)
    if con is None:
        con = local.con = sqlite3.connect(folder / ANSWER_DB, timeout=60)
    return con


def _answer_db_ready(folder: Path, max_age_days: float) -> None:
    """Create the store if new (WAL: other threads and runs read while one writes), delete the answers
    past STORED_KEEP * max_age_days unless the run is a plan, and move in the loose files."""
    import sqlite3
    folder.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(folder / ANSWER_DB, timeout=60)
    try:
        con.execute("pragma journal_mode=wal")
        con.execute("create table if not exists answers (key text primary key, fetched real, data blob)")
        # the answers in a ready-to-use form (prepared_get): kept with the fetch times of the answers made from
        con.execute("create table if not exists prepared (key text primary key, fetched text, data blob)")
        if not PLAN:
            _prune_answers(con, max_age_days)
        con.commit()
        _move_loose_answers(folder, con, max_age_days)
    finally:
        con.close()


def _prune_answers(con, max_age_days: float) -> int:
    """Delete the answers, and the ready-to-use forms made from them, older than STORED_KEEP *
    max_age_days; returns how many answers went (not committed)."""
    old = time.time() - STORED_KEEP * max_age_days * 86400
    n = con.execute("delete from answers where fetched < ?", (old,)).rowcount
    con.execute("delete from prepared where cast(json_extract(fetched, '$.times[0]') as real) < ?", (old,))
    return n


def prune_due() -> bool:
    """The answer stores are due to be cleared of old answers (PRUNE_EVERY_DAYS since the last time)."""
    try:
        return time.time() - json.loads(PRUNED_FILE.read_text(encoding="utf-8"))["t"] >= PRUNE_EVERY_DAYS * 86400
    except (OSError, ValueError, KeyError, TypeError):
        return True


def prune_answers(stores, log=print) -> int:
    """Clear the answer stores of old answers (_prune_answers), for the background download: stores is
    [(folder, max_age_days)], the age each folder's answers are kept for. Records when (prune_due);
    returns how many answers went."""
    import sqlite3
    total = 0
    for folder, max_age_days in stores:
        if not (folder / ANSWER_DB).exists():
            continue
        con = sqlite3.connect(folder / ANSWER_DB, timeout=60)
        try:
            n = _prune_answers(con, max_age_days)
            con.commit()
            total += n
            if n:
                log(f"old answers deleted from {folder.relative_to(CACHE_DIR.parent)}: {n}")
        except sqlite3.Error as ex:               # the store busy: cleared next time
            log(f"{folder.relative_to(CACHE_DIR.parent)}: not cleared ({ex})")
            return total
        finally:
            con.close()
    write_atomic(PRUNED_FILE, json.dumps({"t": time.time(), "deleted": total}))
    return total


def _move_loose_answers(folder: Path, con, max_age_days: float) -> None:
    """Answers kept one file each (<40 hex>.json) go into the store, then the files are deleted,
    in batches committed before their files go, so an interrupted move loses nothing."""
    import re
    import sys
    import zlib
    for f in folder.glob("*.tmp"):
        f.unlink(missing_ok=True)
    files = [f for f in folder.glob("*.json") if re.fullmatch(r"[0-9a-f]{40}\.json", f.name)]
    if not files:
        return
    print(f"Moving {len(files)} kept answers in {folder.relative_to(CACHE_DIR.parent)} into {ANSWER_DB} (once) ...",
          file=sys.stderr, flush=True)
    old = time.time() - STORED_KEEP * max_age_days * 86400
    for i in range(0, len(files), 500):
        batch, rows = files[i:i + 500], []
        for f in batch:
            try:
                mt = f.stat().st_mtime
                if mt >= old:
                    body = f.read_bytes()
                    json.loads(body)                       # a broken file is dropped, as a failed read was
                    rows.append((f.stem, mt, zlib.compress(body, 6)))
            except (OSError, ValueError):
                pass
        con.executemany("insert or ignore into answers values (?, ?, ?)", rows)   # a newer one fetched meanwhile wins
        con.commit()
        for f in batch:
            try:
                f.unlink()
            except OSError:
                pass


def _answer_get(folder: Path, max_age_days: float, key: str):
    """(fetched, data) kept for key, or None."""
    import zlib
    row = _answer_db(folder, max_age_days).execute("select fetched, data from answers where key = ?", (key,)).fetchone()
    if row is None:
        return None
    try:
        return row[0], json.loads(zlib.decompress(row[1]))
    except (ValueError, zlib.error):
        return None


def answer_key(url: str, params: dict) -> str:
    """The answer store's key of a query (stored_json's)."""
    import hashlib
    return hashlib.sha1((url + "?" + json.dumps(params, sort_keys=True)).encode()).hexdigest()


def answer_fetched(folder: Path, max_age_days: float, key: str) -> float | None:
    """When the answer kept for key was fetched (epoch s), without reading the answer; None if none."""
    row = _answer_db(folder, max_age_days).execute("select fetched from answers where key = ?", (key,)).fetchone()
    return None if row is None else row[0]


def prepared_get(folder: Path, max_age_days: float, key: str) -> tuple[dict, bytes] | None:
    """({"times": fetch times of the answers it was made from, ...}, bytes) of a ready-to-use form kept for key, or None.
    The caller checks those answers are still the kept ones (answer_fetched) before using it."""
    row = _answer_db(folder, max_age_days).execute("select fetched, data from prepared where key = ?", (key,)).fetchone()
    return None if row is None else (json.loads(row[0]), row[1])


def prepared_put(folder: Path, max_age_days: float, key: str, made: dict, data: bytes) -> None:
    """Keep a ready-to-use form of kept answers (made by the caller from them); made: {"times": their
    fetch times (the first decides when it is deleted, as the answers are), and what else the caller needs}."""
    import sqlite3
    con = _answer_db(folder, max_age_days)
    try:
        con.execute("insert or replace into prepared values (?, ?, ?)", (key, json.dumps(made), data))
        con.commit()
    except sqlite3.OperationalError:            # the store busy past its timeout: made again next time
        pass


def _answer_put(folder: Path, max_age_days: float, key: str, data) -> None:
    import sqlite3
    import zlib
    blob = zlib.compress(json.dumps(data).encode("utf-8"), 6)
    con = _answer_db(folder, max_age_days)
    try:
        con.execute("insert or replace into answers values (?, ?, ?)", (key, time.time(), blob))
        con.commit()
    except sqlite3.Error:                      # store locked by another writer past the timeout: not kept this time
        pass


def stored_json(url: str, params: dict, folder: Path, max_age_days: float, timeout: float | None = None,
                post: bool = False, due_since=None):
    """Fetch JSON and keep the answer in folder's answer store (_answer_db, one row per query, keyed by
    a hash of it), reused for max_age_days, or, with due_since (fetch time in epoch s -> when it fell
    due, None while current: encupdates.due_since), while that says it is current, within max_age_days;
    in a plan (PLAN) a kept answer past that is used as kept, put on the background download's list
    (want_refresh), and warned of when overdue by more than DUE_WARN_FRACTION of max_age_days (used_due). Error answers ({"error": ...}) are not kept. An answer due to be
    fetched again whose server does not answer is used as kept, with a warning for the plan
    (stale_used); so answers are deleted (_prune_answers, never in a plan) only at STORED_KEEP times
    max_age_days."""
    import hashlib
    key = hashlib.sha1((url + "?" + json.dumps(params, sort_keys=True)).encode()).hexdigest()
    with _key_lock(key):
        return _stored_json(url, params, folder, max_age_days, timeout, post, key, due_since)


def _stored_json(url, params, folder: Path, max_age_days, timeout, post, key, due_since=None):
    now = time.time()
    kept = _answer_get(folder, max_age_days, key)
    if kept is not None:
        mt, data = kept
        since = mt + max_age_days * 86400 if now - mt >= max_age_days * 86400 else (due_since(mt) if due_since else None)
        if since is None:
            return data
        if PLAN:                                 # due: used as kept, fetched again by the background download
            want_refresh("answer", key, {"url": url, "params": params, "folder": _rel(folder),
                                         "max_age_days": max_age_days, "post": post})
            used_due(STORED_WHAT.get(folder.name, f"the answers kept in .cache/{folder.name}/"), mt, since, max_age_days)
            return data
    try:
        data = http_json(url, params, timeout, post=post)
    except Exception:
        old = stored_old(url, params, folder, key, max_age_days)
        if old is None:
            raise
        return old
    if not (isinstance(data, dict) and "error" in data):
        _answer_put(folder, max_age_days, key, data)
    return data


def stored_old(url: str, params: dict, folder: Path, key: str | None = None, max_age_days: float = 30):
    """The answer kept for this query though due to be fetched again (its server did not answer, or
    kept answering with an error), recorded by stale_used; None if there is none."""
    import hashlib
    key = key or hashlib.sha1((url + "?" + json.dumps(params, sort_keys=True)).encode()).hexdigest()
    kept = _answer_get(folder, max_age_days, key)
    if kept is None:
        return None
    mt, data = kept
    stale_used(STORED_WHAT.get(folder.name, f"the answers kept in .cache/{folder.name}/"), mt, service(url).name)
    return data


FORECAST_CACHE = CACHE_DIR / "forecast"     # wind, NWS point forecasts, SSCOFS catalog: local only (in .gitignore)
FORECAST_MAX_AGE_MIN = 30                  # a replan within this time reuses the answers (new runs come hourly at most)
FORECAST_FRESH = False                     # route.py --fresh: fetch everything again, once a run
_RUN_STARTED = time.time()
_forecast_times: list[float] = []          # when each forecast answer used in this run was fetched (epoch s)


def forecast_bytes(url: str, params: dict | None = None, timeout: float | None = None, retries: int = 2, ok=None) -> bytes:
    """GET a forecast and keep the answer FORECAST_MAX_AGE_MIN in .cache/forecast/, so planning the same
    passage again soon after (another departure, a changed waypoint) asks nothing again. ok(body) -> bool:
    an answer that fails it is returned but not kept. The fetch time of every answer used is recorded
    for forecast_retrieved()."""
    import hashlib
    import os
    key = hashlib.sha1((url + "?" + json.dumps(params or {}, sort_keys=True)).encode()).hexdigest()
    folder = FORECAST_CACHE
    with _key_lock(key):
        now = time.time()
        if str(folder) not in _pruned:
            with _key_lock(str(folder)):
                if str(folder) not in _pruned:
                    folder.mkdir(parents=True, exist_ok=True)
                    for f in folder.glob("*.bin"):
                        try:
                            if now - f.stat().st_mtime > FORECAST_MAX_AGE_MIN * 60:
                                f.unlink()
                        except OSError:
                            pass
                    _pruned.add(str(folder))
        path = folder / f"{key}.bin"
        try:
            mt = path.stat().st_mtime
            if now - mt < FORECAST_MAX_AGE_MIN * 60 and (not FORECAST_FRESH or mt >= _RUN_STARTED):
                body = path.read_bytes()
                _forecast_times.append(mt)
                return body
        except OSError:
            pass
        body = http_bytes(url, params, timeout, retries)
        _forecast_times.append(time.time())
        if ok is None or ok(body):
            try:
                write_atomic(path, body)
            except OSError:
                pass
        return body


def forecast_json(url: str, params: dict | None = None, timeout: float | None = None, retries: int = 2):
    def ok(b):
        try:
            d = json.loads(b)
        except ValueError:
            return False
        return not (isinstance(d, dict) and ("error" in d or d.get("reason")))
    return json.loads(forecast_bytes(url, params, timeout, retries, ok))


def record_forecast_time(fetched: float) -> None:
    """A forecast used in this run that was fetched at that time (epoch s), from elsewhere than
    forecast_bytes (wind.py's kept series, when Open-Meteo gives none)."""
    _forecast_times.append(fetched)


def forecast_retrieved() -> datetime | None:
    """The fetch time of the oldest forecast answer used in this run, None if none was used."""
    return datetime.fromtimestamp(min(_forecast_times), UTC) if _forecast_times else None


PREDICTIONS_READ: set[tuple[str, str]] = set()   # (agency, "tides" or "currents") read in this run: credits.py


def prediction_json(url: str, params: dict, timeout: float | None = None):
    """A tide or current station prediction (NOAA datagetter, CHS IWLS), kept in .cache/predictions/
    for PRED_MAX_AGE_DAYS: a harmonic prediction for a given station and time span never changes."""
    d = stored_json(url, params, PRED_CACHE, PRED_MAX_AGE_DAYS, timeout)
    code = str(params.get("product") or params.get("time-series-code"))
    PREDICTIONS_READ.add(("CHS" if "dfo-mpo" in url else "NOAA", "currents" if code.startswith(("currents", "wc")) else "tides"))
    return d


# ---------------------------------------------------------------- time

def parse_time(s: str | datetime) -> datetime:
    """Parse ISO time. Without an offset it is taken as Pacific local time. Returns UTC."""
    if isinstance(s, datetime):
        dt = s
    else:
        dt = datetime.fromisoformat(s.strip().replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=LOCAL_TZ)
    return dt.astimezone(UTC)


def now_utc() -> datetime:
    return datetime.now(UTC)


def local_str(dt: datetime) -> str:
    return dt.astimezone(LOCAL_TZ).strftime("%Y-%m-%d %H:%M %Z")


# A plan whose passage runs past midnight (local) gives every clock time its weekday, so
# "14:06" can't be read as the wrong day. route.py and map.py set it from the departure and ETA.
_multi_day = False


def set_trip(depart: datetime, arrive: datetime) -> None:
    global _multi_day
    _multi_day = depart.astimezone(LOCAL_TZ).date() != arrive.astimezone(LOCAL_TZ).date()


def clock(dt: datetime, zone: bool = False) -> str:
    """Local clock time, "14:06" ("14:06 PST" with zone), with the weekday ("Fri 14:06") when
    the plan's passage runs past midnight (set_trip)."""
    t = dt.astimezone(LOCAL_TZ)
    return t.strftime(("%a %H:%M" if _multi_day else "%H:%M") + (" %Z" if zone else ""))


def clock_span(a: datetime, b: datetime, sep: str = "–") -> str:
    """Two clock times; the day is given once when both fall on the same day ("Fri 07:53–08:10")."""
    if _multi_day and a.astimezone(LOCAL_TZ).date() == b.astimezone(LOCAL_TZ).date():
        return clock(a) + sep + b.astimezone(LOCAL_TZ).strftime("%H:%M")
    return clock(a) + sep + clock(b)


def floor_hour(dt: datetime) -> datetime:
    return dt.replace(minute=0, second=0, microsecond=0)


# ---------------------------------------------------------------- geometry

def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in meters."""
    r = 6371008.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def vec_dir(u: float, v: float) -> float:
    """The direction (degrees true, 0-360) a vector of east part u and north part v points toward (a
    current's set; for a wind's "from", vec_dir(-u, -v))."""
    return math.degrees(math.atan2(u, v)) % 360


def mean_dir(items) -> float:
    """The weighted mean of directions [(degrees, weight), ...], as vectors (so 350 and 10 give 0)."""
    u = v = 0.0
    for d, w in items:
        r = math.radians(d)
        u, v = u + w * math.sin(r), v + w * math.cos(r)
    return vec_dir(u, v)


def bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Initial true bearing from point 1 to point 2."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    x = math.sin(dl) * math.cos(p2)
    y = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return math.degrees(math.atan2(x, y)) % 360


def destination(lat: float, lon: float, bearing: float, dist_m: float) -> tuple[float, float]:
    """Point reached from lat/lon on a true bearing after dist_m (great circle)."""
    r = 6371008.8
    d, b = dist_m / r, math.radians(bearing)
    p1, l1 = math.radians(lat), math.radians(lon)
    p2 = math.asin(math.sin(p1) * math.cos(d) + math.cos(p1) * math.sin(d) * math.cos(b))
    l2 = l1 + math.atan2(math.sin(b) * math.sin(d) * math.cos(p1), math.cos(d) - math.sin(p1) * math.sin(p2))
    return math.degrees(p2), (math.degrees(l2) + 540) % 360 - 180


def angle_diff(a: float, b: float) -> float:
    """Signed smallest difference a - b in degrees, in (-180, 180]."""
    d = (a - b + 180) % 360 - 180
    return 180.0 if d == -180 else d


MERC_HALF_M = 20037508.342789         # half the width of the Web Mercator world (EPSG:3857), m
MERC_R_M = 6378137.0                   # the sphere's radius in Web Mercator, m


def merc(lat, lon):
    """Web Mercator (EPSG:3857) x, y in m of a position: numbers, or numpy arrays element by element
    (the map's and the charts' squares, NONNA's grid)."""
    if hasattr(lat, "shape") or hasattr(lon, "shape"):
        import numpy as np
        return np.asarray(lon) * MERC_HALF_M / 180, np.log(np.tan(np.pi / 4 + np.radians(lat) / 2)) * MERC_R_M
    return lon * MERC_HALF_M / 180, math.log(math.tan(math.pi / 4 + math.radians(lat) / 2)) * MERC_R_M


def unmerc(x, y):
    """The position (lat, lon) of Web Mercator x, y in m: numbers, or numpy arrays element by element."""
    if hasattr(x, "shape") or hasattr(y, "shape"):
        import numpy as np
        return np.degrees(2 * np.arctan(np.exp(np.asarray(y) / MERC_R_M)) - np.pi / 2), np.asarray(x) * 180 / MERC_HALF_M
    return math.degrees(2 * math.atan(math.exp(y / MERC_R_M)) - math.pi / 2), x * 180 / MERC_HALF_M


def points_along(lat1: float, lon1: float, lat2: float, lon2: float, step_m: float) -> list[tuple[float, float]]:
    """Points from start to end (both included), spaced at most step_m apart (linear in lat/lon)."""
    n = max(1, math.ceil(distance_m(lat1, lon1, lat2, lon2) / step_m))
    return [(lat1 + (lat2 - lat1) * i / n, lon1 + (lon2 - lon1) * i / n) for i in range(n + 1)]


def nearest(items, lat: float, lon: float, key_lat="lat", key_lon="lng", limit: int = 1):
    """Items (dicts) sorted by distance to lat/lon; returns [(distance_m, item), ...]."""
    scored = sorted(((distance_m(lat, lon, it[key_lat], it[key_lon]), it) for it in items), key=lambda x: x[0])
    return scored[:limit]


# ---------------------------------------------------------------- web pages

class HtmlText(HTMLParser):
    """The visible text of a web page, read with Python's HTML parser rather than patterns: a page's
    loose markup (an end tag written "</script >", a comment holding a tag) slips past a pattern but
    not past the parser, which reads it as a browser does. The text of `skip` elements (scripts,
    styles …) is left out; a tag in `breaks` starts a new line, any other tag is a space (with
    breaks None, every tag starts and ends a line). Entities are decoded; comments are dropped."""
    SKIP = ("script", "style", "noscript", "svg", "template")

    def __init__(self, skip=SKIP, breaks=None):
        super().__init__(convert_charrefs=True)
        self.skip, self.breaks = set(skip), None if breaks is None else set(breaks)
        self.depth: dict[str, int] = {}
        self.out: list[str] = []

    def inside(self, *tags) -> bool:
        return any(self.depth.get(t) for t in (tags or self.skip))

    def handle_starttag(self, tag, attrs):
        if tag in self.skip:
            self.depth[tag] = self.depth.get(tag, 0) + 1
        self.out.append("\n" if self.breaks is None or tag in self.breaks else " ")

    def handle_endtag(self, tag):
        if self.depth.get(tag):
            self.depth[tag] -= 1
        self.out.append("\n" if self.breaks is None else " ")

    def handle_data(self, data):
        if not self.inside():
            self.out.append(data)

    def text(self) -> str:
        return "".join(self.out).replace("\xa0", " ")


def html_text(doc: str, skip=HtmlText.SKIP, breaks=None) -> str:
    """The visible text of an HTML document (see HtmlText)."""
    p = HtmlText(skip, breaks)
    p.feed(doc)
    p.close()
    return p.text()


# ---------------------------------------------------------------- output

def utf8_console() -> None:
    """Windows gives Python cp1252 when the output is piped or saved, which has no →, − or ⚠: printing one stops
    the program. The first call in every tool's main(), before the arguments are read (--help prints too)."""
    import sys
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass


def every_page(ask, what: str) -> list[dict]:
    """Every feature of an ArcGIS answer that comes in pages. ask(start) gives the page that begins at feature
    `start`; pages are asked until one says it is the last, or is empty. An error in a page raises RuntimeError
    naming `what`: an answer not whole is never taken for a whole one."""
    out = []
    while True:
        d = ask(len(out))
        if "error" in d:
            raise RuntimeError(f"{what}: {d['error']}")
        fs = d.get("features") or []
        out += fs
        if not d.get("exceededTransferLimit") or not fs:
            return out


def point_in_rings(lat: float, lon: float, rings: list[list[list[float]]]) -> bool:
    """Even-odd point-in-polygon test for Esri polygon rings ([[x=lon, y=lat], ...])."""
    inside = False
    for ring in rings:
        for (x1, y1), (x2, y2) in zip(ring, ring[1:]):
            if (y1 > lat) != (y2 > lat) and lon < x1 + (lat - y1) * (x2 - x1) / (y2 - y1):
                inside = not inside
    return inside


def points_in_rings(lats, lons, rings: list):
    """point_in_rings for many points at once (numpy arrays lats, lons): a bool array (even-odd over
    all the rings, so a hole is outside); only points inside a ring's extent are tested against it."""
    import numpy as np
    lats, lons = np.asarray(lats, float), np.asarray(lons, float)
    hit = np.zeros(len(lons), bool)
    for r in rings:
        a = np.asarray(r, float)
        x0, y0, x1, y1 = a[:-1, 0], a[:-1, 1], a[1:, 0], a[1:, 1]
        for i in np.flatnonzero((lons >= a[:, 0].min()) & (lons <= a[:, 0].max())
                                & (lats >= a[:, 1].min()) & (lats <= a[:, 1].max())):
            cross = (y0 > lats[i]) != (y1 > lats[i])
            with np.errstate(divide="ignore", invalid="ignore"):
                xs = x0 + (lats[i] - y0) * (x1 - x0) / (y1 - y0)
            hit[i] ^= bool(np.count_nonzero(cross & (lons[i] < xs)) % 2)
    return hit


def off_line_m(lat: float, lon: float, pts) -> float:
    """Distance (m) from a point to a polyline [(lat, lon), ...] (one segment: two points), on a flat
    projection around the point (M_PER_DEG_LAT, the longitude scaled by the latitude's cosine); good
    to a few metres within a few km. inf for fewer than two points."""
    k = M_PER_DEG_LAT * math.cos(math.radians(lat))
    best = float("inf")
    for (a1, b1), (a2, b2) in zip(pts, pts[1:]):
        x1, y1 = (b1 - lon) * k, (a1 - lat) * M_PER_DEG_LAT
        dx, dy = (b2 - lon) * k - x1, (a2 - lat) * M_PER_DEG_LAT - y1
        t = max(0.0, min(1.0, -(x1 * dx + y1 * dy) / (dx * dx + dy * dy))) if dx or dy else 0.0
        best = min(best, math.hypot(x1 + t * dx, y1 + t * dy))
    return best


def off_rings_m(lat: float, lon: float, rings: list) -> float:
    """Distance (m) from a point to the edges of Esri rings ([[lon, lat], ...]), as off_line_m."""
    return min((off_line_m(lat, lon, [(y, x) for x, y in ring]) for ring in rings), default=float("inf"))


def position_link(lat: float, lon: float, label: str, zoom: int = 15) -> str:
    """DeepZoom deep link to a position, in the format AGENTS.md requires: the chart opened there,
    a dot with the label in its popup (https://deepzoom.com/doc/documents/Deep_Linking.html; the
    popup's parameters after the #, its HTML escaped, every value URL-encoded, + as %2B)."""
    import html
    q = lambda d: urllib.parse.urlencode(d, quote_via=urllib.parse.quote)
    view = {"lat": f"{lat:.4f}", "lng": f"{lon:.4f}", "zoom": zoom}
    pop = {"pop_html": html.escape(label), "pop_lat": f"{lat:.4f}", "pop_lng": f"{lon:.4f}"}
    return f"https://deepzoom.com/state?{q(view)}#{q(pop)}"


def hours(n: float) -> timedelta:
    return timedelta(hours=n)
