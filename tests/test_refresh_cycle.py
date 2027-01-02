"""The refresh of kept data: nothing with an age limit may drop out of it unnoticed."""
import json
from datetime import UTC, datetime, timedelta

import pytest

from tools import common, refresh
from tools.common import FAMILIES, SOURCES

BY_HAND = {"marinas.json", "VHF.json"}      # with a reminder of their own: see the rule in words in FAMILIES
AGED = sorted(n for n, (days, _, _) in FAMILIES.items() if days and n not in BY_HAND)
IN_GIT = json.loads((common.CACHE_DIR / "fetch_cycle.json").read_text(encoding="utf-8"))


def entry(name):
    return IN_GIT.get(name) or IN_GIT.get("families", {}).get(name)


@pytest.mark.parametrize("name", AGED)
def test_what_has_an_age_limit_is_due_when_it_passes_and_something_fetches_it(monkeypatch, name):
    limit = FAMILIES[name][0]
    for age, due in ((limit - 1, False), (limit + 1, True)):
        t = (datetime.now(UTC) - timedelta(days=age)).isoformat(timespec="seconds")
        monkeypatch.setattr(common, "_cycle", {name: {"oldest": t, "newest": t}})
        assert refresh.due_families() == ([name] if due else [])
    assert FAMILIES[name][2] is not None or name in refresh._builders()


@pytest.mark.parametrize("name", AGED)
def test_its_fetch_time_and_source_are_in_git(name):
    """Without a fetch time it would never count as due on another computer."""
    assert entry(name) and entry(name)["oldest"] and SOURCES[name]
