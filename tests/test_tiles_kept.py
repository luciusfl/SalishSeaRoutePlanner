"""The path finder's chart tiles on disk: used, painted again or left out of the store as their charts and servers allow;
the pass channels painted closer to the rocks; NOAA's hazards fetched for the whole region."""
import os
import time
from collections import Counter

import numpy as np
import pytest

from tools import anchorages, chs, common, depth, encupdates
from tools import pathfinder as pf
from tools.units import metres_from_feet

quiet = lambda m: None


@pytest.fixture
def store(monkeypatch, tmp_path):
    """store.tile(): tile 3,5 as a plan or the background reads it, `value` being what a painting now would give."""
    class Store:
        value, down, partial, canadian, stale, due = 1, False, None, False, False, None
        painted = 0
        warned, wanted = [], []

        def tile(self):
            return int(pf.tile(3, 5, pf.CELL_M, log=quiet)["base"][0, 0])

        def age(self, days):
            (f,) = tmp_path.glob("*.npz")
            os.utime(f, (time.time() - days * 86400,) * 2)
    s = Store()
    s.warned, s.wanted = [], []

    def paint(g):
        if s.down:
            raise RuntimeError("down")
        s.painted += 1
        g.partial, g.canadian = s.partial, s.canadian
        if s.stale:
            common.STALE_USED += 1
        return {k: np.full((2, 2), s.value, dtype=np.int16) for k in pf.DEPTH_KEYS}
    monkeypatch.setattr(pf, "GRID_CACHE", tmp_path)
    monkeypatch.setattr(pf, "_tile_pruned", True)
    monkeypatch.setattr(pf, "chart_depths", paint)
    monkeypatch.setattr(depth, "hazards_whole", lambda: True)
    monkeypatch.setattr(encupdates, "due_since", lambda *a, **k: s.due)
    monkeypatch.setattr(common, "PLAN", False)
    monkeypatch.setattr(common, "STALE_USED", 0)
    monkeypatch.setattr(common, "stale_used", lambda what, *a: s.warned.append(what))
    monkeypatch.setattr(common, "used_due", lambda what, *a: s.warned.append(what))
    monkeypatch.setattr(common, "want_refresh", lambda *a: s.wanted.append(a))
    return s


def test_a_changed_chart_is_painted_again_or_in_a_plan_used_with_a_word(store, monkeypatch):
    assert store.tile() == 1 and store.tile() == 1 and store.painted == 1
    store.value, store.due = 2, time.time() - 3600
    monkeypatch.setattr(common, "PLAN", True)
    assert store.tile() == 1 and store.wanted == [("tile", "3,5,75")] and store.warned
    monkeypatch.setattr(common, "PLAN", False)
    assert store.tile() == 2


def test_with_the_chart_server_down_the_tile_painted_before_is_used(store):
    store.tile()
    store.down, store.due = True, time.time() - 3600
    assert store.tile() == 1 and len(store.warned) == 1


def test_with_the_chart_server_down_and_no_tile_there_is_no_open_water(store):
    store.down = True
    with pytest.raises(RuntimeError):
        store.tile()


@pytest.mark.parametrize("why", ["partial", "stale"])
def test_a_tile_painted_from_half_the_charts_is_not_kept(store, why):
    setattr(store, why, "Canadian charts not available" if why == "partial" else True)
    assert store.tile() == 1 and pf.tile_due(3, 5)
    setattr(store, why, None)
    store.value = 2
    assert store.tile() == 2 and not pf.tile_due(3, 5)


def test_a_tile_with_canadian_water_is_painted_again_after_30_days(store):
    store.canadian = True
    store.tile(), store.age(29)
    assert not pf.tile_due(3, 5)
    store.age(31)
    assert pf.tile_due(3, 5)
    store.canadian = False
    store.tile(), store.age(31)
    assert not pf.tile_due(3, 5)


def test_a_broken_file_is_painted_again(store, monkeypatch, tmp_path):
    store.tile()
    (f,) = tmp_path.glob("*.npz")
    f.write_bytes(b"not a tile")
    monkeypatch.setattr(common, "PLAN", True)
    store.value = 2
    assert store.tile() == 2 and store.tile() == 2 and store.painted == 2


def test_tiles_long_unused_or_of_an_older_layout_are_deleted_but_not_in_a_plan(store, monkeypatch, tmp_path):
    old = tmp_path / f"v{pf.GRID_VERSION - 1}_75m_100h_1_1.npz"
    for plan in (True, False):
        old.write_bytes(b"x")
        monkeypatch.setattr(pf, "_tile_pruned", False)
        monkeypatch.setattr(common, "PLAN", plan)
        store.tile()
        assert old.exists() == plan


def test_building_paints_what_is_due_and_names_what_could_not_be_kept(store, monkeypatch):
    monkeypatch.setattr(pf, "all_tiles", lambda cell: [(3, 5), (3, 6)])
    assert pf.build_tiles(log=quiet) == (2, 0, []) and pf.build_tiles(log=quiet) == (0, 2, [])
    store.due, store.partial = time.time(), "Canadian charts not available"
    assert pf.build_tiles(log=quiet) == (0, 0, ["3,5", "3,6"])


def test_the_tiles_painted_ahead_reach_desolation_sound():
    ahead = pf.all_tiles()
    for la, lo in ((47.1, -122.7), (50.1, -124.7), (48.4, -124.6)):
        assert tuple(x // pf.TILE for x in pf.Grid(0, 0, 1, 1).cell(la, lo)) in ahead
    assert (0, 0) not in ahead
    with pytest.raises(LookupError):
        pf.Grid.around(40.0, -122.5, 40.1, -122.4)


# ---------------------------------------------------------------- the channel of a pass

@pytest.fixture
def channel(monkeypatch, tmp_path):
    """A pass line of 2 km toward the east through a window of 60 x 60 cells whose tiles are closed by a rock at 100 m
    everywhere; channel.free: whether the channel's own painting at 50 m finds the Canadian rocks."""
    class Channel:
        whole, painted = True, 0
    g = pf.Grid.around(47.60, -122.50, 47.64, -122.44)
    line = [g.latlon(30, 15), g.latlon(30, 42)]
    k = 300 / common.M_PER_DEG_LAT
    monkeypatch.setattr(pf, "GRID_CACHE", tmp_path)
    monkeypatch.setattr(depth, "pass_corridors", lambda: [("Narrows", line, (line[0][0] - k, line[0][1] - 1.5 * k, line[0][0] + k, line[1][1] + 1.5 * k)),
                                                          ("Far away", line, (30.0, -100.0, 30.1, -99.9)), ("Elsewhere", line, (48.5, -123.0, 48.6, -122.9))])

    def hazards(sub, hm):
        assert hm == depth.PASS_BUFFER_M
        Channel.painted += 1
        return np.full((sub.nrow, sub.ncol), pf.NO_LIMIT, dtype=np.int16), Channel.whole
    monkeypatch.setattr(pf, "channel_hazards", hazards)

    def look():
        out = {"haz": np.full((g.nrow, g.ncol), 100, dtype=np.int16), "band": np.zeros((g.nrow, g.ncol), dtype=np.int16),
               "shoal": np.full((g.nrow, g.ncol), 450, dtype=np.int16), "base": np.full((g.nrow, g.ncol), pf.WATER, dtype=np.uint8)}
        pf._channel_hazards(g, out, quiet)
        return out
    Channel.look, Channel.grid, Channel.line = staticmethod(look), g, line
    return Channel


def test_only_within_300_m_of_the_line_the_rocks_reach_50_m(channel):
    out = channel.look()
    free = out["haz"] == pf.NO_LIMIT
    assert (free == out["channel"]).all() and free[30, 15:43].all()
    for r, c in np.ndindex(free.shape):
        assert free[r, c] == (common.off_line_m(*channel.grid.latlon(r, c), channel.line) <= 300) or \
            abs(common.off_line_m(*channel.grid.latlon(r, c), channel.line) - 300) < 2
    channel.look()
    assert channel.painted == 1                                   # kept
    r, c = channel.grid.r0 // pf.TILE, channel.grid.c0 // pf.TILE  # a tile under it painted again: the channel too
    f = pf._tile_file(r, c, pf.CELL_M)
    f.write_bytes(b"")
    os.utime(f, (time.time() + 60,) * 2)
    channel.look()
    assert channel.painted == 2


def test_without_the_canadian_rocks_the_channel_keeps_100_m(channel):
    channel.whole = False
    out = channel.look()
    assert "channel" not in out and (out["haz"] == 100).all()
    channel.whole = True
    assert "channel" in channel.look()                            # nothing half read was kept


def test_the_boats_pass_depth_holds_in_the_channel_only(channel, monkeypatch):
    """Water charted 4 m to 4.5 m (13 to 15 ft): closed at 17 ft, open for a boat that needs 12 ft in a pass."""
    monkeypatch.setattr(pf, "window_depths", lambda g, log: {k: (np.full(v.shape, 400, dtype=np.int16) if k == "band" else np.full(v.shape, pf.NO_LIMIT, dtype=np.int16) if k == "haz" else v)
                                                             for k, v in channel.look().items()})
    in_pass = channel.look()["channel"]
    cls, _ = pf.window(channel.grid, metres_from_feet(17), metres_from_feet(12), quiet)
    assert (cls[in_pass] == pf.OPEN).all() and (cls[~in_pass] == pf.SHOAL).all()
    cls, _ = pf.window(channel.grid, metres_from_feet(12), metres_from_feet(17), quiet)        # never stricter than open water
    assert (cls == pf.OPEN).all()


@pytest.mark.parametrize("down", [False, True])
def test_the_rocks_of_both_countries_in_a_channel(monkeypatch, down):
    g = pf.Grid.around(48.70, -123.30, 48.72, -123.27)
    (a, b), (c, d) = g.latlon(5, 5), g.latlon(20, 20)
    monkeypatch.setattr(depth, "hazards_in", lambda box, keys: {("enc_harbour", "rock"): [{"attributes": {"VALSOU": None}, "geometry": {"x": b, "y": a}}]} if "rock" in keys else {})

    def objects(*box):
        if down:
            raise RuntimeError("down")
        return [], [{"x": d, "y": c, "depth": 1.0}]
    monkeypatch.setattr(chs, "depth_objects", objects)
    haz, whole = pf.channel_hazards(g, 50)
    assert haz[5, 7] == pf.NO_LIMIT and pf.channel_hazards(g, 160)[0][5, 7] == pf.ALWAYS           # 150 m off
    assert (haz[5, 5], whole) == (pf.ALWAYS, not down) and (haz[20, 20] != pf.NO_LIMIT) == (not down)


# ---------------------------------------------------------------- the hazards as the charts give them

def test_the_charts_areas_of_every_scale_are_asked(monkeypatch):
    asked = Counter()
    monkeypatch.setattr(anchorages, "_enc_query", lambda svc, layer, *a: (asked.update([(svc, layer)]), [layer])[1])
    got = pf.noaa_polygons(pf.Grid.around(47.6, -122.5, 47.7, -122.4))
    assert set(got) == set(asked) and len(got) == 16 and got[("enc_harbour", "Land_Area")] == ["Land_Area"]


@pytest.fixture
def hazard_list(monkeypatch, tmp_path):
    def feats(svc, lid, fields, box):
        asked[(svc, lid)] = fields
        g = {"rings": [[[-122.4, 47.5], [-122.4, 47.6], [-122.3, 47.6], [-122.4, 47.5]]]} if lid == 2 else {"x": -122.45, "y": 47.65}
        return [{"attributes": {"OBJECTID": 1, "Z": 3.0, "OBJNAM": None}, "geometry": g}] if svc == "enc_harbour" else []
    asked = {}
    monkeypatch.setattr(depth, "HAZARD_FILE", tmp_path / "h.json.gz")
    monkeypatch.setattr(depth, "_hazards", None)
    monkeypatch.setattr(depth, "_layer_ids", lambda svc: {"sounding": 1, "wreck_area": 2, "obstruction_line": 3, "depth": 4})
    monkeypatch.setattr(depth, "stored_json", lambda *a, **k: {"fields": [{"name": n} for n in ("OBJECTID", "Z", "VALSOU", "OBJNAM")]})
    monkeypatch.setattr(depth, "_region_features", feats)
    monkeypatch.setattr(encupdates, "due_since", lambda *a, **k: None)
    monkeypatch.setattr(common, "PLAN", False)
    return asked


def test_the_regions_hazards_built_and_read_again(hazard_list, monkeypatch, capsys):
    first = depth.hazard_layers()
    assert depth.hazards_whole() and hazard_list[("enc_harbour", 1)] == "OBJECTID,Z" and hazard_list[("enc_harbour", 2)] == "OBJECTID,OBJNAM,VALSOU"
    assert ("enc_harbour", 4) not in hazard_list and first[("enc_harbour", "sounding")][0]["raw"]["attributes"] == {"OBJECTID": 1, "Z": 3.0}
    monkeypatch.setattr(depth, "_hazards", None)
    monkeypatch.setattr(depth, "build_hazards", lambda: pytest.fail("fetched again"))
    in_box = lambda *box: sorted(k for k, v in depth.hazards_in(box).items() if v)
    assert in_box(47.6, -122.5, 47.7, -122.42) == [("enc_harbour", "obstruction_line"), ("enc_harbour", "sounding")]
    assert in_box(47.55, -122.35, 47.58, -122.34) == [("enc_harbour", "wreck_area")] and in_box(48.0, -122.5, 48.1, -122.4) == []


def test_a_hazard_list_due_with_the_server_down(hazard_list, monkeypatch, capsys):
    told = []
    monkeypatch.setattr(common, "stale_used", lambda what, *a: told.append(what))
    depth.hazard_layers()
    down = lambda: (_ for _ in ()).throw(RuntimeError("down"))
    monkeypatch.setattr(depth, "_hazards", None)
    monkeypatch.setattr(depth, "build_hazards", down)
    monkeypatch.setattr(encupdates, "due_since", lambda *a, **k: time.time())
    assert depth.hazard_layers()[("enc_harbour", "sounding")] and len(told) == 1
    depth.HAZARD_FILE.unlink()
    monkeypatch.setattr(depth, "_hazards", None)
    with pytest.raises(RuntimeError):                             # never on without the rocks
        depth.hazard_layers()


def test_areas_lines_and_points_become_hazards(monkeypatch):
    ring = [[-122.4, 47.5], [-122.4, 47.6], [-122.3, 47.6], [-122.3, 47.5], [-122.4, 47.5]]
    f = lambda g, **a: [{"attributes": a, "geometry": g}]
    layers = {"wreck_area": f({"rings": [ring]}, VALSOU=2.0), "obstruction_line": f({"paths": [ring[:2]]}), "sounding": f({"x": 1, "y": 2}, Z=3.0) + f({"x": 1, "y": 2}, Z=None),
              "rock": f({"points": [[5, 6], [7, 8]]})}
    monkeypatch.setattr(depth, "hazards_in", lambda box, keys: {("enc_harbour", k): layers[k] for k in keys if k in layers})
    areas, points = pf._noaa_hazards(47, -123, 48, -122)
    assert [(g["type"], v) for g, v in areas] == [("Polygon", 200), ("LineString", pf.ALWAYS)]
    assert points == [(1, 2, 300), (5, 6, pf.ALWAYS), (7, 8, pf.ALWAYS)]
    canadian = [{"hazard_area": True, "depth": 2.0, "geometry": {"rings": [ring]}}, {"d1": 5, "geometry": {"rings": [ring]}}, {"hazard_area": True, "depth": None, "geometry": {"paths": [ring[:2]]}}]
    assert [(g["type"], v) for g, v in pf._chs_hazard_areas(canadian)] == [("Polygon", 200), ("LineString", pf.ALWAYS)]
