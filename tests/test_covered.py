"""The record of how much of the code the test cases run."""
from tools import covered


def report(**percents):
    return {"totals": {"percent_covered": 30.04},
            "files": {f"tools\\{n}.py": {"summary": {"percent_covered": p, "num_statements": 0 if n == "empty" else 10}} for n, p in percents.items()}}


def test_figures_by_file():
    assert covered.figures(report(depth=44.44, chs=50, empty=100)) == {"total": 30.0, "files": {"chs": 50, "depth": 44.4}}


def test_a_drop_is_told():
    before = {"total": 32.0, "files": {"depth": 50.0, "chs": 50.0, "gone": 9.0}}
    now = {"total": 30.0, "files": {"depth": 44.0, "chs": 49.5, "new": 0.0}}
    assert covered.drops(before, now) == ["in all 32 -> 30 %", "depth 50 -> 44 %"]
    assert covered.drops(None, now) == covered.drops(now, before | {"files": now["files"]}) == []


def test_one_record_a_day():
    r = covered.kept_with([{"date": "a", "total": 1}, {"date": "b", "total": 2}], {"total": 3}, "b")
    assert r == [{"date": "a", "total": 1}, {"date": "b", "total": 3}]
    assert len(covered.kept_with([{"date": str(i)} for i in range(80)], {}, "x")) == covered.KEEP


def test_lines_in_words():
    assert covered.ranges([3, 4, 5, 9, 11, 12]) == "3-5, 9, 11-12" and covered.ranges([]) == ""
