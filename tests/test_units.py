"""The unit conversions (tools/units.py) against the definitions: the international foot is 0.3048 m, the nautical mile
1,852 m, a knot one nautical mile an hour (US National Institute of Standards and Technology, Special Publication 811, appendix B)."""
import io
import re
import tokenize

import numpy as np
import pytest

from tools import common, units

EXACT = [  # function, a number, what it is by definition
    (units.feet_from_metres, 0.3048, 1), (units.feet_from_metres, 5.4, 5.4 / 0.3048), (units.metres_from_feet, 17, 17 * 0.3048),
    (units.nm_from_metres, 1852, 1), (units.nm_from_metres, 926, 0.5), (units.metres_from_nm, 2.5, 4630),
    (units.knots_from_ms, 1, 3600 / 1852), (units.knots_from_ms, 10, 19.4384), (units.ms_from_knots, 25, 25 * 1852 / 3600),
]


@pytest.mark.parametrize("f, given, want", EXACT, ids=lambda v: getattr(v, "__name__", v))
def test_each_conversion_by_its_definition(f, given, want):
    assert f(given) == pytest.approx(want, rel=1e-5)
    assert f(-given) == -f(given) and f(0) == 0                  # a height below datum keeps its sign
    assert list(f(np.array([given, 0.0]))) == [f(given), 0]      # and a whole grid at once


@pytest.mark.parametrize("there, back", [(units.feet_from_metres, units.metres_from_feet), (units.nm_from_metres, units.metres_from_nm),
                                         (units.knots_from_ms, units.ms_from_knots)])
@pytest.mark.parametrize("x", [0.1, 5.4, 17, 65, 1852, 250_000])
def test_there_and_back_is_the_same(there, back, x):
    assert back(there(x)) == pytest.approx(x, rel=1e-12) and there(back(x)) == pytest.approx(x, rel=1e-12)


@pytest.mark.parametrize("value, unit, ft", [(3, "m", 9.84252), (3, "metres", 9.84252), (3, "M", 9.84252), (3, " m", 9.84252), (3, "ft", 3), (3, "feet", 3), (3, "'", 3)])
def test_a_figure_as_published(value, unit, ft):
    assert units.feet_as_published(value, unit) == pytest.approx(ft)


def test_no_tool_writes_a_conversion_out_itself():
    """Two copies of a factor, or a * for a /, is how a depth in metres comes to be read as feet."""
    factor = re.compile(r"^(3\.28\d*|0?\.3048|1_?852(\.0)?|1\.852|1\.94\d*|0?\.514\d*)$")
    found = []
    for path in sorted((common.PROJECT_DIR / "tools").glob("*.py")):
        if path.name != "units.py":
            found += [f"{path.name}:{t.start[0]}: {t.string}" for t in tokenize.generate_tokens(io.StringIO(path.read_text(encoding="utf-8")).readline)
                      if t.type == tokenize.NUMBER and factor.match(t.string)]
    assert found == []
