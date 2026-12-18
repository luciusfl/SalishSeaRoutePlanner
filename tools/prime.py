"""Fill the local chart caches ahead of the first plan: the NOAA and the CHS charts at the same time.

A fresh clone has none of the local-only chart answers (.cache/enc/, .cache/pathgrid/), and the
first plan would fetch them one stage after another. This fetches them all at once, in two runs
side by side, each within its own server's request limit (tools/services.py), as they ask
different servers:

  NOAA  the chart update check and the region's hazard list; the 16 chart queries of each path
        finder tile that reaches into Canadian waters; the US-only tiles, fetched and painted; then
        the depth check's chart tiles (0.5°) of the US Salish Sea.
  CHS   the depth areas, soundings and dangers of every Canadian chart tile with Canadian water,
        then its named waters and land (the names of waypoints in Canadian waters).

A path finder tile that reaches into Canada is painted once both of its parts are kept. One tile is
painted at a time (memory). Answers already kept and current are not asked again, so a second run
is quick; a tile whose Canadian part could not be read is not kept and is painted again next time.

CLI:  python -m tools.prime
"""
from __future__ import annotations

import argparse
import threading
import time

from .common import utf8_console


def _log(prefix: str, t0: float):
    lock = threading.Lock()

    def log(msg: str) -> None:
        with lock:
            print(f"{time.time() - t0:6.0f} s  {prefix:5} {msg}", flush=True)
    return log


def _reaches_canada(grid) -> bool:
    from . import chs
    e = grid.envelope()
    return e["ymax"] > chs.REGION[0] and e["ymin"] < chs.REGION[2] and e["xmax"] > chs.REGION[1] and e["xmin"] < chs.REGION[3]


def canadian_chart_tiles() -> list[tuple[int, int]]:
    """The CHS chart tiles (chs.py's land tiles) holding Canadian chart water on the Canadian side of
    the boundary, where no NOAA chart covers: the ones the path finder's painting and the Canadian
    leg check ask for. From the land tiles kept in git, so nothing is fetched to choose them."""
    import numpy as np
    from . import chs
    from .ecmarine import canadian
    ni, nj = chs._n_tiles()
    out = []
    step = 15                                   # every 15th cell: about 400 m
    for i in range(ni):
        for j in range(nj):
            t = chs.tile(i, j, fetch=False)
            if t is None:
                continue
            a = np.asarray(t)[::step, ::step]
            rows, cols = np.nonzero(a == chs.WATER)
            if not len(rows):
                continue
            s, w, n, e = chs._tile_box(i, j)
            k = a.shape[0]
            if any(canadian(n - (r + 0.5) * (n - s) / k, w + (c + 0.5) * (e - w) / k) for r, c in zip(rows, cols)):
                out.append((i, j))
    return out


def prime(names: bool = True, depth_tiles: bool = True) -> dict:
    from . import chs, depth, pathfinder
    from .services import CHS_CHART
    t0 = time.time()
    log_n, log_c, log_p = _log("NOAA", t0), _log("CHS", t0), _log("paint", t0)
    paint_lock = threading.Lock()
    tiles = pathfinder.all_tiles()
    due = [k for k in tiles if pathfinder.tile_due(*k)]       # also runs the weekly chart update check
    grids = {k: pathfinder.tile_grid(*k) for k in due}
    ca_tiles = [k for k in due if _reaches_canada(grids[k])]
    us_tiles = [k for k in due if k not in ca_tiles]
    noaa_ca_ready, chs_done = threading.Event(), threading.Event()
    result = {"painted": 0, "partial": [], "current": len(tiles) - len(due), "errors": []}

    def paint(k, log):
        with paint_lock:
            t1 = time.time()
            pathfinder.tile(*k, pathfinder.CELL_M, log=lambda m: None)
            if pathfinder.tile_due(*k):
                result["partial"].append(f"{k[0]},{k[1]}")
                log(f"tile {k[0]},{k[1]}: Canadian part not read; not kept")
            else:
                result["painted"] += 1
                log(f"tile {k[0]},{k[1]} painted, {time.time() - t1:.0f} s")

    def noaa():
        try:
            log_n(f"{len(due)} of {len(tiles)} path finder tiles due ({len(ca_tiles)} reaching into Canada)")
            depth.hazard_layers()
            log_n("hazard list ready")
            for n, k in enumerate(ca_tiles, 1):
                pathfinder.noaa_polygons(grids[k])
                log_n(f"chart answers of tile {k[0]},{k[1]} kept ({n}/{len(ca_tiles)})")
        except Exception as ex:
            result["errors"].append(f"NOAA: {ex}")
            log_n(f"stopped: {str(ex)[:120]}")
            return
        finally:
            noaa_ca_ready.set()
        try:
            for k in us_tiles:
                pathfinder.noaa_polygons(grids[k])
                paint(k, log_n)
            if depth_tiles:
                b = depth.SALISH_BOX
                area = depth.area_tiles(b["ymin"], b["xmin"], b["ymax"], b["xmax"])
                layers = {svc: [(key, lid) for key, lid in depth._layer_ids(svc).items()
                                if key not in depth.CLEARANCES and key not in depth.HAZARD_LAYERS] for svc in depth.SCALES}
                for n, (s, w, nn, e) in enumerate(area, 1):
                    env = {"xmin": w, "ymin": s, "xmax": e, "ymax": nn, "spatialReference": {"wkid": 4326}}
                    from concurrent.futures import ThreadPoolExecutor
                    with ThreadPoolExecutor(max_workers=8) as ex:
                        list(ex.map(lambda j: depth._query_envelope(j[0], j[1], env),
                                    [(svc, lid) for svc in depth.SCALES for _, lid in layers[svc]]))
                    if n % 6 == 0 or n == len(area):
                        log_n(f"depth check chart tiles {n}/{len(area)}")
        except Exception as ex:
            result["errors"].append(f"NOAA: {ex}")
            log_n(f"stopped: {str(ex)[:120]}")

    def canada():
        try:
            from concurrent.futures import ThreadPoolExecutor
            keys = canadian_chart_tiles() if ca_tiles or names else []
            log_c(f"{len(keys)} Canadian chart tiles")
            count_lock, done = threading.Lock(), [0]

            def one(job):
                (i, j), L = job
                if CHS_CHART.down:
                    return
                try:
                    chs.tile_objects(i, j, L)
                except Exception:
                    pass
                with count_lock:
                    done[0] += 1
                    if done[0] % 50 == 0:
                        log_c(f"{done[0]} answers")

            def run(layers, what):
                with ThreadPoolExecutor(max_workers=2) as ex:   # services.ChsChart: 2 at once, its pace and window
                    list(ex.map(one, [(k, L) for L in layers for k in keys]))
                log_c(f"{what} kept" if not CHS_CHART.down else
                      f"stopped: the service stopped answering ({CHS_CHART.down})")
            run([chs.LAYER_DEPTHS, chs.LAYER_HAZARDS], "depths and dangers")
            chs_done.set()                           # painting can start
            if names and not CHS_CHART.down:
                run([chs.LAYER_NAMES], "names")
            if CHS_CHART.down:
                result["errors"].append(f"CHS: {CHS_CHART.down}")
        finally:
            chs_done.set()

    def paint_canadian():
        noaa_ca_ready.wait()
        chs_done.wait()
        for k in ca_tiles:
            paint(k, log_p)

    threads = [threading.Thread(target=f, name=f.__name__) for f in (noaa, canada, paint_canadian)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    result["seconds"] = round(time.time() - t0)
    return result


def main() -> None:
    utf8_console()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--no-names", action="store_true", help="leave out the Canadian chart names (waypoint names)")
    ap.add_argument("--no-depth-tiles", action="store_true", help="leave out the depth check's chart tiles")
    a = ap.parse_args()
    r = prime(names=not a.no_names, depth_tiles=not a.no_depth_tiles)
    m, s = divmod(r["seconds"], 60)
    print(f"Done in {m} min {s} s: {r['painted']} path finder tiles painted, {r['current']} already current"
          + (f", {len(r['partial'])} not kept (Canadian part missing: run again later): {', '.join(r['partial'])}"
             if r["partial"] else "") + ".")
    for e in r["errors"]:
        print("  " + e[:200])


if __name__ == "__main__":
    main()
