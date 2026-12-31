"""Pass lines drawn by hand: the editor page, and the check of what was drawn.

The stored lines through the narrow passes (.cache/passes.json "line") are best drawn by a sailor's eye:
waypoints in the middle of the channel, straight legs, a bend only where the channel or an obstruction
needs one. This tool makes the page to draw them on and checks the result before it goes in.

  build OUT [--pass NAME ...] [--proposal FILE]
      The editor page in folder OUT (index.html, passes.json, img/<n>.jpg), published as an artifact page
      with the db capability ({"db": {"rules": [{"path": "lines", "read": "view", "write": "owner"}]}}).
      One chart image per pass (NOAA, with the CHS chart where no NOAA chart covers; 2.5 m per pixel, coarser
      only to stay under 6 megapixels), the line stored now (grey dashes) and, with --proposal (a JSON file
      {name: [[lat, lon], ...]}), a proposal to start from. The page knows each image's Web Mercator box,
      so every click becomes a latitude and longitude (to 5 decimals, about 1 m; the clicks themselves are
      good to a pixel or two). Saved lines go to the page's db: collection "lines", one document per pass
      {name, points: [[lat, lon], ...], saved}.
  check FILE [--depth NAME=FT ...] [--accept NAME ...] [--apply]
      FILE: the saved lines, as db_list writes them with as_file (one JSON object per line, {id, data}) or
      {name: [[lat, lon], ...]}. For each line: every leg checked by depth.check_leg at the depth the pass
      keeps (line_depth_ft, and where a leg fails there the boat's pass depth, draft + pass margin, 12 ft for
      the Tartan 4100, written as line_depth_ft; least_depth_ft for a shallow pass), 30 m from rocks, wrecks, obstructions and
      shoal soundings (15 m on a shallow pass, whose lines were drawn closer), and a route test: the path
      finder from the stored line's first point to its last with the drawn line in its place must take the
      drawn line and reach the end (else the shorter line leaves water the coarse grid closes). With --apply
      the lines that pass go into .cache/passes.json ("line"; "line_source" says it was drawn by hand and
      checked), the others are listed with the reason and left as they are. --depth NAME=FT checks a pass's
      line at another depth (the skipper's choice: a straight line over a patch a little shoaler than the
      stored depth) and writes it as the pass's line_depth_ft. --accept NAME: the skipper's exception, the
      line written whatever the check found, with the findings kept ("line_exception"), so a plan taking the
      pass warns with them and checks the tide at passing on the shallowest depth found.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

from . import boat as boat_mod
from .common import CACHE_DIR, FT_PER_M, M_PER_NM, distance_m, record_path, records_from, utf8_console, write_atomic

PAGE = Path(__file__).with_name("lineeditor.html")
MAX_PX, MIN_M_PX, TILE_PX, MARGIN_M = 6_000_000, 2.5, 2000, 300
BUFFER_M, SHALLOW_BUFFER_M = 30, 15


def _passes() -> dict:
    return json.loads(record_path("passes").read_text(encoding="utf-8"))


def build(out: str | Path, names: list[str] | None = None, proposal: dict | None = None, log=print) -> Path:
    """The editor page in folder out: index.html, passes.json (each pass: name, old line, proposal, image,
    Mercator box, size, m per px) and one chart image per pass."""
    from PIL import Image
    from .common import merc
    from .map import _chart_image
    out = Path(out)
    (out / "img").mkdir(parents=True, exist_ok=True)
    items = [{"name": p["name"], "old": p["line"], "prop": (proposal or {}).get(p["name"]) or []}
             for p in _passes()["passes"] if p.get("line") and (not names or p["name"] in names)]

    def one(k_it):
        k, it = k_it
        pts = [merc(*p) for p in it["old"] + it["prop"]]
        x0, x1 = min(p[0] for p in pts) - MARGIN_M, max(p[0] for p in pts) + MARGIN_M
        y0, y1 = min(p[1] for p in pts) - MARGIN_M, max(p[1] for p in pts) + MARGIN_M
        c = math.cos(math.radians(it["old"][0][0]))          # ground m = Mercator m x cos(lat)
        m_px = max(MIN_M_PX / c, math.sqrt((x1 - x0) * (y1 - y0) / MAX_PX))
        w, h = round((x1 - x0) / m_px), round((y1 - y0) / m_px)
        img = Image.new("RGB", (w, h), "white")
        for i in range(0, w, TILE_PX):
            for j in range(0, h, TILE_PX):
                tw, th = min(TILE_PX, w - i), min(TILE_PX, h - j)
                part = _chart_image((x0 + i * m_px, y1 - (j + th) * m_px, x0 + (i + tw) * m_px, y1 - j * m_px), tw, th)
                if part is not None:
                    img.paste(part, (i, j))
        f = f"img/{k}.jpg"
        img.save(out / f, "JPEG", quality=80, optimize=True)
        it.update({"id": f"p{k}", "img": f, "box": [x0, y0, x1, y1], "w": w, "h": h, "m_px": round(m_px * c, 2)})
        log(f"{it['name']}: {w} x {h} px, {m_px * c:.1f} m per px")
        return it

    with ThreadPoolExecutor(max_workers=3) as ex:
        items = list(ex.map(one, enumerate(items)))
    (out / "passes.json").write_text(json.dumps(items), encoding="utf-8")
    shutil.copyfile(PAGE, out / "index.html")
    return out


def read_drawn(file: str | Path) -> dict[str, list[list[float]]]:
    """{pass name: points} from db_list's file (JSON lines {id, data}) or a plain {name: points}."""
    text = Path(file).read_text(encoding="utf-8").strip()
    try:
        d = json.loads(text)
        if isinstance(d, dict) and all(isinstance(v, list) for v in d.values()):
            return d
        rows = d if isinstance(d, list) else [d]
    except ValueError:
        rows = [json.loads(l) for l in text.splitlines() if l.strip().startswith("{")]
    out = {}
    for r in rows:
        v = r.get("data", r)
        if isinstance(v, dict) and v.get("name") and len(v.get("points") or []) >= 2:
            out[v["name"]] = [[float(a), float(b)] for a, b in v["points"]]
    return out


def _route_through(name: str, line: list, rec: dict, all_passes: dict) -> tuple[bool, str]:
    """The path finder from the stored line's first point to its last, with the drawn line in its place."""
    from . import depth, pathfinder as pf
    tmp = copy_with(all_passes, name, line)
    logs: list[str] = []
    try:
        with records_from("passes", tmp):                 # every tool reads the drawn line, the channels too
            depth._corridors = None
            a, b = rec["line"][0], rec["line"][-1]
            r = pf.find_route([pf.Point(*a, "A"), pf.Point(*b, "B")], check=False, log=logs.append)
    except Exception as ex:
        return False, f"no route ({ex})"
    finally:
        depth._corridors = None
        os.unlink(tmp)
    end = r.waypoints[-1]
    if not any(name in l and "stored line" in l for l in logs):
        return False, f"the route goes round ({r.path_nm:.2f} nm), not through the drawn line: an end is too far in"
    if distance_m(end.lat, end.lon, *b) > 80:
        return False, "the route cannot reach the stored line's far end"
    return True, f"route through it, {r.path_nm:.2f} nm"


def copy_with(all_passes: dict, name: str, line: list) -> str:
    d = json.loads(json.dumps(all_passes))
    for q in d["passes"]:
        if q["name"] == name:
            q["line"] = line
    fd, tmp = tempfile.mkstemp(suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(d, f)
    return tmp


def check(drawn: dict[str, list], depths: dict[str, float] | None = None, log=print) -> dict[str, dict]:
    """Each drawn line: its legs' depth check and the route test. {name: {ok, legs, route, least_grid_ft}}.
    depths: {name: ft} a line is to keep instead of the stored one (the skipper's choice: a straighter
    line over a shoaler patch); apply() then writes it as the pass's line_depth_ft."""
    from . import depth
    data = _passes()
    recs = {p["name"]: p for p in data["passes"]}
    res = {}
    keep_min = depth.min_depth_m
    try:
        for name, line in drawn.items():
            rec = recs.get(name)
            if rec is None:
                res[name] = {"ok": False, "why": "no such pass in passes.json"}
                continue
            shallow = "least_depth_ft" in rec
            buf = SHALLOW_BUFFER_M if shallow else BUFFER_M
            # the depth the line keeps: the one asked for; on a shallow pass its least depth; else the stored
            # line's depth, and where a leg fails there, the boat's pass depth (draft + pass margin)
            pass_ft = boat_mod.current().pass_depth_ft
            if (depths or {}).get(name):
                tries = [float(depths[name])]
            elif shallow:
                tries = [float(rec["least_depth_ft"])]
            else:
                tries = sorted({float(rec.get("line_depth_ft") or 20), pass_ft}, reverse=True)
                tries = [t for t in tries if t >= pass_ft] or [pass_ft]
            depth.clear_area()
            depth.prepare_area([tuple(p) for p in line], margin_nm=0.5)
            for keep_ft in tries:
                depth.min_depth_m = lambda k=keep_ft: k / FT_PER_M
                legs, grid, where = [], [], {}
                for k, (a, b) in enumerate(zip(line, line[1:])):
                    r = depth.check_leg(*a, *b, buffer_m=buf)
                    legs.append((k + 1, r.status, "; ".join(r.reasons)))
                    where[k + 1] = (list(r.grid_min_at) if r.grid_min_at and r.status != "PASS"
                                    else [round((a[0] + b[0]) / 2, 5), round((a[1] + b[1]) / 2, 5)])
                    if r.grid_min_ft_mllw is not None:
                        grid.append(r.grid_min_ft_mllw)
                if all(l[1] == "PASS" for l in legs):
                    break
            bad = [l for l in legs if l[1] != "PASS"]
            ok, route = (False, "not tried: a leg fails") if bad else _route_through(name, line, rec, data)
            res[name] = {"ok": ok and not bad, "legs": legs, "route": route, "keep_ft": keep_ft, "buffer_m": buf,
                         "depth_set": not shallow and keep_ft != float(rec.get("line_depth_ft") or 20),
                         "least_grid_ft": min(grid) if grid else None, "where": where,
                         "nm": round(sum(distance_m(*a, *b) for a, b in zip(line, line[1:])) / M_PER_NM, 2)}
            log(f"{name}: {len(line)} points, {res[name]['nm']} nm: "
                + ("OK, " + route if res[name]["ok"] else
                   "; ".join(f"leg {k} {s}: {w[:120]}" for k, s, w in bad) if bad else route))
    finally:
        depth.min_depth_m = keep_min
    return res


def exception_least(finds: list[dict], r: dict) -> float | None:
    """The shallowest depth (ft at chart datum) an exception's findings name, under the depth checked: the
    depth grid's minimum, a depth area crossed (one without a least depth: 0), a sounding, or a rock, wreck or
    obstruction near the line, as depth.check_leg and chs.leg_check word them; the safer value for the tide
    check at passing. None when none is named (land, a danger of unknown depth, a band)."""
    import re
    ft = r"(-?\d+(?:\.\d+)?) ft"
    worded = (rf"crosses (?:charted depths from|depth area) {ft}", rf"sounding {ft}", rf"grid(?: \(\w+\))? {ft}",
              rf"(?:rock|wreck|obstruction)[^;]*? {ft} within", rf"within \d+ m, depth {ft}")
    vals = [r["least_grid_ft"]] if r.get("least_grid_ft") is not None else []
    for f in finds:
        w = f.get("what") or ""
        vals += [float(x) for p in worded for x in re.findall(p, w)]
        if "crosses depth area ?" in w:
            vals.append(0.0)
    vals = [v for v in vals if v < r["keep_ft"]]
    return min(vals) if vals else None


def apply(drawn: dict[str, list], results: dict[str, dict], accept: list[str] | None = None, log=print) -> list[str]:
    """The lines that passed into .cache/passes.json, and those of `accept` (the skipper's exceptions)
    whatever the check found; returns their names. An exception keeps what was found in "line_exception"
    {accepted, findings: [{leg, what, at}], least_ft}: route.py warns with it whenever a plan takes the
    pass, and checks the tide at passing on least_ft where it is shallower."""
    data = _passes()
    done = []
    today = date.today().isoformat()
    for q in data["passes"]:
        r = results.get(q["name"])
        if not r or not (r["ok"] or q["name"] in (accept or [])):
            continue
        line = [[round(a, 5), round(b, 5)] for a, b in drawn[q["name"]]]
        q["line"] = line
        if r.get("depth_set"):
            q["line_depth_ft"] = r["keep_ft"]
        grid = f", least {r['least_grid_ft']:.1f} ft on the depth grid" if r.get("least_grid_ft") is not None else ""
        q.pop("line_exception", None)
        q.pop("margin_exempt", None)
        q["hand_drawn"] = True                     # drawn or corrected by the skipper
        if not r["ok"]:                            # the skipper's exception: what the check found goes with it
            bad = [(k, st, why) for k, st, why in r["legs"] if st != "PASS"]
            finds = [{"leg": k, "what": f"{st}: {why}", "at": r["where"][k]} for k, st, why in bad] or \
                    [{"leg": None, "what": r["route"], "at": None}]
            q["margin_exempt"] = True              # the margins waived, not the depth: route.py checks the tide on least_ft
            q["line_exception"] = {"accepted": today, "findings": finds, "least_ft": exception_least(finds, r)}
            q["line_source"] = (f"Drawn by hand in the pass line editor (tools/lineeditor.py, {today}), {len(line)} points, "
                                f"{r['nm']} nm, and accepted by the skipper as an exception: the check at {r['keep_ft']:g} ft, "
                                f"{r['buffer_m']} m from hazards, found: " + "; ".join(f['what'][:160] for f in finds) + ".")
            done.append(q["name"])
            continue
        q["line_source"] = (f"Drawn by hand in the pass line editor (tools/lineeditor.py, {today}): waypoints in the middle of "
                            f"the channel, {len(line)} points, {r['nm']} nm; every leg checked by tools/depth.py at "
                            f"{r['keep_ft']:g} ft, {r['buffer_m']} m from charted rocks, wrecks, obstructions and soundings: "
                            f"all PASS{grid}; the path finder routes through it.")
        done.append(q["name"])
    write_atomic(record_path("passes"), json.dumps(data, indent=1, ensure_ascii=False) + "\n")
    log(f"{len(done)} lines written to {record_path('passes')}")
    return done


def main() -> None:
    utf8_console()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="the editor page")
    b.add_argument("out")
    b.add_argument("--pass", dest="names", action="append")
    b.add_argument("--proposal")
    c = sub.add_parser("check", help="check drawn lines (and --apply them)")
    c.add_argument("file")
    c.add_argument("--apply", action="store_true")
    c.add_argument("--accept", action="append", default=[], metavar="NAME",
                   help="the skipper's exception: write this pass's drawn line on --apply even where the check fails")
    c.add_argument("--depth", action="append", default=[], metavar="NAME=FT",
                   help="the depth a pass's drawn line is to keep instead of the stored one (written on --apply)")
    a = ap.parse_args()
    if a.cmd == "build":
        prop = json.loads(Path(a.proposal).read_text(encoding="utf-8")) if a.proposal else None
        print(build(a.out, a.names, prop))
    else:
        drawn = read_drawn(a.file)
        depths = {k: float(v) for k, v in (x.rsplit("=", 1) for x in a.depth)}
        res = check(drawn, depths)
        if a.apply:
            apply(drawn, res, a.accept)


if __name__ == "__main__":
    main()
