"""The servers the planner asks, one class each: its request limit and its quirks.

The shared web code (common.http_bytes, with common.Service holding the defaults) does what every
server needs: kept-alive connections, Retry-After, the spacing and the windows of a request
limit counted across runs, and the service log; every retry follows tools/retry.py (one retry in a
plan, the background download waiting for a server that does not answer). A server with a limit or a quirk of its own has a
subclass here: its numbers are those of datasources.md ("Request limit"), so change both together,
and its quirks are methods that the tools call instead of fetching it themselves. Each class states
its tries with the reason; a caller does not set them (only robots.txt, whose absence is normal,
is asked once). Any other server takes common.Service's defaults.

CLI:  uv run -m tools.services        every server's settings, one line each
"""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.parse

from . import retry
from .common import (ENC_CACHE, ENC_MAX_AGE_DAYS, SERVER_DOWN, QuotaUsed, Service, http_bytes, http_json,
                     prediction_json, register, stored_json, stored_old, utf8_console)


_WIND_DOWN = ("The wind forecast service (HRRR, RRFS, GFS), the planner's only source of wind, did not "
              "answer ({why}).")


class WindUnavailable(SystemExit):
    """Open-Meteo gave no wind (down, refusing, or this computer's allowance used up). wind.py catches
    it and uses the wind kept from earlier plans; with none kept near enough, the run stops with the message."""


class OpenMeteo(Service):
    """Open-Meteo, the wind models (HRRR, RRFS, GFS). Its free allowance is per minute, hour and day,
    in calls: each point of a request counts as one, a forecast of more than 2 weeks as more (16
    days: 1.14). 500 a minute are kept of the 600 allowed. Requests go one at a time (wind.py)."""
    hosts = ("api.open-meteo.com",)
    name = "Open-Meteo"
    at_once = 2
    tries = 2          # a 429 is asked once more, a minute later (retry_wait_s): a minute's allowance clears in 60 s
    retry_wait_s = 60.0
    windows = ((500, 60), (5000, 3600), (10000, 86400))

    def cost(self, url: str) -> float:
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        points = len((q.get("latitude") or ["0"])[0].split(","))
        days = float((q.get("forecast_days") or ["7"])[0])
        return points * max(1.0, days / 14)

    def forecast(self, url: str, params: dict):
        """The forecast answer (wind.py keeps it for later plans). Refused (429) also after its one
        retry a minute later (a minute's allowance clears in 60 s), or the count shows the allowance
        used up, the run stops with a plain message. Not answering (down, an error page):
        the run stops with a plain message too, as it is the planner's only wind source. Each stop is a
        WindUnavailable, which wind.py catches to use the wind kept from earlier plans."""
        try:
            return http_json(url, params)
        except QuotaUsed as ex:
            raise WindUnavailable("The wind forecast service (HRRR, RRFS, GFS): this computer's free allowance of requests "
                             f"is used up for now. Plan again after {ex.free_at}.") from ex
        except (RuntimeError, OSError, ValueError) as ex:
            cause = ex.__cause__ if isinstance(ex, RuntimeError) else ex
            if isinstance(cause, urllib.error.HTTPError) and cause.code == 429:
                raise WindUnavailable("The wind forecast service (HRRR, RRFS, GFS) refuses more requests from this "
                                      "computer for now (its free allowance: 5,000 calls an hour, 10,000 a day). "
                                      "Plan again in an hour, or tomorrow.") from ex
            if isinstance(cause, urllib.error.HTTPError):
                raise WindUnavailable(_WIND_DOWN.format(why=f"HTTP {cause.code}")) from ex
            raise WindUnavailable(_WIND_DOWN.format(why=str(ex).split(":")[-1].strip() or type(ex).__name__)) from ex


class OpenMeteoHistorical(Service):
    hosts = ("historical-forecast-api.open-meteo.com",)
    name = "Open-Meteo (past forecasts)"
    at_once = 2
    tries = 2          # as Open-Meteo


def blank_image(png: bytes) -> bool:
    """Whether a chart image is almost all one dark colour (a failed render): the chart servers,
    NOAA's and the CHS's, send one now and then."""
    import io
    try:
        from PIL import Image
    except ImportError:
        return False
    hist = Image.open(io.BytesIO(png)).convert("L").resize((64, 64)).histogram()
    return sum(hist[:24]) > 0.6 * sum(hist)


CHART_ANY_AGE_DAYS = 180     # chart outlines and pictures kept whatever NOAA's chart updates (the user, 2026-12-23); the answer store drops answers at 2 x 90 days anyway


class NoaaChartServer(Service):
    """gis.charttools.noaa.gov: ENC Direct (chart data) and NOAAChartDisplay (chart images). It reset
    this computer's connections twice on 2026-12-17, at up to 306 requests a minute."""
    hosts = ("gis.charttools.noaa.gov",)
    name = "NOAA chart server (ENC Direct, chart images)"
    at_once = 8
    interval_s = 0.25
    tries = 2          # a reset connection or a 5xx: the next try seconds later usually works
    QUERY_TRIES = 2    # a valid query answered with an error (an answer, not a failed request): one retry

    def query(self, url: str, params: dict, timeout: float | None = None, any_age: bool = False) -> dict:
        """POST an ENC Direct query, keeping the answer in .cache/enc/ until a chart cell covering
        the query's box changes (tools/encupdates.py), at most ENC_MAX_AGE_DAYS. Repeated queries
        (the same leg, the same chart tile) are then read from disk. The server sometimes answers a
        valid query with an error (400 "Failed to execute query", a different layer each time, the
        same query working seconds later): asked QUERY_TRIES times, 2 s apart (retry.attempts). any_age: kept
        CHART_ANY_AGE_DAYS whatever NOAA's chart updates (the outlines for pictures and distances by water;
        the user, 2026-12-23: the latest charts are not needed there)."""
        from . import encupdates
        box = encupdates.query_box(params)
        for attempt in retry.attempts(2.0, self.QUERY_TRIES):
            d = (stored_json(url, params, ENC_CACHE, CHART_ANY_AGE_DAYS, timeout, post=True) if any_age else
                 stored_json(url, params, ENC_CACHE, ENC_MAX_AGE_DAYS, timeout, post=True,
                             due_since=lambda mt: encupdates.due_since(mt, box)))
            if not (isinstance(d, dict) and "error" in d):
                return d
            if attempt == self.QUERY_TRIES - 1:       # still an error: the answer kept, if any, though out of date
                old = stored_old(url, params, ENC_CACHE, max_age_days=ENC_MAX_AGE_DAYS)
                return d if old is None else old
        return d

    def answer(self, url: str, params: dict, timeout: float | None = None) -> dict:
        """An ENC Direct query not kept (its answer goes into a file of its own, such as the region's
        hazard list), asked again on an error answer as `query` is; still an error, RuntimeError."""
        for _ in retry.attempts(2.0, self.QUERY_TRIES):
            d = http_json(url, params, timeout=timeout, post=True)
            if "error" not in d:
                return d
        raise RuntimeError(f"{url}: {d['error']}")

    def image(self, url: str, params: dict, timeout: float | None = None) -> bytes | None:
        """A chart image (PNG), or None. The server now and then sends back an all-black image (seen
        on a busy evening): asked once more, with a new address so no cache in between returns the
        same image, 3 s later (retry.attempts)."""
        for attempt in retry.attempts(3.0):
            q = dict(params)
            if attempt:
                q["_try"] = attempt
            img = http_bytes(url, q, timeout=timeout)
            if img.startswith(b"\x89PNG") and not blank_image(img):
                return img
        return None


class Sscofs(Service):
    """NOAA's OPeNDAP server for the SSCOFS model files. When it fails (504, no answer), every try
    waits for its timeout, and the plan falls back to the station predictions anyway."""
    hosts = ("opendap.co-ops.nos.noaa.gov",)
    name = "SSCOFS (NOAA OPeNDAP)"
    at_once = 4
    tries = 2          # one more try for a passing failure; more cost minutes (4 files: about 2 min, 2026-12-18)


class CoopsApi(Service):
    """NOAA CO-OPS: tide and current predictions, station metadata. It publishes how much data one
    request may return (6-minute data 1 month, hourly and high/low 1 year), no rate."""
    hosts = ("api.tidesandcurrents.noaa.gov",)
    gives_up_s = 5.0   # reached but failing (503) for this long, 3 requests in a row: no more asked in the run, else every station is tried in turn
    name = "NOAA Tides & Currents API"
    at_once = 4
    tries = 2          # a failed request; a "No Predictions" answer is predictions()'s own retry

    def predictions(self, url: str, params: dict, what: str):
        """A prediction answer (kept, common.prediction_json). The API now and then answers a valid
        request with "No Predictions data was found" and serves it on the next try: asked once
        more, 2 s later (retry.attempts); still an error, LookupError."""
        for _ in retry.attempts(2.0):
            d = prediction_json(url, params)
            if "error" not in d:
                return d
        raise LookupError(f"{what}: " + d["error"].get("message", "no data"))


class Iwls(Service):
    """CHS tides and currents (IWLS API): published 3 requests a second and 30 a minute per IP."""
    hosts = ("api-iwls.dfo-mpo.gc.ca",)
    gives_up_s = 5.0   # reached but failing (503) for this long, 3 requests in a row: no more asked in the run, else every station is tried in turn
    name = "CHS IWLS (tides, currents)"
    at_once = 2
    interval_s = 2.0
    tries = 2          # a 429 (too fast) waits its Retry-After once; the windows keep it from coming
    windows = ((3, 1), (30, 60))
    watched = True


class ChsChart(Service):
    """The CHS ENC Maritime Chart Service. No limit published; it stopped answering this computer
    for hours after a few hundred requests in a minute or two. Once it fails even a sixteenth of a
    tile, it is asked nothing more in the run (`give_up`, `down`): the answers kept still serve."""
    hosts = ("egisp.dfo-mpo.gc.ca",)
    name = "CHS chart service"
    at_once = 2
    interval_s = 0.5
    tries = 2          # it refuses by closing connections: tries more only add to the burst it refuses
    windows = ((120, 60),)
    watched = True
    down = ""

    def give_up(self, reason: str) -> None:
        self.down = reason[:120]

    def check(self) -> None:
        if self.down:
            raise RuntimeError(f"CHS chart service not answering: {self.down}")


class Nonna(Service):
    """NONNA, the CHS 10 m depth grid. No limit published; it refused this computer (403) after
    about 430 requests in under a minute, and after 154 in 3 min at one a second."""
    hosts = ("nonna-geoserver.data.chs-shc.ca",)
    name = "CHS NONNA (depth grid)"
    at_once = 1
    interval_s = 3.0
    tries = 2          # its refusal (403) is not tried again at all; a passing 5xx once more
    windows = ((20, 60),)
    watched = True
    skip_after_failure_s = 7200.0   # down (503 for hours, 2026-12-25): a plan asks nothing for 2 h after the last
                                    # check; the background download, which fetches the squares
                                    # (chs.nonna_wanted), checks at least hourly while it is down


class NwsPoint(Service):
    """forecast.weather.gov, the NWS hourly point forecast. The NWS asks for retries at least a
    minute apart (weather.gov/abusive-user-block), longer than a plan waits: one try per request.
    A plan's crosscheck gives the site BUDGET_S in all and stops asking after MAX_FAILS failures."""
    hosts = ("forecast.weather.gov",)
    name = "NWS point forecast"
    tries = 1          # the NWS asks for retries a minute apart, longer than a plan waits
    MAX_FAILS = 3
    BUDGET_S = 60.0
    watched = True     # a failure is logged in SERVICE_LOG with its reason, to tell a timeout from a refusal
    fails = 0
    deadline: float | None = None
    _lock = threading.Lock()

    def start(self) -> None:
        """A crosscheck begins: its time allowance starts now (longer in slow mode, PLANNER_SLOWDOWN)."""
        from .common import SLOWDOWN
        self.deadline = time.monotonic() + self.BUDGET_S * SLOWDOWN

    def available(self) -> bool:
        return self.fails < self.MAX_FAILS and (self.deadline is None or time.monotonic() <= self.deadline)

    def failed(self) -> None:
        with self._lock:
            self.fails += 1

    def gave_up(self) -> bool:
        """The site failed, be it once, or ran out of time in this crosscheck (its answers missing for that, not for range)."""
        return self.fails > 0 or not self.available()


class NwsApi(Service):
    """api.weather.gov, the NWS API: the marine zone outlines (yearly) and the advisories and warnings in
    force in the zones a plan crosses (one request a plan, kept 30 min). The NWS asks for retries at least
    a minute apart (weather.gov/abusive-user-block): one try."""
    hosts = ("api.weather.gov",)
    name = "NWS API"
    tries = 1


class Overpass(Service):
    """The Overpass API (OpenStreetMap): about 10,000 requests and 1 GB a day per IP published; a
    request refused (429) is to be sent again after 15 s. The main server is for one-off queries;
    the planner sends one a year. A mirror is asked when it fails."""
    hosts = ("overpass-api.de", "overpass.kumi.systems")
    name = "Overpass API (and its mirror)"
    tries = 2          # a 429 is sent again after 15 s (retry_wait_s), as Overpass asks; then the mirror
    retry_wait_s = 15.0
    windows = ((10000, 86400),)
    MIRRORS = ("https://overpass-api.de/api/interpreter", "https://overpass.kumi.systems/api/interpreter")

    def query(self, q: str, timeout: float | None = None) -> dict:
        last = None
        for url in self.MIRRORS:
            try:
                return json.loads(http_bytes(url, {"data": q}, timeout=timeout, post=True))
            except SERVER_DOWN as ex:                     # busy or refusing server, or an HTML error page
                last = ex
        raise RuntimeError(f"Overpass not available: {last}")


class Ncei(Service):
    """NOAA NCEI's DEM image service, the depth grid for legs the chart leaves undecided. depth.py
    asks it with one leg first; if that fails, BlueTopo serves the rest of the run."""
    hosts = ("gis.ngdc.noaa.gov",)
    name = "NOAA NCEI depth grid"
    tries = 2          # while it answered 503, 4 tries with their waits cost each leg about 38 s


class EnvironmentCanada(Service):
    """weather.gc.ca, the Environment Canada marine forecast pages; api.weather.gc.ca, the outlines of their areas."""
    hosts = ("weather.gc.ca", "api.weather.gc.ca")
    name = "Environment Canada marine forecasts"
    tries = 2          # slow to accept a connection at times; the second try got through (2026-12-17)


class NavCen(Service):
    """navcen.uscg.gov, the US Coast Guard Navigation Center: the Local Notice to Mariners data as
    GeoJSON files (MSI page), about 35 files and 7 MB, read once and kept 6 hours (notices.py), for
    20 s at most. No limit published; 4 at a time, 0.25 s apart."""
    hosts = ("www.navcen.uscg.gov", "navcen.uscg.gov")
    name = "US Coast Guard Navigation Center"
    at_once = 4
    interval_s = 0.25


class CcgEnav(Service):
    """e-nav.ccg-gcc.gc.ca, the Canadian Coast Guard's e-Navigation WFS: the navigational warnings
    in force, one request for the whole region, kept 6 hours (notices.py). No limit published."""
    hosts = ("e-nav.ccg-gcc.gc.ca",)
    name = "Canadian Coast Guard e-Navigation"
    at_once = 1
    interval_s = 2.0


OPEN_METEO = register(OpenMeteo())
register(OpenMeteoHistorical())
NOAA_CHARTS = register(NoaaChartServer())
register(Sscofs())
COOPS = register(CoopsApi())
IWLS = register(Iwls())
CHS_CHART = register(ChsChart())
NONNA = register(Nonna())
NWS_POINT = register(NwsPoint())
register(NwsApi())
register(NavCen())
register(CcgEnav())
OVERPASS = register(Overpass())
register(Ncei())
register(EnvironmentCanada())


def main() -> None:
    from .common import SLOWDOWN, _default_service, _services, service
    utf8_console()
    service("example.org")             # applies PLANNER_SLOWDOWN, if set
    if SLOWDOWN > 1:
        print(f"Slow mode: PLANNER_SLOWDOWN={SLOWDOWN:g}")
    rows = list(dict.fromkeys(_services.values())) + [_default_service]
    for s in rows:
        win = ", ".join(f"{n:g} in {w:g} s" for n, w in s.windows) or "-"
        print(f"{s.name:44} {', '.join(s.hosts) or '(any other)':40} at once {s.at_once}, apart {s.interval_s:g} s, "
              f"tries {s.tries}, after 429 at least {s.retry_wait_s:g} s, windows {win}{', logged' if s.watched else ''}")


if __name__ == "__main__":
    main()
