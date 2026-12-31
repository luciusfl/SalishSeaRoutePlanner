"""When kept chart data is fetched again: NOAA's catalogue, ENC Direct's counts, a hazard list of an older planner."""
import gzip
import json
import time

import pytest

from tools import common, depth, encupdates


@pytest.fixture
def counts(monkeypatch):
    """counts(old, new): the state after a check in which ENC Direct served `new`, `old` being kept."""
    def run(old, new):
        monkeypatch.setattr(common, "PLAN", False)
        monkeypatch.setattr(encupdates, "_state", None)
        monkeypatch.setattr(encupdates, "_checked", False)
        monkeypatch.setattr(encupdates, "_load", lambda: {"counts": old, "cells": [["US5", 0, 0, 0, 1, 1]], "catalog_checked": time.time()})
        monkeypatch.setattr(encupdates, "_save", lambda st: None)
        monkeypatch.setattr(encupdates, "_counts", lambda: new)
        return encupdates.check(log=lambda m: None)
    return run


def test_a_changed_count_makes_the_kept_answers_due(counts):
    assert "reloaded" in counts({"enc_harbour|rock": 5}, {"enc_harbour|rock": 6})
    assert "reloaded" in counts({"enc_harbour|rock": 5}, {})
    assert "reloaded" not in counts({"enc_harbour|rock": 5}, {"enc_harbour|rock": 5})


def test_a_layer_the_planner_reads_only_now_is_no_change_of_the_charts(counts):
    st = counts({"enc_harbour|rock": 5}, {"enc_harbour|rock": 5, "enc_harbour|obstruction_line": 353})
    assert "reloaded" not in st and st["counts"]["enc_harbour|obstruction_line"] == 353


@pytest.fixture
def hazard_file(monkeypatch, tmp_path):
    """hazard_file(layers): the kept hazard list; what is built instead has the lines."""
    f = tmp_path / "hazards.json.gz"
    def layers(*names):
        return {"layers": {n: [{"attributes": {}, "geometry": {"x": -122.4, "y": 47.6}}] for n in names}}
    built = []
    def build():
        built.append(1)
        return layers("enc_harbour|rock", "enc_harbour|obstruction_line")
    def use(plan, *names):
        with gzip.open(f, "wt", encoding="utf-8") as z:
            json.dump(layers(*names), z)
        monkeypatch.setattr(depth, "HAZARD_FILE", f)
        monkeypatch.setattr(depth, "_hazards", None)
        monkeypatch.setattr(depth, "build_hazards", build)
        monkeypatch.setattr(encupdates, "due_since", lambda *a, **k: None)
        monkeypatch.setattr(common, "PLAN", plan)
        wanted = []
        monkeypatch.setattr(common, "want_refresh", lambda *a: wanted.append(a))
        monkeypatch.setattr(common, "used_due", lambda *a: None)
        depth.hazard_layers()
        return bool(built), wanted, depth.hazards_whole()
    return use


def test_a_hazard_list_without_the_lines_is_fetched_again_but_not_in_a_plan(hazard_file):
    assert hazard_file(True, "enc_harbour|rock") == (False, [("hazards", "us")], False)
    assert hazard_file(False, "enc_harbour|rock") == (True, [], True)


def test_a_whole_hazard_list_is_kept(hazard_file):
    assert hazard_file(False, "enc_harbour|rock", "enc_harbour|obstruction_line") == (False, [], True)
