"""Warnings of the wind: two forecasts that differ, wind against current, fast changes, a change of model."""
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS

import pytest

from tools import crosscheck as x

T0 = datetime(2027, 1, 15, 17, tzinfo=UTC)          # 09:00 PST
US, CANADA = (47.9, -122.45), (48.95, -123.55)


def step(k=0, tws=10.0, twd=180.0, gust=None, model="HRRR", cur=None, set_=0.0, at=US, minutes=60, nm=0.4, north=0.0):
    return NS(t=T0 + timedelta(minutes=minutes * k), lat=at[0] + north * k, lon=at[1], tws=tws, twd=twd, gust=gust, wind_model=model,
              cur_speed=cur, cur_set=set_, dist_nm=nm)


def legs(steps):
    return [NS(a=NS(name="Point A"), b=NS(name="Point B"), steps=steps)]


@pytest.fixture(autouse=True)
def nws(monkeypatch):
    """nws[...]: what the NWS point forecast gives for every position, {hour: (kn, gust, from, waves)}."""
    given = {}
    monkeypatch.setattr(x, "nws_point", lambda la, lo: given)
    monkeypatch.setattr(x, "_nws", {(US[0], US[1]): given})
    monkeypatch.setattr(x.NWS, "start", lambda: None, raising=False)
    monkeypatch.setattr(x.NWS, "gave_up", lambda: False, raising=False)
    monkeypatch.setattr(x, "datetime", type("D", (datetime,), {"now": classmethod(lambda c, tz=None: T0 - timedelta(hours=20))}))
    return given


def run(steps, power=False):
    return x.run(NS(power=power), legs(steps))


# ================================================================ the model against the NWS

@pytest.mark.parametrize("model, other, said", [
    ((10, 180), (16, 180), False),     # 6 kn apart, 37 % of 16
    ((9, 180), (15, 180), True),       # 6 kn and 40 %
    ((9, 180), (14.9, 180), False),
    ((20, 180), (30, 180), False),     # 10 kn, but a third
    ((18, 180), (30, 180), True),
    ((30, 180), (18, 180), True),      # either way round
    ((12, 180), (12, 240), True),      # 60° apart, both 10 kn
    ((12, 180), (12, 239), False),
    ((12, 350), (12, 30), False),      # 40° across north
    ((9.9, 180), (12, 300), False),    # too light to matter where from
])
def test_when_two_forecasts_differ(nws, model, other, said):
    nws[T0] = (other[0], None, other[1], None)
    warns, notes = run([step(tws=model[0], twd=model[1])])
    assert (len(warns) == 1) == said and not notes


def test_what_is_said_where_they_differ(nws):
    nws.update({T0 + timedelta(hours=k): (20 + k, 30, 180, 3) for k in range(3)})
    nws[T0 + timedelta(hours=3)] = (10, None, 180, 1)
    [w], _ = run([step(k, tws=10, gust=15) for k in range(4)])
    assert w == ("Wind forecasts differ on Point A → Point B (09:00–11:59): HRRR 10 kn from S, gusts 15; "
                 "NWS point forecast 20–22 kn from S, gusts 30, waves 3 ft. The ETA uses HRRR; plan for either.")


def test_hours_the_nws_does_not_have(nws, monkeypatch):
    _, [n] = run([step(k) for k in range(3)])
    assert n.startswith("NWS point forecast not available for the passage")
    monkeypatch.setattr(x.NWS, "gave_up", lambda: True, raising=False)
    _, [n] = run([step(k) for k in range(3)])
    assert "did not answer in time" in n


def test_canadian_waters_are_not_asked_of_the_nws(nws):
    assert run([step(k, at=CANADA) for k in range(3)]) == ([], [])


XML = b"""<dwml><data><time-layout>
<start-valid-time>2027-01-15T09:00:00-08:00</start-valid-time><start-valid-time>2027-01-15T10:00:00-08:00</start-valid-time>
<start-valid-time>2027-01-15T11:00:00-08:00</start-valid-time></time-layout><parameters>
<wind-speed type="sustained"><value>12</value><value/><value>14</value></wind-speed>
<wind-speed type="gust"><value/><value>20</value><value>25</value></wind-speed>
<direction><value>190</value><value>200</value><value>210</value></direction>
<water-state><waves type="significant"><value>2</value></waves></water-state></parameters></data></dwml>"""


def test_the_nws_answer_is_read_by_the_hour(monkeypatch):
    monkeypatch.undo()
    monkeypatch.setattr(x, "_nws", {})
    monkeypatch.setattr(x.NWS, "available", lambda: True, raising=False)
    monkeypatch.setattr(x, "forecast_bytes", lambda *a, **k: XML)
    assert x._is_dwml(XML) and not x._is_dwml(b"<html><body>Busy</body></html>") and not x._is_dwml(b"no xml <")
    got = x.nws_point(47.9, -122.45)
    assert got == {T0: (12, None, 190, 2), T0 + timedelta(hours=2): (14, 25, 210, None)}      # no speed at 10:00: no hour


@pytest.mark.parametrize("fails, hours, said", [
    (1, 0, "did not answer in time: "), (3, 0, "did not answer in time: "), (0, 0, "not available for the passage (US waters only"),
    (1, 1, "did not answer in time for 1 of 2 hours of the passage: "), (0, 1, "not available for 1 of 2 hours of the passage (US waters only")])
def test_a_failed_server_is_not_a_forecast_that_does_not_reach_so_far(monkeypatch, fails, hours, said):
    """One empty answer, for a passage tomorrow in US waters, was told as beyond the forecast's reach."""
    monkeypatch.undo()
    monkeypatch.setattr(x, "_nws", {})
    monkeypatch.setattr(x.NWS, "fails", fails, raising=False)
    monkeypatch.setattr(x, "nws_point", lambda la, lo: {T0: (10, None, 180, None)} if hours and la == US[0] else {})
    leg, = legs([step(0), step(1, north=0.5)])
    warns, [note] = x.wind_vs_nws([leg], {id(s): leg for s in leg.steps})
    assert not warns and note.startswith("NWS point forecast " + said)


def test_a_failing_nws_is_not_kept_as_an_answer(monkeypatch):
    monkeypatch.undo()
    failed = []
    monkeypatch.setattr(x, "_nws", {})
    monkeypatch.setattr(x.NWS, "available", lambda: True, raising=False)
    monkeypatch.setattr(x.NWS, "failed", lambda: failed.append(1), raising=False)
    monkeypatch.setattr(x, "forecast_bytes", lambda *a, **k: (_ for _ in ()).throw(OSError("down")))
    assert x.nws_point(47.9, -122.45) == {} and failed and not x._nws


# ================================================================ wind against current

@pytest.mark.parametrize("tws, twd, cur, set_, said", [
    (15, 180, 1.5, 180, "warning"),         # from the south onto a current setting south
    (14.9, 180, 1.5, 180, "note"),
    (15, 180, 1.4, 180, "note"),
    (10, 180, 1.0, 180, "note"),
    (9.9, 180, 3.0, 180, None),
    (30, 180, 0.9, 180, None),
    (25, 180, 3.0, 0, None),                # from the south with a current setting north: the same way
    (25, 180, 3.0, 121, "warning"),         # 121° between where the wind goes and where the current goes
    (25, 180, 3.0, 120, None),
    (25, 10, 3.0, 330, "warning"),          # across north: the wind goes to 190, the current to 330
])
def test_when_wind_runs_against_the_current(tws, twd, cur, set_, said):
    warns, notes = x.wind_against_current(*(lambda l: (l, {id(s): l[0] for s in l[0].steps}))(legs([step(k, tws, twd, cur=cur, set_=set_, minutes=5) for k in range(3)])))
    assert (len(warns), len(notes)) == {"warning": (1, 0), "note": (0, 1), None: (0, 0)}[said]
    assert len(x.STEEP) == len(warns)


def test_a_short_stretch_is_not_said():
    assert run([step(k, 20, 180, cur=2, set_=180, minutes=5, nm=0.14) for k in range(2)])[0] == []
    assert len(run([step(k, 20, 180, cur=2, set_=180, minutes=5, nm=0.16) for k in range(2)])[0]) == 1


def test_the_stronger_forecast_decides(nws):
    """The model has 8 kn, the NWS 20: the sea is warned of, and by whose forecast."""
    nws[T0] = (20, 25, 180, None)
    warns, _ = x.wind_against_current(*(lambda l: (l, {id(s): l[0] for s in l[0].steps}))(legs([step(k, 8, 180, cur=2, set_=180, minutes=5) for k in range(3)])))
    assert len(warns) == 1 and "20 kn from S (NWS point forecast) (HRRR, which the ETA uses, has 8 kn) over 2.0 kn toward S" in warns[0]


@pytest.mark.parametrize("model, other, named", [(16, 22, "22 kn from S (NWS point forecast)"), (22, 16, "22 kn from S (HRRR)")])
def test_of_two_strong_forecasts_the_stronger_is_named(nws, model, other, named):
    nws[T0] = (other, None, 180, None)
    l = legs([step(k, model, 180, cur=2, set_=180, minutes=5) for k in range(3)])
    assert named in x.wind_against_current(l, {id(s): l[0] for s in l[0].steps})[0][0]


def test_a_choppy_stretch_joins_the_warning():
    """One sentence in the warning, not a note beside it; a stronger current there is named."""
    steps = [step(k, 20, 180, cur=2, set_=180, minutes=10) for k in range(3)] + [step(k, 20, 180, minutes=10) for k in range(3, 6)] \
        + [step(k, 12, 180, cur=2.6, set_=180, minutes=10) for k in range(6, 9)]
    warns, notes = run(steps)
    assert len(warns) == 1 and not [n for n in notes if "current" in n]
    assert warns[0].endswith("Choppy for the current also 10:00–10:20 (current up to 2.6 kn).".replace("for", "against"))


def test_no_current_no_warning():
    assert run([step(k, 30, 180, minutes=5) for k in range(3)])[0] == []


# ================================================================ fast changes, change of model

@pytest.mark.parametrize("a, b, said", [
    ((10, 180), (20, 180), True), ((10, 180), (19.9, 180), False), ((25, 180), (15, 180), True),
    ((10, 180), (10, 240), True), ((10, 180), (10, 239), False), ((9.9, 180), (15, 300), False), ((12, 330), (12, 30), True)])
def test_a_wind_that_changes_fast(nws, a, b, said):
    nws.update({T0 + timedelta(hours=k): (v[0], None, v[1], None) for k, v in enumerate((a, b))})
    warns, _ = run([step(0, *a), step(1, *b)])
    assert bool(warns) == said


def test_a_front_is_one_warning_and_a_powerboat_has_nothing_to_reef(nws):
    nws.update({T0 + timedelta(hours=k): (v, None, 180, None) for k, v in enumerate((10, 21, 32, 32))})
    s = [step(k, v) for k, v in enumerate((10, 21, 32, 32))]
    [w], _ = run(s)
    assert w == ("Wind changes fast on Point A → Point B: 10 kn S (09:00) → 21 kn S (10:00) → 32 kn S (11:00) (HRRR). "
                 "A front or squalls: reef early and expect a confused sea.")
    assert "reef" not in run(s, power=True)[0][0]


def test_the_wind_is_compared_by_the_hour_not_by_the_step():
    """Steps every 10 minutes from 09:20: the start, then each full hour."""
    s = [NS(t=T0 + timedelta(minutes=20 + 10 * k)) for k in range(15)]
    assert [q.t.strftime("%H:%M") for q in x.hourly_samples(legs(s))] == ["17:20", "18:00", "19:00"]


def test_a_change_to_a_coarser_model_is_noted(nws):
    nws.update({T0 + timedelta(hours=k): (10, None, 180, None) for k in range(4)})
    _, notes = run([step(0), step(1, model="HRRR/RRFS"), step(2, model="RRFS"), step(3, model="RRFS")])
    assert notes == ["Wind model changes from HRRR to RRFS at 11:00 (on Point A → Point B): beyond that the forecast is coarser."]


@pytest.mark.parametrize("days, label", [(5, "GFS"), (6, "GFS, 6 days ahead: low confidence")])
def test_a_far_forecast_is_of_low_confidence(monkeypatch, days, label):
    monkeypatch.setattr(x, "datetime", type("D", (datetime,), {"now": classmethod(lambda c, tz=None: T0 - timedelta(days=days))}))
    assert x.model_label([step(model="GFS")]) == label


def test_steps_without_wind_are_left_out():
    assert run([step(k, 0, 0, model="none", cur=3, set_=180) for k in range(3)]) == ([], [])
