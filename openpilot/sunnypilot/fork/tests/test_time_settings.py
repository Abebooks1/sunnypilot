"""Tenths-of-a-second settings: coasting starts (ForkCoastLeadTime, 0.1-10 s, default 6) and the tap steps of the
comma's page. The following gap that was here is now the comfort band (test_comfort.py)."""
from pathlib import Path

import pytest

from openpilot.sunnypilot.fork import time_settings as ts
from openpilot.sunnypilot.fork.longitudinal import ForkLongitudinal
from openpilot.sunnypilot.fork.params import ForkParams

OPENPILOT = Path(__file__).resolve().parents[3]
KPH = 1 / 3.6


def test_ranges():
  assert (ts.COAST_LEAD_TIME_MIN, ts.COAST_LEAD_TIME_MAX, ts.COAST_LEAD_TIME_DEFAULT) == (0.1, 10.0, 6.0)


def test_params_keys_are_float_with_the_right_defaults():
  src = (OPENPILOT / "common/params_keys.h").read_text()
  assert '{"ForkCoastLeadTime", {PERSISTENT | BACKUP, FLOAT, "6.0"}}' in src
  assert '"ForkFollowGap"' not in src   # replaced by the comfort band


@pytest.mark.parametrize("raw,expected", [(None, 6.0), ("x", 6.0), (float("nan"), 6.0), (2, 2.0), (2.0, 2.0), (15, 10.0),
                                          (0.0, 0.1), (-3, 0.1), (0.36, 0.4), (6.0, 6.0)])
def test_coast_lead_time_reads(raw, expected):
  assert ts.coast_lead_time(raw) == expected


def test_every_tenth_is_reachable_and_exact():
  values = [ts.snap(i / 10, 0.1, 10.0) for i in range(1, 101)]
  assert values == [round(i / 10, 1) for i in range(1, 101)]
  assert all(ts.show_seconds(v) == f"{i / 10:.1f}" for i, v in enumerate(values, start=1))


class TestTapStep:
  def test_middle_moves_a_tenth_and_edges_a_second(self):
    assert ts.tap_step(2.0, 0.6, 0.1, 10.0) == 2.1
    assert ts.tap_step(2.0, 0.4, 0.1, 10.0) == 1.9
    assert ts.tap_step(2.0, 0.9, 0.1, 10.0) == 3.0
    assert ts.tap_step(2.0, 0.1, 0.1, 10.0) == 1.0

  def test_stops_at_the_ends(self):
    assert ts.tap_step(10.0, 0.9, 0.1, 10.0) == 10.0
    assert ts.tap_step(9.5, 0.9, 0.1, 10.0) == 10.0
    assert ts.tap_step(0.1, 0.4, 0.1, 10.0) == 0.1
    assert ts.tap_step(0.5, 0.1, 0.1, 10.0) == 0.1

  def test_auto_sits_below_the_lowest_gap(self):
    assert ts.tap_step(0.0, 0.6, 0.1, 10.0, auto=True) == 0.1
    assert ts.tap_step(0.0, 0.9, 0.1, 10.0, auto=True) == 1.0
    assert ts.tap_step(0.0, 0.1, 0.1, 10.0, auto=True) == 0.0
    assert ts.tap_step(0.1, 0.4, 0.1, 10.0, auto=True) == 0.0
    assert ts.tap_step(0.5, 0.1, 0.1, 10.0, auto=True) == 0.1   # a 1 s step down lands on 0.1 first, then auto
    assert ts.tap_step(0.1, 0.1, 0.1, 10.0, auto=True) == 0.0

  def test_no_float_drift_over_many_taps(self):
    v = 0.1
    for _ in range(99):
      v = ts.tap_step(v, 0.6, 0.1, 10.0)
    assert v == 10.0
    for _ in range(99):
      v = ts.tap_step(v, 0.4, 0.1, 10.0)
    assert v == 0.1


def test_coast_lead_time():
  assert ForkLongitudinal({"ForkCoastLeadTime": 2.5}).coast_lead_time() == 2.5
  assert ForkLongitudinal({"ForkCoastLeadTime": None}).coast_lead_time() == 6.0
  assert ForkLongitudinal({}).coast_lead_time() == 6.0
  assert ForkLongitudinal({"ForkCoastLeadTime": 0.1}).coast_lead_time() == 0.1


class _Params:
  def __init__(self, store):
    self.store = store

  def get(self, key):
    return self.store.get(key)

  def get_bool(self, key):
    return bool(self.store.get(key))


def test_fork_params_reads_floats():
  p = ForkParams(float_keys=("ForkComfortTtc", "ForkCoastLeadTime"), params=_Params({"ForkComfortTtc": 1.5, "ForkCoastLeadTime": 2.0}))
  assert p["ForkComfortTtc"] == 1.5 and p["ForkCoastLeadTime"] == 2.0
  p = ForkParams(float_keys=("ForkComfortTtc",), params=_Params({}))
  assert p["ForkComfortTtc"] is None


def test_sunnylink_ranges():
  import json
  ui = json.loads((OPENPILOT / "sunnypilot/sunnylink/settings_ui.json").read_text())
  found = {}

  def walk(node):
    if isinstance(node, dict):
      if node.get("key") in ("ForkComfortLevel", "ForkComfortTtc", "ForkCoastLeadTime"):
        found[node["key"]] = node
      for v in node.values():
        walk(v)
    elif isinstance(node, list):
      for v in node:
        walk(v)
  walk(ui)
  def rng(k):
    return (found[k]["min"], found[k]["max"], found[k]["step"])

  assert rng("ForkComfortLevel") == (0, 9, 1)
  assert rng("ForkComfortTtc") == (1.0, 10.0, 0.1)
  assert rng("ForkCoastLeadTime") == (0.1, 10.0, 0.1)
