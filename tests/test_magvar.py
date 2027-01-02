"""Magnetic variation: the grid kept for each year, when old ones go, and a heading."""
from datetime import datetime

import pytest

from tools import common, magvar
from tools.common import UTC


@pytest.fixture
def kept(monkeypatch, tmp_path):
    """A kept-data folder with the grids of 2026 and 2027, as in git on New Year."""
    monkeypatch.setattr(magvar, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(magvar, "_grids", {})
    monkeypatch.setattr(magvar, "now_utc", lambda: datetime(2027, 1, 1, 20, tzinfo=UTC))
    monkeypatch.setattr(common, "record_fetch", lambda *a, **k: None)
    monkeypatch.setattr(common, "forget_fetch", lambda f: None)
    magvar.build(2027)
    (tmp_path / "magvar" / "magnetic_variation_2026.json").write_text((tmp_path / "magvar" / "magnetic_variation_2027.json").read_text())
    return lambda: sorted(f.name for f in (tmp_path / "magvar").iterdir())


def test_a_plan_deletes_no_year(kept):
    for year in (2026, 2027, 2028):
        magvar.variation(47.6, -122.4, datetime(year, 6, 1, tzinfo=UTC))
    assert kept() == ["magnetic_variation_2026.json", "magnetic_variation_2027.json", "magnetic_variation_2028.json"]


def test_a_year_gone_by_is_worked_out_but_not_kept(kept):
    """The self-check plans days of December 2026, and brought its file back after it was removed from git."""
    magvar.drop_old_years()
    old, now = (magvar.variation(47.6, -122.4, datetime(y, 7, 1, tzinfo=UTC)) for y in (2026, 2027))
    assert kept() == ["magnetic_variation_2027.json"]
    assert old == pytest.approx(magvar._wmm(47.6, -122.4, 2026.5), abs=0.02) and old != now


def test_years_gone_by_go_before_a_commit(kept):
    assert magvar.drop_old_years() == ["magnetic_variation_2026.json"] and kept() == ["magnetic_variation_2027.json"]
    assert magvar.drop_old_years() == []


def test_the_grid_gives_what_the_model_gives(kept):
    """Between the grid's points and at its edges, in the middle of the year it is made for."""
    for at in ((47.68, -122.41), (48.55, -123.02), (49.97, -124.76), (46.5, -126.5), (50.5, -121.5)):
        assert magvar.variation(*at, datetime(2027, 7, 1, tzinfo=UTC)) == pytest.approx(magvar._wmm(*at, 2027.5), abs=0.02)


def test_a_magnetic_heading(monkeypatch):
    """East variation is taken off: true 150 is magnetic 135 with 15 E; and round through north."""
    monkeypatch.setattr(magvar, "variation", lambda *a: 15.0)
    assert magvar.magnetic(150, 47.6, -122.4) == 135 and magvar.magnetic(5, 47.6, -122.4) == 350
