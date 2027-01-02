"""How much work is done, counted, not timed: the same on a fast and a slow or busy computer. A plan that asks
a server again, reads a file twice or searches the whole sea is slow, though its answer is right. Times
themselves are compared by tools/profiles.py on the sample plans."""
import heapq
import threading
import time
from collections import Counter

import numpy as np
import pytest

from tools import chs, common, depth, encupdates
from tools import pathfinder as pf
from tools.units import metres_from_feet


# ---------------------------------------------------------------- the path finder's chart tiles

@pytest.fixture
def tiles(monkeypatch, tmp_path):
    """Counts of tiles painted; open water everywhere, kept in a folder of their own."""
    painted = Counter()

    def paint(g, *a):
        painted[(g.r0 // pf.TILE, g.c0 // pf.TILE)] += 1
        d = pf._no_depths(g)
        d["base"][:] = pf.WATER
        return {**d, "haz": np.full(d["base"].shape, pf.NO_LIMIT, dtype=np.int16), "n": 0}
    monkeypatch.setattr(pf, "GRID_CACHE", tmp_path)
    monkeypatch.setattr(pf, "chart_depths", paint)
    monkeypatch.setattr(pf, "_channel_hazards", lambda *a: None)
    monkeypatch.setattr(encupdates, "due_since", lambda *a, **k: None)
    monkeypatch.setattr(depth, "hazards_whole", lambda: True)
    monkeypatch.setattr(common, "PLAN", False)
    return painted


def test_water_planned_before_is_not_painted_again(tiles):
    corner = pf.Grid(3 * pf.TILE - 20, 4 * pf.TILE - 20, 40, 40)          # over four tiles
    first = pf.window_depths(corner, log=lambda m: None)
    assert (first["base"] == pf.WATER).all() and tiles == {(2, 3): 1, (2, 4): 1, (3, 3): 1, (3, 4): 1}
    pf.window_depths(corner, log=lambda m: None)
    pf.window_depths(pf.Grid(3 * pf.TILE + 100, 4 * pf.TILE + 100, 40, 40), log=lambda m: None)
    assert sum(tiles.values()) == 4


def test_another_boat_paints_nothing_again(tiles):
    g = pf.Grid(3 * pf.TILE, 4 * pf.TILE, 40, 40)
    for feet in (9, 17, 25):
        pf.window(g, metres_from_feet(feet), metres_from_feet(feet - 5), log=lambda m: None)
    assert sum(tiles.values()) == 1


def test_many_points_in_one_tile_read_it_once(tiles, monkeypatch):
    reads, tile = Counter(), pf.tile
    monkeypatch.setattr(pf, "tile", lambda i, j, *a, **k: (reads.update([(i, j)]), tile(i, j, *a, **k))[1])
    pf.charted_depths_ft([(47.60 + k / 1000, -122.45) for k in range(50)])
    assert set(reads.values()) == {1}


# ---------------------------------------------------------------- the search

@pytest.fixture
def looked_at(monkeypatch):
    """looked_at(blocked, start, goal): the number of cells the search takes up."""
    def run(blocked, start, goal):
        n, pop = [0], heapq.heappop

        def counted(heap):
            n[0] += 1
            return pop(heap)
        with monkeypatch.context() as m:
            m.setattr(pf.heapq, "heappop", counted)
            path = pf.astar(pf.clearance(blocked), np.zeros(blocked.shape, dtype=bool), start, goal)
        assert path[0] == start and path[-1] == goal
        return n[0], len(path)
    return run


@pytest.mark.parametrize("goal", [(20, 380), (380, 380), (380, 150)])
def test_open_water_is_crossed_without_searching_it(looked_at, goal):
    n, cells = looked_at(np.zeros((400, 400), dtype=bool), (20, 20), goal)
    assert n <= 2 * cells


def test_a_wall_across_is_searched_but_no_cell_over_and_over(looked_at):
    wall = np.zeros((200, 200), dtype=bool)
    wall[100, :190] = True
    n, _ = looked_at(wall, (20, 20), (180, 20))
    assert n <= 1.5 * wall.size


# ---------------------------------------------------------------- the Canadian charts

def test_a_canadian_tile_is_read_once_whoever_asks(monkeypatch):
    asked = Counter()
    monkeypatch.setattr(chs, "_tile_depth", {})
    monkeypatch.setattr(chs, "_tile_answer_times", lambda k: None)
    monkeypatch.setattr(chs, "tile_objects", lambda i, j, layer: (asked.update([(i, j, layer)]), time.sleep(0.02), [])[2])
    box = (48.99, -123.51, 49.01, -123.49)
    many = [threading.Thread(target=chs.depth_objects, args=box) for _ in range(6)]        # legs are checked side by side
    [t.start() for t in many]
    [t.join() for t in many]
    chs.depth_objects(*box)
    assert asked and set(asked.values()) == {1}
