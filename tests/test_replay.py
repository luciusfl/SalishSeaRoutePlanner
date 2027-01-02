"""Recorded web answers (tools/replay.py): a whole plan made again from them; and the planner's own web code
(common.http_bytes) against a server on this computer that answers well, late, half, or not at all."""
import http.client
import json
import socket
import time
import urllib.error

import numpy as np
import pytest

from tools import common, currents, depth, notices, replay, retry
from tools.replay import Exchange, Recording


def ask(path, host="data.example.gov", method="GET", body=b"", **headers):
    lines = [f"{method} {path} HTTP/1.1", f"Host: {host}", *(f"{k.replace('_', '-')}: {v}" for k, v in headers.items())]
    if body:
        lines.append(f"Content-Length: {len(body)}")
    return "\r\n".join(lines).encode() + b"\r\n\r\n" + body


def reply(body=b"ok", status="200 OK", *headers):
    return "\r\n".join([f"HTTP/1.1 {status}", f"Content-Length: {len(body)}", *headers]).encode() + b"\r\n\r\n" + body


# ---------------------------------------------------------------- whole plans

@pytest.mark.parametrize("name", sorted(p.stem for p in replay.FOLDER.glob("*.zip")))
def test_the_recorded_plan_comes_out_the_same(name):
    """After a change that is meant to change it: uv run --group test -m tools.replay accept NAME, and read the difference."""
    got, said = replay.play(name)
    assert said["unknown"] == [] and said["asked"] > 0
    assert replay.differences(replay.expected(name), got) == []


DAYS_AHEAD, FULL = "shilshole-kingston-days-ahead", "shilshole-kingston"
MARINE, TIDES = "NWS marine warnings could not be read", "the tide predictions of the NOAA stations could not be fetched"
US = "US Coast Guard Local Notice to Mariners: not retrieved, as the "
CA = "Canadian Coast Guard navigational warnings: not retrieved, as the "
SAID = [   # (recording, server, how it fails, what the plan must say)
    (DAYS_AHEAD, "open-meteo.com", "too many", "No wind data for the whole passage, as the wind forecast service refused more requests"),
    (DAYS_AHEAD, "open-meteo.com", "sorry", "No wind data for the whole passage, as the wind forecast service did not answer"),
    (DAYS_AHEAD, "open-meteo.com", "cut", "No wind data for the whole passage, as the wind forecast service did not answer"),
    (DAYS_AHEAD, "tidesandcurrents.noaa.gov", "busy", TIDES), (DAYS_AHEAD, "tidesandcurrents.noaa.gov", "sorry", "the tidal current predictions of the NOAA stations could not"),
    (DAYS_AHEAD, "api.weather.gov", "sorry", MARINE), (DAYS_AHEAD, "api.weather.gov", "refuse", MARINE),
    (DAYS_AHEAD, "navcen.uscg.gov", "busy", US + "server answered with HTTP error 503"), (DAYS_AHEAD, "navcen.uscg.gov", "sorry", US + "server's answer could not be read"),
    (DAYS_AHEAD, "navcen.uscg.gov", "blank", US + "server's answer could not be read"),
    (DAYS_AHEAD, "e-nav.ccg-gcc.gc.ca", "sorry", CA + "server's answer could not be read"),
    (FULL, "opendap.co-ops.nos.noaa.gov", "busy", "No current data due to outside SSCOFS range"),
    (FULL, "gis.charttools.noaa.gov", "busy", "No plan was made: NOAA's chart server"), (FULL, "gis.charttools.noaa.gov", "sorry", "No plan was made: NOAA's chart server"),
    (FULL, "", "refuse", "No plan was made: NOAA's chart server"), (DAYS_AHEAD, "", "refuse", "No wind data for the whole passage"),
    ("deception-pass", "tidesandcurrents.noaa.gov", "busy", "PST): current not known, taken as 0 in the times of this plan; no prediction of its slack: look it up before leaving."),
    ("dodd-narrows", "api-iwls.dfo-mpo.gc.ca", "busy", "PST): current not known, taken as 0 in the times of this plan; no prediction of its slack: look it up before leaving."),
    ("dodd-narrows", "api-iwls.dfo-mpo.gc.ca", "sorry", "the tidal current predictions of the CHS stations could not be fetched, as the CHS IWLS did not answer"),
    ("dodd-narrows", "weather.gc.ca", "sorry", "marine forecast for Strait of Georgia - south of Nanaimo could not be read (the page has no place for warnings): check it before leaving."),
    ("haro-strait", "weather.gc.ca", "busy", "marine forecast for Strait of Georgia - south of Nanaimo could not be read"),
    ("haro-strait", "api.weather.gov", "busy", MARINE),
    ("swinomish-channel", "open-meteo.com", "too many", "No wind data for the whole passage, as the wind forecast service refused more requests"),
]


@pytest.fixture(scope="module")
def outages():
    """What every plan of SAID printed: six made at a time, as each is a program of its own."""
    from concurrent.futures import ThreadPoolExecutor

    def plan(case):
        name, server, how, _ = case
        try:
            return replay.play(name, {server: how})[1]["printed"]
        except replay.PlanStopped as ex:
            return str(ex)
    with ThreadPoolExecutor(6) as ex:
        return dict(zip(SAID, ex.map(plan, SAID)))


@pytest.mark.parametrize("case", SAID, ids=lambda c: f"{c[1] or 'every server'} {c[2]}")
def test_a_server_that_fails_is_named_in_the_plan(outages, case):
    """No outage is passed over in silence, and none ends in a program error."""
    assert case[3] in outages[case] and "Traceback" not in outages[case]


def test_there_is_a_recording():
    assert list(replay.FOLDER.glob("*.zip"))


@pytest.mark.parametrize("path", sorted(replay.FOLDER.glob("*.zip")), ids=lambda p: p.stem)
def test_a_recording_holds_nothing_private(path):
    rec = Recording.load(path)
    for ex in rec.exchanges:
        for raw in (ex.request, ex.response):
            assert replay.cleaned(raw) == raw
        assert b"RoutePlanner/1.0" in ex.request
    parts = {str(i): e.request + e.response for i, e in enumerate(rec.exchanges)}
    assert replay.private_in(parts, replay.private_words()) == [] and path.stat().st_size < 8e6


def test_an_unreadable_notices_answer_is_not_kept(monkeypatch, tmp_path):
    monkeypatch.setattr(notices, "DIR", tmp_path)
    monkeypatch.setattr(notices, "http_bytes", lambda *a, **k: page[0])
    page = [b"<html>Down for maintenance</html>"]
    for _ in range(2):
        with pytest.raises(ValueError):
            notices._us_files()
    assert not list(tmp_path.iterdir())
    page[0] = b'<a href="/sites/default/files/msi/bridges_1.geojson">'
    assert notices._us_files() == ["bridges_1"]
    page[0] = b"<html>Down for maintenance</html>"
    assert notices._us_files() == ["bridges_1"]                                  # the good one kept
    next(tmp_path.iterdir()).write_bytes(page[0])                                # one kept by an older version: asked again
    page[0] = b'<a href="/sites/default/files/msi/hazards_1.geojson">'
    assert notices._us_files() == ["hazards_1"]
    page[0] = b'{"error": "no"}'
    with pytest.raises(ValueError):
        notices._us_file_items("bridges_1")
    with pytest.raises(ValueError):
        notices._ca_items()


# ---------------------------------------------------------------- the planner's web code

@pytest.fixture
def web(monkeypatch, tmp_path):
    """web(exchanges or {path: answers}, trouble): the server that every request goes to. web.waits: the pauses before asking again."""
    from contextlib import ExitStack
    waits = []
    for name, value in (("_idle", {}), ("_resolved", set()), ("_host_down", {}), ("_connect_fails", {}), ("_answer_fails", {}), ("_host_slots", {}), ("_proxied", False),
                        ("_status", None), ("SERVER_STATUS", tmp_path / "status.json"), ("REQUEST_LOG", tmp_path / "log.sqlite"), ("_log_db", None)):
        monkeypatch.setattr(common, name, value)
    monkeypatch.setattr(common, "_log_service", lambda line: None)
    monkeypatch.setattr(retry, "sleep", waits.append)
    with ExitStack() as st:
        def start(answers, trouble=None, refused=()):
            if isinstance(answers, dict):
                answers = [Exchange("data.example.gov", "https", ask(p), r) for p, rs in answers.items() for r in (rs if isinstance(rs, list) else [rs])]
            server = st.enter_context(replay.Server(answers, trouble))
            st.enter_context(replay.only_from(server, refused))
            return server
        start.waits = waits
        yield start


URL = "https://data.example.gov/a"


def test_an_answer_arrives_whole_and_the_connection_is_used_again(web):
    chunked = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n3\r\nabc\r\n2\r\nde\r\n0\r\n\r\n"
    to_the_end = b"HTTP/1.1 200 OK\r\nServer: old\r\n\r\nuntil it closes"
    s = web({"/a": reply(b"\x00\xff" * 5000), "/b": chunked, "/c": to_the_end})
    assert common.http_bytes(URL) == b"\x00\xff" * 5000
    assert len(common._idle[("https", "data.example.gov", 443)]) == 1
    assert common.http_bytes("https://data.example.gov/b") == b"abcde" and common.http_bytes("https://data.example.gov/c") == b"until it closes"
    assert s.unknown == [] and s.not_asked() == 0


def test_what_is_asked(web):
    form = b"where=1%3D1&n=5"
    s = web([Exchange("data.example.gov", "https", ask("/q", method="POST", body=form), reply(b'{"n": 5}')),
             Exchange("data.example.gov", "https", ask("/q?where=1%3D1&n=5"), reply(b'{"n": 6}'))])
    p = {"where": "1=1", "n": 5}
    assert common.http_json("https://data.example.gov/q", p, post=True) == {"n": 5} and common.http_json("https://data.example.gov/q", p) == {"n": 6}
    assert s.unknown == []


def test_a_page_that_moved_is_followed(web):
    s = web([Exchange("www.example.gov", "http", ask("/old", "www.example.gov"), reply(b"", "301 Moved", "Location: https://data.example.gov/a")),
             Exchange("data.example.gov", "https", ask("/a"), reply(b"here")),
             Exchange("data.example.gov", "https", ask("/round"), reply(b"", "302 Found", "Location: /round"))])
    assert common.http_bytes("http://www.example.gov/old") == b"here" and s.unknown == []
    with pytest.raises(RuntimeError):
        common.http_bytes("https://data.example.gov/round")
    assert max(s.asked.values()) <= 12


@pytest.mark.parametrize("status", ["503 Busy", "429 Slow Down"])
def test_a_busy_server_is_asked_once_more_as_late_as_it_wants(web, status):
    s = web({"/a": [reply(b"", status, "Retry-After: 7"), reply(b"now")]})
    assert common.http_bytes(URL) == b"now" and web.waits == [7] and sum(s.asked.values()) == 2


@pytest.mark.parametrize("status, times", [("404 Not Found", 1), ("403 Forbidden", 1), ("400 Bad Request", 1), ("429 Slow Down", 2), ("500 Oops", 2), ("504 Late", 2)])
def test_what_is_asked_again(web, status, times):
    s = web({"/a": reply(b"no", status)})
    with pytest.raises((RuntimeError, urllib.error.HTTPError)):
        common.http_bytes(URL)
    assert sum(s.asked.values()) == times


@pytest.mark.parametrize("answer", [reply(b"x" * 1000), b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n3e8\r\n" + b"x" * 1000 + b"\r\n0\r\n\r\n"])
def test_half_an_answer_is_never_taken_for_the_whole(web, answer):
    web({"/a": answer}, trouble=lambda host, request: "cut")
    with pytest.raises(RuntimeError):
        common.http_bytes(URL)


def test_a_server_that_takes_too_long(web):
    web({"/a": reply()}, trouble=lambda host, request: 1.0)
    t = time.monotonic()
    with pytest.raises(RuntimeError) as e:
        common.http_bytes(URL, timeout=0.1)
    assert time.monotonic() - t < 0.9 and isinstance(e.value.__cause__, TimeoutError)


def test_a_server_that_never_answers_is_left_alone_after_three_connections(web, capsys):
    s = web({"/a": reply()}, trouble=lambda host, request: "refuse")
    for _ in range(4):
        with pytest.raises(RuntimeError):
            common.http_bytes(URL)
    assert sum(s.asked.values()) == common.HOST_DOWN_AFTER and "not answering" in capsys.readouterr().err


@pytest.mark.parametrize("host, seconds, then, asked", [
    ("api-iwls.dfo-mpo.gc.ca", 2.5, "busy", 3), ("api.tidesandcurrents.noaa.gov", 2.5, "busy", 3),
    ("api-iwls.dfo-mpo.gc.ca", 1.0, "busy", 6),            # not yet 5 s: it may be a hiccup
    ("api-iwls.dfo-mpo.gc.ca", 30.0, "busy", 3),           # two slow failures are not enough
    ("api-iwls.dfo-mpo.gc.ca", 2.5, "well", 8),            # an answer in between begins the count again
    ("data.example.gov", 2.5, "busy", 8)])                 # a server without the rule is asked on
def test_a_server_that_stays_busy_is_given_up(web, monkeypatch, host, seconds, then, asked):
    """With the tide server busy a plan went on from station to station, each asked twice, and waited for the
    server's allowance of 30 requests a minute: off Dodd Narrows more than ten minutes."""
    now = [0.0]
    monkeypatch.setattr(common, "_window_wait", lambda *a: None)
    monkeypatch.setattr(common, "_pace", lambda url: None)
    monkeypatch.setattr(common.time, "monotonic", lambda: now[0])
    sent = []

    def fetch(url, body, timeout):
        sent.append(url)
        if then == "well" and url.endswith(("/2", "/5")):
            return b"ok"
        raise urllib.error.HTTPError(url, 503, "Busy", {}, None)
    monkeypatch.setattr(common, "_fetch", fetch)
    for k in range(8):
        try:
            common.http_bytes(f"https://{host}/{k}")
        except RuntimeError:
            pass
        now[0] += seconds
    assert len(set(sent)) == asked


def test_the_background_download_waits_for_a_busy_server_instead(web, monkeypatch):
    """It has the time: its own gate holds the requests (retry.GATE), and no server is given up."""
    from tools import retry
    monkeypatch.setattr(retry, "background", lambda: True)
    monkeypatch.setattr(common, "_window_wait", lambda *a: None)
    monkeypatch.setattr(common, "_pace", lambda url: None)
    now = [0.0]
    monkeypatch.setattr(common.time, "monotonic", lambda: now.append(now[-1] + 10) or now[-1])
    monkeypatch.setattr(common, "_fetch", lambda *a: (_ for _ in ()).throw(TimeoutError("slow")))
    for k in range(5):
        with pytest.raises(RuntimeError):
            common.http_bytes(f"https://api-iwls.dfo-mpo.gc.ca/{k}")
    assert common._host_down == {} and common._answer_fails == {}


def test_a_kept_connection_the_server_closed_is_replaced(web):
    s = web({"/a": reply(), "/b": reply(b"b")}, trouble=lambda host, request: "refuse" if b"/b" in request and not gone and not gone.append(1) else None)
    gone = []
    common.http_bytes(URL)
    assert common.http_bytes("https://data.example.gov/b") == b"b" and web.waits == [] and s.asked[replay.request_key(ask("/b"))] == 2


def test_a_server_that_refuses_the_connection(web):
    s = web({"/a": reply()}, refused=["data.example.gov"])
    with pytest.raises(RuntimeError):
        common.http_bytes(URL)
    assert not s.asked


def test_an_allowance_used_up_is_not_overrun(web, monkeypatch):
    """Open-Meteo's allowance per minute, hour and day: a request that would pass it waits or is not sent."""
    host = "api.open-meteo.com"
    svc = common.service(host)
    s = web([Exchange(host, "https", ask("/v1/gfs?latitude=1%2C2", host), reply(b"[]"))])
    monkeypatch.setattr(type(svc), "windows", [(3, 86400)])
    monkeypatch.setattr(type(svc), "cost", lambda self, url: 2)
    url = f"https://{host}/v1/gfs"
    assert common.http_json(url, {"latitude": "1,2"}) == []
    with pytest.raises(common.QuotaUsed):
        common.http_json(url, {"latitude": "1,2"})
    assert sum(s.asked.values()) == 1
    common._log_db.close()


def test_open_meteos_allowance_is_counted_as_it_counts():
    """Its answers name what each request cost of the 600 a minute."""
    n = 0
    for path in replay.FOLDER.glob("*.zip"):
        for ex in Recording.load(path).exchanges:
            if ex.host == "api.open-meteo.com":
                target = replay.split_message(ex.request)[0].split(b" ")[1].decode()
                headers = replay.split_message(ex.response)[1]
                assert common.service(ex.host).cost(f"https://{ex.host}{target}") == float(replay.header(headers, b"x-ratelimit-cost"))
                assert replay.header(headers, b"x-ratelimit-limit") == b"600.0"
                n += 1
    assert n >= 6


# ---------------------------------------------------------------- the recorder itself

def test_what_is_heard_is_what_was_said(web, tmp_path):
    answers = {"/a": reply(b"one", "200 OK", "X-Odd:  Two  Spaces "), "/b": b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n3\r\nabc\r\n0\r\n\r\n"}
    web(answers)
    with replay.listening() as (heard, refused):
        common.http_bytes(URL), common.http_bytes("https://data.example.gov/b")
    assert [e.response for e in heard] == list(answers.values()) and not refused
    assert [e.request.split(b"\r\n")[0] for e in heard] == [b"GET /a HTTP/1.1", b"GET /b HTTP/1.1"] and heard[0].scheme == "https"
    assert b"User-Agent: RoutePlanner/1.0" in heard[0].request
    assert http.client.HTTPConnection.response_class is http.client.HTTPResponse                 # and it stops listening
    rec = Recording(["--x", "é"], 1.5, heard, ["gone.example"], {"a/b.json": (1e9, b"{}")})
    rec.save(tmp_path / "r.zip")
    back = Recording.load(tmp_path / "r.zip")
    assert [(e.host, e.scheme, e.request, e.response) for e in back.exchanges] == [(e.host, e.scheme, e.request, e.response) for e in heard]
    assert (back.args, back.started, back.refused, back.cache) == (rec.args, 1.5, ["gone.example"], rec.cache)
    back.lay_out(tmp_path / "c")
    assert (tmp_path / "c/a/b.json").stat().st_mtime == 1e9


def test_a_request_never_recorded_is_refused_and_named(web):
    s = web({"/a": reply()})
    with pytest.raises(urllib.error.HTTPError):
        common.http_bytes("https://data.example.gov/other")
    assert s.unknown == ["GET /other at data.example.gov"]


def test_the_same_request_twice_gets_its_answers_in_order(web):
    web({"/a": [reply(b"1"), reply(b"2")]})
    assert [common.http_bytes(URL) for _ in range(3)] == [b"1", b"2", b"2"]


def test_cookies_and_sign_ins_are_not_kept():
    raw = reply(b"body\r\n\r\nSet-Cookie: in the body", "200 OK", "Set-Cookie: id=1", "X: 1", "set-cookie: b=2")
    assert replay.cleaned(raw) == reply(b"body\r\n\r\nSet-Cookie: in the body", "200 OK", "X: 1")
    assert replay.cleaned(ask("/a", Authorization="x", Cookie="y")) == ask("/a") and replay.cleaned(b"") == b""


def test_a_recording_with_this_computers_name_is_not_written(tmp_path):
    name = socket.gethostname()
    assert len(name) >= 4
    with pytest.raises(SystemExit) as e:
        Recording([], 0, [Exchange("h", "https", ask("/a"), reply(f"for {name.upper()}".encode()))], [], {}).save(tmp_path / "r.zip")
    assert "0001.response" in str(e.value) and name.lower() not in str(e.value).lower() and not (tmp_path / "r.zip").exists()


def test_failures_and_ends():
    e = lambda r, q="/a": Exchange("h", "https", ask(q), r)
    assert replay.failures([e(reply()), e(reply(b"", "504 Late")), e(b""), e(reply(b"", "404 No")), e(reply(b"", "429 Slow")), e(reply(b""))]) == \
        ["2: h: 504 Late", "3: h: closed without a word", "5: h: 429 Slow", "6: h: 200 OK, an empty page"]
    ends = replay.ends_with_close
    assert not ends(ask("/"), reply()) and ends(ask("/"), b"HTTP/1.1 200 OK\r\n\r\nx") and ends(ask("/"), reply(b"", "200 OK", "Connection: Close"))
    assert not ends(ask("/", method="HEAD"), b"HTTP/1.1 200 OK\r\n\r\n") and not ends(ask("/"), b"HTTP/1.1 304 Same\r\n\r\n")


def test_the_differences_are_told():
    a = {"eta": 1, "legs": [{"nm": 2}], "w": ["x"]}
    assert replay.differences(a, json.loads(json.dumps(a))) == []
    assert replay.differences(a, {"eta": 1, "legs": [{"nm": 3}], "w": []}) == ["legs[0].nm: 2 -> 3", "w: ['x'] -> []"]


# ---------------------------------------------------------------- a recording thinned

def test_features_far_from_the_route_become_empty_ones():
    ring = lambda w, s, e, n: {"attributes": {"id": w}, "geometry": {"rings": [[[w, s], [w, n], [e, n], [e, s], [w, s]]]}}
    point = lambda x, y: {"attributes": {"id": x}, "geometry": {"x": x, "y": y}}
    d = {"exceededTransferLimit": True, "features": [ring(0, 0, 1, 1), ring(-5, -5, 9, 9), ring(3, 3, 4, 4), point(0.5, 0.5), point(9, 0.5), {"attributes": {"id": 7}}]}
    out = json.loads(replay.fewer_features(json.dumps(d).encode(), (0.4, 0.4, 0.6, 0.6)))
    assert out["features"] == [d["features"][0], d["features"][1], {"attributes": {}}, d["features"][3], {"attributes": {}}, d["features"][5]]
    assert out["exceededTransferLimit"] and replay.fewer_features(b'{"error": 1}', (0, 0, 1, 1)) == b'{"error": 1}'


def test_currents_far_from_the_route_become_zero():
    lat, lon = np.array([1.0, 2.0, 3.0, 4.0, 5.0]), np.zeros(5)
    one = lambda v: np.array([3, 3], ">u4").tobytes() + np.array(v, ">f4").tobytes()
    body = b"Dataset {...}\nData:\n" + one([10, 20, 30]) + one([-1, -2, -3])
    out = replay.fewer_currents("GET /x.dods?u[0:1:0][0:1:0][1:1:3],v[0:1:0][0:1:0][1:1:3] HTTP/1.1", body, (2.5, -1, 3.5, 1), lon, lat)
    assert out == b"Dataset {...}\nData:\n" + one([0, 20, 0]) + one([0, -2, 0])


def test_a_look_beyond_a_thinned_recording_is_named(monkeypatch):
    """Else a change that makes the planner look further would find open, still water there, and pass."""
    monkeypatch.setattr(depth, "chart_check", lambda *a, **k: "checked")
    monkeypatch.setattr(currents, "sscofs_currents", lambda queries: "currents")
    box, missed = (47.0, -123.0, 48.0, -122.0), []
    with replay.watching(box, missed):
        assert depth.chart_check(47.5, -122.5, 47.6, -122.5, 5.0) == "checked" and currents.sscofs_currents([(47.5, -122.5, None)]) == "currents"
        assert missed == []
        depth.chart_check(47.5, -122.5, 47.9995, -122.5, 5.0), currents.sscofs_currents([(47.5, -122.5, None), (47.5, -123.2, None)])
    assert missed == ["the chart at 47.9995, -122.5000", "the tidal current at 47.5000, -123.2000"]
    assert depth.chart_check() == "checked" and all(r.box and r.thinned for r in [Recording.load(replay.FOLDER / f"{FULL}.zip")])


def test_a_thinned_answer_keeps_its_headers_and_form():
    chunked = b"HTTP/1.1 200 OK\r\nX: 1\r\nTransfer-Encoding: chunked\r\n\r\n3\r\nabc\r\n2\r\nde\r\n0\r\n\r\n"
    head, body = replay.unframed(chunked)
    assert body == b"abcde" and replay.unframed(replay.framed(head, b"xy")) == (head, b"xy")
    assert replay.framed(*[replay.unframed(reply(b"long", "200 OK", "X: 1"))[0], b"s"]) == reply(b"s", "200 OK", "X: 1")


def test_shared_tables_no_recording_names_are_deleted(tmp_path):
    save = lambda n, **c: Recording([], 0, [], [], {k: (1.0, v) for k, v in c.items()}).save(tmp_path / f"{n}.zip")
    save("one", a=b"1", b=b"2"), save("two", b=b"2")
    assert len(list((tmp_path / "kept").iterdir())) == 2 and replay.drop_unused(tmp_path) == []
    (tmp_path / "one.zip").unlink()
    assert len(replay.drop_unused(tmp_path)) == 1 and Recording.load(tmp_path / "two.zip").cache == {"b": (1.0, b"2")}
