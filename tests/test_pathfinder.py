"""The path search stays in the water it was given."""
import math
import random

import numpy as np
import pytest

from tools import pathfinder as pf


def search(blocked, start, goal):
    dist = pf.clearance(blocked)
    band = np.zeros(blocked.shape, dtype=bool)
    return pf.astar(dist, band, start, goal), dist, band


def inside(a, b, cell):
    """How much of the straight leg a-b lies in the cell, in cell widths."""
    t0, t1 = 0.0, 1.0
    for k in (0, 1):
        d, low, high = b[k] - a[k], cell[k] - 0.5 - a[k], cell[k] + 0.5 - a[k]
        if d == 0:
            if not low < 0 < high:
                return 0.0
        else:
            x, y = sorted((low / d, high / d))
            t0, t1 = max(t0, x), min(t1, y)
    return max(0.0, t1 - t0) * math.dist(a, b)


def test_a_leg_is_measured_right():
    assert inside((0, 0), (0, 4), (0, 2)) == pytest.approx(1.0)
    assert inside((0, 0), (4, 4), (2, 2)) == pytest.approx(math.sqrt(2))
    assert inside((0, 0), (0, 4), (1, 2)) == 0.0


def test_through_the_only_gap():
    wall = np.zeros((40, 40), dtype=bool)
    wall[20, :] = True
    wall[20, 30:35] = False
    path, _, _ = search(wall, (5, 5), (35, 5))
    assert [c for r, c in path if r == 20] and all(30 <= c < 35 for r, c in path if r == 20)


def test_no_way_through_a_closed_wall():
    wall = np.zeros((40, 40), dtype=bool)
    wall[20, :] = True
    assert search(wall, (5, 5), (35, 5))[0] is None


def test_the_cells_of_a_leg_are_all_it_passes_through():
    """Against the length in every cell, measured: all with some of the leg in them, none it only touches at a corner."""
    rnd = random.Random(3)
    legs = [((0, 0), (0, 7)), ((0, 0), (7, 0)), ((3, 3), (3, 3)), ((0, 0), (6, 6)), ((6, 0), (0, 6)), ((0, 0), (1, 1)), ((0, 0), (1, 9))]
    legs += [((rnd.randrange(25), rnd.randrange(25)), (rnd.randrange(25), rnd.randrange(25))) for _ in range(300)]
    for a, b in legs:
        got = set(zip(*(x.tolist() for x in pf._line_cells(a, b))))
        want = {(r, c) for r in range(min(a[0], b[0]) - 1, max(a[0], b[0]) + 2) for c in range(min(a[1], b[1]) - 1, max(a[1], b[1]) + 2)
                if inside(a, b, (r, c)) > 1e-9} | {a, b}
        assert got == want, (a, b)


@pytest.mark.parametrize("seed", range(40))
def test_no_leg_crosses_a_shoal(seed):
    """Random shoals: neither the path nor the straight legs made from it enter one, not even a corner."""
    rnd = random.Random(seed)
    shoals = np.zeros((60, 60), dtype=bool)
    for _ in range(22):
        r, c, h, w = rnd.randrange(4, 52), rnd.randrange(4, 52), rnd.randrange(1, 9), rnd.randrange(1, 9)
        shoals[r:r + h, c:c + w] = True
    shoals[:4, :4] = shoals[-4:, -4:] = False
    path, dist, band = search(shoals, (1, 1), (58, 58))
    if path is None:
        pytest.skip("no way through these shoals")
    assert path[0] == (1, 1) and path[-1] == (58, 58)
    assert not any(shoals[p] for p in path)
    corners = [path[i] for i in pf.straighten(path, dist, band)]
    assert corners[0] == path[0] and corners[-1] == path[-1]
    cut = [inside(a, b, tuple(cell)) for a, b in zip(corners, corners[1:]) for cell in np.argwhere(shoals)]
    assert max(cut) < 1e-9
