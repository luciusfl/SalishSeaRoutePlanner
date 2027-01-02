"""Whole plans without the internet: one plan's web traffic recorded, and the plan made again from it.

RECORD makes a plan with the real servers and keeps every request and answer as they went over the
line (request line, status line, every header, the body as sent), the time, the kept data the plan
read, and its result. PLAY makes the same plan again at the recorded time: a small server on this
computer sends the recorded answers back over real connections, so the planner's own code for
connections, redirects, retries and time limits runs as always. Nothing reaches the internet; a
request that was not recorded is refused, named, and fails the case (tests/test_replay.py).

CLI:  uv run --group test -m tools.replay record NAME -- "lat,lon,Name" "lat,lon,Name" [route.py options]
      uv run --group test -m tools.replay play NAME             the plan again, compared with the recorded one
      uv run --group test -m tools.replay play NAME SERVER=HOW ...   the same with servers failing (HOW: busy, too many, blank, sorry, refuse, cut)
      uv run --group test -m tools.replay accept NAME           the same, and its result is the expected one from now on
      uv run --group test -m tools.replay show NAME [N]         the exchanges recorded; the text of exchange N

NAME local/... : a large recording, kept on this computer only (tests/recordings/local/ is not in git).

      uv run --group test -m tools.replay thin NAME NEW         a copy without the chart features and currents far from the route
A recording is tests/recordings/NAME.zip (manifest.json, NNNN.request, NNNN.response) and
NAME.json, the result expected, in readable form; the kept data plans begin with is in kept/, each file
once however many recordings share it. Cookies are taken out as it is written, and a
recording that holds this computer's or user's name is not written (private_words). How: design/Testing.md.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import lzma
import os
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
FOLDER = PROJECT / "tests" / "recordings"
SECRET_HEADERS = (b"cookie", b"set-cookie", b"authorization", b"proxy-authorization")
NOT_KEPT = ("request_log.sqlite", "service_log.txt", "busy/", "plan_logs/", "notices/", "forecast/", "predictions/", "sscofs/",
            "depthgrid/", "chartimg/", "pilots/", "crawl/", "enc/answers", "enc/nonna", "enc/chs", "run_times", "file_sizes", "check_times",
            "fetch_cycle_local")   # a recording starts without them: the plan asks the servers instead


# ================================================================ what was said

@dataclass
class Exchange:
    """One request and its answer, as bytes on the line. An empty response: the server closed without a word."""
    host: str
    scheme: str
    request: bytes
    response: bytes = b""
    first_ms: int = 0            # to the first byte of the answer, and to its last
    all_ms: int = 0
    sent: float = field(default=0.0, repr=False)

    def key(self) -> tuple:
        return request_key(self.request)


def split_message(raw: bytes) -> tuple[bytes, list[bytes], bytes]:
    """(first line, header lines, body) of a request or an answer."""
    head, _, body = raw.partition(b"\r\n\r\n")
    first, *headers = head.split(b"\r\n")
    return first, headers, body


def header(headers: list[bytes], name: bytes) -> bytes | None:
    return next((h.partition(b":")[2].strip() for h in headers if h.partition(b":")[0].strip().lower() == name), None)


def request_key(raw: bytes) -> tuple:
    """What makes two requests the same: the server, the method and address, and the body."""
    first, headers, body = split_message(raw)
    return (header(headers, b"host") or b"").lower().split(b":")[0], first.rsplit(b" ", 1)[0], body


def cleaned(raw: bytes) -> bytes:
    """The message without its cookies and sign-ins; everything else byte for byte."""
    first, headers, body = split_message(raw)
    if not raw or not any(h.partition(b":")[0].strip().lower() in SECRET_HEADERS for h in headers):
        return raw
    keep = [h for h in headers if h.partition(b":")[0].strip().lower() not in SECRET_HEADERS]
    return b"\r\n".join([first, *keep]) + b"\r\n\r\n" + body


def ends_with_close(request: bytes, response: bytes) -> bool:
    """Whether the end of this answer is only marked by the server closing the connection."""
    first, headers, _ = split_message(response)
    status = first.split(b" ")[1:2]
    if (header(headers, b"connection") or b"").lower() == b"close":
        return True
    if request.startswith(b"HEAD ") or status in ([b"204"], [b"304"]):
        return False
    return header(headers, b"content-length") is None and b"chunked" not in (header(headers, b"transfer-encoding") or b"").lower()


def private_words() -> list[bytes]:
    """What must be in no recording: the names of this computer and its user, and git's user and address."""
    import getpass
    words = [getpass.getuser(), socket.gethostname()]
    for k in ("user.name", "user.email"):
        with contextlib.suppress(OSError):
            words.append(subprocess.run(["git", "config", k], cwd=PROJECT, capture_output=True, text=True).stdout.strip())
    return sorted({w.lower().encode() for w in words if len(w) >= 4})


def failures(exchanges: list[Exchange]) -> list[str]:
    """The answers that are a server's failure: a recording made on such a day replays the outage."""
    out = []
    for i, ex in enumerate(exchanges, 1):
        status = split_message(ex.response)[0].split(b" ", 1)[-1].decode("latin-1")
        empty = status.startswith("200") and not ex.request.startswith(b"HEAD ") and not unframed(ex.response)[1]
        if not ex.response or status[:1] == "5" or status.startswith("429") or empty:
            out.append(f"{i}: {ex.host}: {status + (', an empty page' if empty else '') or 'closed without a word'}")
    return out


def private_in(parts: dict[str, bytes], words: list[bytes]) -> list[str]:
    """The parts of a recording that hold one of the words (the word itself is not repeated)."""
    return [name for name, data in parts.items() if any(w in data.lower() for w in words)]


# ================================================================ listening in (record)

class _Tee(io.RawIOBase):
    """The answer's bytes as they are read from the connection, kept in the exchange as well."""

    def __init__(self, raw, ex: Exchange):
        self.raw, self.ex, self.parts = raw, ex, []

    def readable(self):
        return True

    def readinto(self, b):
        n = self.raw.readinto(b)
        if n:
            if not self.ex.response:
                self.ex.first_ms = round((time.monotonic() - self.ex.sent) * 1000)
            self.ex.response += bytes(b[:n])
            self.ex.all_ms = round((time.monotonic() - self.ex.sent) * 1000)
        return n

    def close(self):
        if not self.closed:
            self.raw.close()
        super().close()


class _TeeSocket:
    def __init__(self, sock, ex):
        self.sock, self.ex = sock, ex

    def makefile(self, mode="rb", *a, **k):
        return io.BufferedReader(_Tee(self.sock.makefile("rb", buffering=0), self.ex))


@contextlib.contextmanager
def listening():
    """Every request made through http.client (all of the tools', urllib's too) in this process:
    yields (exchanges, servers no connection was made to)."""
    import http.client as hc
    exchanges, refused, reached, now = [], set(), set(), threading.local()
    send, getresponse, connect, response_class = hc.HTTPConnection.send, hc.HTTPConnection.getresponse, hc.HTTPConnection.connect, hc.HTTPConnection.response_class

    def rec_send(self, data):
        if self.sock is not None or self.auto_open:
            self._said = getattr(self, "_said", b"") + bytes(data)
        return send(self, data)

    def rec_getresponse(self):
        ex = Exchange(self.host, "https" if isinstance(self, hc.HTTPSConnection) else "http", self._said, sent=time.monotonic())
        self._said = b""
        exchanges.append(ex)
        now.ex = ex
        return getresponse(self)

    def rec_connect(self):
        try:
            connect(self)
        except OSError:
            refused.add(self.host)
            raise
        reached.add(self.host)

    class Heard(response_class):
        def __init__(self, sock, *a, **k):
            super().__init__(_TeeSocket(sock, now.ex), *a, **k)

    hc.HTTPConnection.send, hc.HTTPConnection.getresponse, hc.HTTPConnection.connect, hc.HTTPConnection.response_class = rec_send, rec_getresponse, rec_connect, Heard
    try:
        yield exchanges, refused
    finally:
        hc.HTTPConnection.send, hc.HTTPConnection.getresponse, hc.HTTPConnection.connect, hc.HTTPConnection.response_class = send, getresponse, connect, response_class
        refused -= reached


# ================================================================ answering (play)

class Server(socketserver.ThreadingTCPServer):
    """Sends the recorded answers back. The same request asked more than once gets its answers in the
    order recorded, then the last one again. trouble(host, request) may return "refuse" (closed without a word),
    "cut" (half the answer), a number of seconds to wait first, or bytes to send instead."""
    daemon_threads = True
    allow_reuse_address = False
    request_queue_size = 64

    def __init__(self, exchanges: list[Exchange], trouble=None):
        self.answers: dict[tuple, list[bytes]] = {}
        for ex in exchanges:
            self.answers.setdefault(ex.key(), []).append(ex.response)
        self.asked: Counter = Counter()
        self.unknown: list[str] = []
        self.trouble = trouble or (lambda host, request: None)
        self.lock = threading.Lock()
        super().__init__(("127.0.0.1", 0), _Talk)

    def answer(self, request: bytes) -> bytes:
        key = request_key(request)
        with self.lock:
            n = self.asked[key]
            self.asked[key] += 1
            got = self.answers.get(key)
            if got is None:
                self.unknown.append(f"{key[1].decode('latin-1')} at {key[0].decode('latin-1')}"
                                    + (f" with {key[2][:200]!r}" if key[2] else ""))
        if got is None:
            return b"HTTP/1.1 404 Not Recorded\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
        return got[min(n, len(got) - 1)]

    def not_asked(self) -> int:
        return sum(1 for k in self.answers if not self.asked[k])

    def __enter__(self):
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        return self

    def __exit__(self, *a):
        self.shutdown()
        self.server_close()

    def handle_error(self, request, client_address):
        pass                                     # the planner closed the connection: its own business


OUTAGES = {
    "busy": b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\n\r\n",
    "too many": b"HTTP/1.1 429 Too Many Requests\r\nContent-Length: 0\r\n\r\n",
    "blank": b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n",
    "sorry": b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: 45\r\n\r\n<html><body>Down for maintenance</body></html>",
    "refuse": "refuse", "cut": "cut"}


def outage(servers: dict[str, str]):
    """Server(trouble=): the servers whose name ends in a key fail in the way named (OUTAGES)."""
    return lambda host, request: next((OUTAGES[how] for name, how in servers.items() if host.endswith(name)), None)


class _Talk(socketserver.StreamRequestHandler):
    def handle(self):
        while True:
            head = b""
            while not head.endswith(b"\r\n\r\n"):
                line = self.rfile.readline()
                if not line:
                    return
                head += line
            size = int(header(split_message(head)[1], b"content-length") or 0)
            request = head + self.rfile.read(size)
            answer = self.server.answer(request)
            what = self.server.trouble(request_key(request)[0].decode("latin-1"), request)
            if isinstance(what, bytes):
                answer = what
            elif isinstance(what, (int, float)):
                time.sleep(what)
            if what == "refuse" or not answer:
                return
            if what == "cut":
                self.wfile.write(answer[:len(answer) // 2])
                return
            self.wfile.write(answer)
            if ends_with_close(request, answer):
                return


@contextlib.contextmanager
def only_from(server: Server, refused=()):
    """Every connection of this process goes to the server instead of where it was meant to (without
    TLS: the address book, the certificates and the encryption are the only parts left out). The servers in
    refused refuse. GDAL, which reads BlueTopo by its own connections, is pointed at nothing."""
    import http.client as hc
    connect = hc.HTTPSConnection.connect
    create, look = socket.create_connection, socket.getaddrinfo

    def to_server(address, timeout=None, *a, **k):
        if address[0] in refused:
            raise ConnectionRefusedError(f"{address[0]} refused, as recorded")
        return create(server.server_address, timeout)
    hc.HTTPSConnection.connect = hc.HTTPConnection.connect
    socket.create_connection = to_server
    socket.getaddrinfo = lambda host, port, *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port or 0))]
    old = {k: os.environ.get(k) for k in ("GDAL_HTTP_PROXY", "GDAL_HTTP_MAX_RETRY")}
    os.environ.update(GDAL_HTTP_PROXY="127.0.0.1:9", GDAL_HTTP_MAX_RETRY="0")
    # http.client keeps its own name for create_connection, taken when a connection is made
    try:
        yield
    finally:
        hc.HTTPSConnection.connect, socket.create_connection, socket.getaddrinfo = connect, create, look
        for k, v in old.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)


# ================================================================ a recording on disk

@dataclass
class Recording:
    args: list[str]
    started: float               # the clock when the plan began
    exchanges: list[Exchange]
    refused: list[str]
    cache: dict[str, tuple[float, bytes]]    # the kept data the plan began with and read: name -> (file time, bytes)
    thinned: list[int] = field(default_factory=list)    # exchanges whose answer is not all the server sent (thin)
    box: list[float] | None = None                      # thinned: nothing outside it (south, west, north, east) is known
    ahead: bool = True           # whether the currents were fetched ahead, beside the plan (currents.prefetch)

    def save(self, path: Path) -> None:
        parts = {}
        for i, ex in enumerate(self.exchanges, 1):
            parts[f"{i:04}.request"], parts[f"{i:04}.response"] = cleaned(ex.request), cleaned(ex.response)
        parts["manifest.json"] = json.dumps({
            "args": self.args, "started": self.started, "refused": self.refused,
            "exchanges": [{"host": e.host, "scheme": e.scheme, "first_ms": e.first_ms, "all_ms": e.all_ms} for e in self.exchanges],
            "thinned": self.thinned, "box": self.box, "ahead": self.ahead, "cache": {n: [t, _kept_name(n, data)] for n, (t, data) in self.cache.items()}}, indent=1).encode()
        if bad := private_in(parts, private_words()):
            raise SystemExit(f"Not written: {', '.join(bad[:5])} would hold the name of this computer or its user.")
        path.parent.mkdir(parents=True, exist_ok=True)
        # lzma: the same bytes in two thirds of the room
        with zipfile.ZipFile(path, "w", zipfile.ZIP_LZMA) as z:
            for n, data in parts.items():
                z.writestr(n, data)
        for n, (_, data) in self.cache.items():
            f = path.parent / "kept" / _kept_name(n, data)
            if not f.exists():
                f.parent.mkdir(exist_ok=True)
                f.write_bytes(lzma.compress(data))

    @classmethod
    def load(cls, path: Path) -> "Recording":
        with zipfile.ZipFile(path) as z:
            m = json.loads(z.read("manifest.json"))
            return cls(m["args"], m["started"], [Exchange(e["host"], e["scheme"], z.read(f"{i:04}.request"), z.read(f"{i:04}.response"), e["first_ms"], e["all_ms"])
                                                for i, e in enumerate(m["exchanges"], 1)],
                       m["refused"], {n: (t, lzma.decompress((path.parent / "kept" / k).read_bytes())) for n, (t, k) in m["cache"].items()}, m["thinned"], m.get("box"), m.get("ahead", True))

    def lay_out(self, folder: Path) -> None:
        for n, (t, data) in self.cache.items():
            f = folder / n
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(data)
            os.utime(f, (t, t))


def _kept_name(name: str, data: bytes) -> str:
    return f"{hashlib.sha256(data).hexdigest()[:16]}-{name.rsplit('/', 1)[-1]}.xz"


def drop_unused(folder: Path) -> list[str]:
    """Deletes from folder/kept the files no recording of the folder names any more."""
    used = set()
    for f in folder.glob("*.zip"):
        with zipfile.ZipFile(f) as z:
            used |= {k for _, k in json.loads(z.read("manifest.json"))["cache"].values()}
    gone = [f for f in (folder / "kept").glob("*.xz") if f.name not in used]
    for f in gone:
        f.unlink()
    return [f.name for f in gone]


# ---------------------------------------------------------------- less of it (thin)

def unframed(response: bytes) -> tuple[bytes, bytes]:
    """(head with its blank line, body without the marks of a chunked answer)."""
    head, sep, body = response.partition(b"\r\n\r\n")
    if b"chunked" not in (header(split_message(response)[1], b"transfer-encoding") or b"").lower():
        return head + sep, body
    out = b""
    while body:
        size, _, body = body.partition(b"\r\n")
        n = int(size.split(b";")[0], 16)
        out, body = out + body[:n], body[n + 2:]
        if n == 0:
            break
    return head + sep, out


def framed(head: bytes, body: bytes) -> bytes:
    """The answer again with another body: the same headers, its length or its chunk put right."""
    lines = head[:-4].split(b"\r\n")
    if b"chunked" in (header(lines[1:], b"transfer-encoding") or b"").lower():
        return head + b"%x\r\n" % len(body) + body + b"\r\n0\r\n\r\n"
    return b"\r\n".join(b"Content-Length: %d" % len(body) if l.lower().startswith(b"content-length:") else l for l in lines) + b"\r\n\r\n" + body


def fewer_features(body: bytes, box: tuple[float, float, float, float]) -> bytes:
    """A chart server's answer, the features that lie wholly outside the box (south, west, north, east)
    left as empty ones: the next page is asked by how many there were."""
    s, w, n, e = box
    d = json.loads(body)

    def near(f):
        g = f.get("geometry") or {}
        pts = [p for part in g.get("rings", []) + g.get("paths", []) for p in part] + g.get("points", []) + ([[g["x"], g["y"]]] if "x" in g else [])
        return not pts or not (max(p[0] for p in pts) < w or min(p[0] for p in pts) > e or max(p[1] for p in pts) < s or min(p[1] for p in pts) > n)
    if not isinstance(d.get("features"), list):
        return body
    d["features"] = [f if near(f) else {"attributes": {}} for f in d["features"]]
    return json.dumps(d, separators=(",", ":"), ensure_ascii=False).encode()


def fewer_currents(target: str, body: bytes, box, lonc, latc) -> bytes:
    """An SSCOFS answer (u and v of a run of elements) with 0 for the elements outside the box; its length stays."""
    import re

    import numpy as np
    m = re.search(r"u\[0:1:0\]\[0:1:0\]\[(\d+):1:(\d+)\],v", target.replace("%5B", "[").replace("%5D", "]"))
    head, sep, data = body.partition(b"\nData:\n")
    if not m or not sep:
        return body
    a, b = int(m[1]), int(m[2])
    s, w, n, e = box
    far = ~((latc[a:b + 1] >= s) & (latc[a:b + 1] <= n) & (lonc[a:b + 1] >= w) & (lonc[a:b + 1] <= e))
    size = 8 + 4 * len(far)                      # each: its count, twice, then the values
    if len(data) < 2 * size:
        return body
    out = bytearray(data)
    for k in range(2):
        v = np.frombuffer(out, ">f4", len(far), k * size + 8)
        v[far] = 0
    return head + sep + bytes(out)


THIN_MARGIN = (0.05, 0.075)      # degrees of latitude and longitude around the route: 3 nm


def thin(rec: Recording, track: list[tuple[float, float]]) -> Recording:
    """The recording without what lies far from the track: chart features and tidal currents. Every
    request, every header and the form of every answer stay."""
    import numpy as np
    dy, dx = THIN_MARGIN
    lats, lons = [p[0] for p in track], [p[1] for p in track]
    box = (min(lats) - dy, min(lons) - dx, max(lats) + dy, max(lons) + dx)
    lonc = latc = None
    if "sscofs_grid.npz" in rec.cache:
        z = np.load(io.BytesIO(rec.cache["sscofs_grid.npz"][1]))
        lonc, latc = z["lonc"], z["latc"]
    out, thinned = [], []
    for i, ex in enumerate(rec.exchanges, 1):
        first, headers, _ = split_message(ex.request)
        new = ex.response
        if split_message(new)[0].split(b" ")[1:2] == [b"200"]:
            head, body = unframed(new)
            less = body
            if b"/encdirect/" in first and first.startswith(b"POST"):
                less = fewer_features(body, box)
            elif b".dods?" in first and lonc is not None:
                less = fewer_currents(first.decode("latin-1"), body, box, lonc, latc)
            if less != body:
                new = framed(head, less)
                thinned.append(i)
        out.append(Exchange(ex.host, ex.scheme, ex.request, new, ex.first_ms, ex.all_ms))
    return Recording(rec.args, rec.started, out, rec.refused, rec.cache, thinned, list(box), rec.ahead)


LOOKS = 0.0011               # degrees: a leg's rocks are looked for this far beside it (120 m)


def outside(box, points: list[tuple[float, float]], far: float = LOOKS) -> list[str]:
    """The points for which a thinned recording holds nothing (within `far` of its edge, or beyond)."""
    s, w, n, e = box
    return [f"{la:.4f}, {lo:.4f}" for la, lo in points if not (s + far <= la <= n - far and w + 1.5 * far <= lo <= e - 1.5 * far)]


@contextlib.contextmanager
def watching(box, missed: list[str]):
    """Names in `missed` every place outside the box whose depth or tidal current is asked: a thinned recording
    would answer with open, still water."""
    from . import currents, depth
    check, sscofs = depth.chart_check, currents.sscofs_currents

    def chart_check(lat1, lon1, lat2, lon2, *a, **k):
        missed.extend("the chart at " + x for x in outside(box, [(lat1, lon1), (lat2, lon2)]))
        return check(lat1, lon1, lat2, lon2, *a, **k)

    def sscofs_currents(queries):
        missed.extend("the tidal current at " + x for x in outside(box, [(q[0], q[1]) for q in queries]))
        return sscofs(queries)
    depth.chart_check, currents.sscofs_currents = chart_check, sscofs_currents
    try:
        yield
    finally:
        depth.chart_check, currents.sscofs_currents = check, sscofs


def tracked_cache() -> dict[str, tuple[float, bytes]]:
    """The kept data a recording may begin with: what git holds, the path finder's tiles and the hazard list."""
    names = subprocess.run(["git", "ls-files", "-z", ".cache"], cwd=PROJECT, capture_output=True, check=True).stdout.decode().split("\0")
    names = {n.removeprefix(".cache/") for n in names if n}
    names |= {f"pathgrid/{f.name}" for f in (PROJECT / ".cache/pathgrid").glob("*.npz")} | {"enc/salish_hazards.json.gz", "enc/updates.json"}
    out = {}
    for n in sorted(names):
        f = PROJECT / ".cache" / n
        if f.is_file() and not n.startswith(NOT_KEPT):
            out[n] = (f.stat().st_mtime, f.read_bytes())
    return out


# ================================================================ the plan, in a process of its own

def essence(plan: dict) -> dict:
    """What a plan said, short enough to read in a change: the track, times, checks, wind, current, warnings."""
    at = lambda p: [p["lat"], p["lon"], p.get("name")]
    mean = lambda steps, k: round(sum(s.get(k) or 0 for s in steps) / len(steps), 2) if steps else None
    return {"depart": plan["depart"][:16], "arrive": plan["arrive"][:16],
            "nm": round(sum(l["dist_nm"] for l in plan["legs"]), 1),
            "legs": [{"from": at(l["from"]), "to": at(l["to"]), "nm": round(l["dist_nm"], 2), "end": l["end"][:16],
                      "depth": (l.get("depth") or {}).get("status"),
                      "wind_kn": mean(l["steps"], "tws"), "current_kn": mean(l["steps"], "cur_speed"), "sog_kn": mean(l["steps"], "sog"),
                      "wind_from": sorted({str(s.get("wind_model") or s.get("wind_source")) for s in l["steps"]}),
                      "current_from": sorted({str(s.get("cur_source")).split(" (")[0] for s in l["steps"]})} for l in plan["legs"]],
            "warnings": [str(w) for w in plan.get("warnings") or []], "notes": [str(n) for n in plan.get("extra_notes") or []]}


def _child(mode: str, work: Path) -> None:
    """In the plan's own process (python -m tools.replay _record|_play FOLDER), whose kept data is FOLDER/cache
    (PLANNER_CACHE)."""
    job = json.loads((work / "job.json").read_text(encoding="utf-8"))
    opened: set[str] = set()
    root = os.path.realpath(work / "cache")

    def watch(event, args):
        if event in ("open", "sqlite3.connect") and args and isinstance(args[0], (str, bytes, os.PathLike)):
            p = os.path.abspath(os.fsdecode(args[0]))
            if p.startswith(root):
                opened.add(os.path.relpath(p, root).replace("\\", "/"))
    sys.addaudithook(watch)
    with contextlib.ExitStack() as st:
        if mode == "_play":
            import time_machine
            st.enter_context(time_machine.travel(job["started"], tick=True))   # before the tools are read: some take the time then
        from . import common, currents, jobs, retry, route
        jobs.Job.start = lambda self, args: None                     # no background job belongs to a recording
        sys.argv = ["route", *job["args"], "--json", str(work / "plan.json"), "--log", str(work / "plan.log")]
        if not job.get("ahead", True):           # beside the plan, which current is asked first is a matter of luck
            currents.prefetch = lambda *a: None
        if mode == "_record":
            common.REQUEST_LOG = PROJECT / ".cache" / "request_log.sqlite"   # the servers' allowances count these requests too
            exchanges, refused = st.enter_context(listening())
            route.main()
            rec = Recording(job["args"], job["started"], list(exchanges), sorted(refused), {}, ahead=job["ahead"])
            rec.save(work / "said.zip")
            (work / "opened.json").write_text(json.dumps(sorted(opened)), encoding="utf-8")
            return
        rec = Recording.load(Path(job["recording"]))
        common._proxied = False
        common._pace = lambda url: None                              # nobody is spared by waiting between requests here
        common._window_wait = lambda host, windows, cost: None       # nor is any allowance used
        retry.sleep = lambda seconds: None
        server = st.enter_context(Server(rec.exchanges, outage(job.get("outage", {}))))
        st.enter_context(only_from(server, rec.refused))
        missed: list[str] = []
        if rec.box:
            st.enter_context(watching(rec.box, missed))
        try:
            route.main()
        finally:
            (work / "said.json").write_text(json.dumps({"unknown": server.unknown + [f"{x}: outside the thinned recording, record the passage again" for x in sorted(set(missed))], "not_asked": server.not_asked(),
                                                        "asked": sum(server.asked.values())}), encoding="utf-8")


class PlanStopped(RuntimeError):
    """No plan came out; the text: what was said last."""


def _run(mode: str, job: dict, cache: Recording, work: Path) -> subprocess.CompletedProcess:
    (work / "cache").mkdir()
    cache.lay_out(work / "cache")
    (work / "job.json").write_text(json.dumps(job), encoding="utf-8")
    env = {**os.environ, "PLANNER_CACHE": str(work / "cache"), "PYTHONIOENCODING": "utf-8"}
    r = subprocess.run([sys.executable, "-m", "tools.replay", mode, str(work)], cwd=PROJECT, env=env, capture_output=True, text=True, encoding="utf-8")
    if r.returncode or not (work / "plan.json").exists():
        raise PlanStopped(f"the plan stopped ({r.returncode}): {(r.stdout + r.stderr)[-2000:]}")
    return r


def record(name: str, args: list[str]) -> Path:
    kept = tracked_cache()
    with tempfile.TemporaryDirectory() as d:
        work, started = Path(d), time.time()
        _run("_record", {"args": args, "started": started, "ahead": False}, Recording(args, started, [], [], kept), work)
        rec = Recording.load(work / "said.zip")
        opened = set(json.loads((work / "opened.json").read_text(encoding="utf-8")))
        rec.cache = {n: v for n, v in kept.items() if n in opened}
        rec.save(FOLDER / f"{name}.zip")
        drop_unused((FOLDER / f"{name}.zip").parent)
        _write_expected(name, essence(json.loads((work / "plan.json").read_text(encoding="utf-8"))))
    return FOLDER / f"{name}.zip"


def _write_expected(name: str, result: dict) -> None:
    (FOLDER / f"{name}.json").write_text(json.dumps(result, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")


def expected(name: str) -> dict:
    return json.loads((FOLDER / f"{name}.json").read_text(encoding="utf-8"))


def play(name: str, servers_down: dict[str, str] | None = None) -> tuple[dict, dict]:
    """The recorded plan made again: (its essence, {"unknown": requests that were not recorded, "not_asked", "asked"}).
    servers_down: {the end of a server's name: how it fails (OUTAGES)}."""
    return _play(FOLDER / f"{name}.zip", servers_down)


def _without(rec: Recording) -> list[str]:
    """The options that leave out what the planner did not ask for yet when the recording was made."""
    return [] if any(b"stations.forecast" in e.request for e in rec.exchanges) else ["--tide-tables"]


def _play(path: Path, servers_down: dict[str, str] | None = None) -> tuple[dict, dict]:
    rec = Recording.load(path)
    with tempfile.TemporaryDirectory() as d:
        work = Path(d)
        r = _run("_play", {"args": rec.args + _without(rec), "started": rec.started, "recording": str(path), "ahead": rec.ahead, "outage": servers_down or {}}, rec, work)
        said = json.loads((work / "said.json").read_text(encoding="utf-8"))
        return essence(json.loads((work / "plan.json").read_text(encoding="utf-8"))), {**said, "printed": r.stdout}


def thin_to(name: str, new: str) -> Path:
    """A thinned copy of a recording, written only if its plan comes out the same."""
    want, path = expected(name), FOLDER / f"{new}.zip"
    track = [(p[0], p[1]) for l in want["legs"] for p in (l["from"], l["to"])]
    with tempfile.TemporaryDirectory() as d:
        thinned = thin(Recording.load(FOLDER / f"{name}.zip"), track)
        thinned.save(Path(d) / "thin.zip")
        got, said = _play(Path(d) / "thin.zip")
    if (diff := differences(want, got)) or said["unknown"]:
        raise SystemExit("Not written: the plan changes without what was left out:\n" + "\n".join((diff + said["unknown"])[:20]))
    thinned.save(path)
    _write_expected(new, want)
    drop_unused(path.parent)
    return path


def differences(a, b, where: str = "") -> list[str]:
    """Where two results differ, one line each."""
    if isinstance(a, dict) and isinstance(b, dict):
        return [x for k in sorted({*a, *b}) for x in differences(a.get(k), b.get(k), f"{where}.{k}".lstrip("."))]
    if isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        return [x for i, (p, q) in enumerate(zip(a, b)) for x in differences(p, q, f"{where}[{i}]")]
    return [] if a == b else [f"{where}: {a!r} -> {b!r}"]


def main(argv: list[str]) -> int:
    if argv[:1] and argv[0].startswith("_"):     # a plan's own process: nothing of the tools read before its clock is set
        _child(argv[0], Path(argv[1]))
        return 0
    from .common import utf8_console
    utf8_console()
    if len(argv) < 2 or argv[0] not in ("record", "play", "accept", "show", "thin"):
        print(__doc__)
        return 2
    what, name = argv[:2]
    if what == "record":
        path = record(name, [a for a in argv[2:] if a != "--"])
        what = "show"
        print(f"{path.name}: {path.stat().st_size / 1e6:.1f} MB")
    if what == "thin":
        path = thin_to(name, argv[2])
        what, name = "show", argv[2]
        argv = argv[:2]
        print(f"{path.name}: {path.stat().st_size / 1e6:.1f} MB")
    if what == "show":
        rec = Recording.load(FOLDER / f"{name}.zip")
        if len(argv) > 2 and argv[2].isdigit():
            ex = rec.exchanges[int(argv[2]) - 1]
            for raw in (ex.request, ex.response):
                head, _, body = raw.partition(b"\r\n\r\n")
                print(head.decode("latin-1"), f"\n\n[{len(body)} bytes] {body[:600]!r}\n")
            return 0
        n, size = Counter(e.host for e in rec.exchanges), Counter()
        for e in rec.exchanges:
            size[e.host] += len(e.response)
        for h, k in n.most_common():
            print(f"{k:4} requests {size[h] / 1e6:8.2f} MB  {h}")
        for f in failures(rec.exchanges):
            print("failed:", f)
        print(f"kept data it begins with: {len(rec.cache)} files, {sum(len(d) for _, d in rec.cache.values()) / 1e6:.1f} MB; refused: {rec.refused or 'none'}; answers thinned: {len(rec.thinned)}")
        return 0
    t0 = time.monotonic()
    got, said = play(name, dict(a.rsplit("=", 1) for a in argv[2:]))
    print(f"{said['asked']} requests answered in {time.monotonic() - t0:.0f} s; {said['not_asked']} recorded ones not asked")
    for u in said["unknown"]:
        print("not recorded:", u[:300])
    diff = differences(expected(name), got)
    print("\n".join(diff[:40]) or "the plan is the recorded one")
    if what == "accept" and not said["unknown"] and len(argv) == 2:
        _write_expected(name, got)
        return 0
    return 1 if diff or said["unknown"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
