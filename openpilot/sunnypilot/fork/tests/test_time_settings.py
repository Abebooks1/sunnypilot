"""The two tenths-of-a-second settings: following gap (ForkFollowGap, auto or 0.1-10 s) and coasting starts
(ForkCoastLeadTime, 0.1-10 s, default 6)."""
import math
import re
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from openpilot.sunnypilot.fork import time_settings as ts
from openpilot.sunnypilot.fork.longitudinal import ForkLongitudinal, PERSONALITY_AGGRESSIVE, human_t_follow
from openpilot.sunnypilot.fork.params import ForkParams

OPENPILOT = Path(__file__).resolve().parents[3]
KPH = 1 / 3.6


def test_ranges():
  assert (ts.FOLLOW_GAP_MIN, ts.FOLLOW_GAP_MAX, ts.FOLLOW_GAP_AUTO) == (0.1, 10.0, 0.0)
  assert (ts.COAST_LEAD_TIME_MIN, ts.COAST_LEAD_TIME_MAX, ts.COAST_LEAD_TIME_DEFAULT) == (0.1, 10.0, 6.0)


def test_params_keys_are_float_with_the_right_defaults():
  src = (OPENPILOT / "common/params_keys.h").read_text()
  assert '{"ForkFollowGap", {PERSISTENT | BACKUP, FLOAT, "0.0"}}' in src
  assert '{"ForkCoastLeadTime", {PERSISTENT | BACKUP, FLOAT, "6.0"}}' in src


@pytest.mark.parametrize("raw,expected", [(None, None), (0.0, None), (0, None), (0.04, None), (-1.0, None), ("x", None),
                                          (float("nan"), None), (float("inf"), None),
                                          (0.1, 0.1), (0.06, 0.1), (1.45, 1.4), (1.46, 1.5), (2.0, 2.0), (10.0, 10.0), (25.0, 10.0)])
def test_follow_gap_reads(raw, expected):
  assert ts.follow_gap(raw) == expected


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


class TestForkLongitudinalGap:
  def test_auto_keeps_the_personality_gap(self):
    for params in ({}, {"ForkFollowGap": None}, {"ForkFollowGap": 0.0}):
      fl = ForkLongitudinal(params)
      assert fl.follow_gap() is None
      assert fl.base_t_follow(1.45) == 1.45 and fl.base_t_follow(1.25) == 1.25

  @pytest.mark.parametrize("gap", [0.1, 0.8, 1.5, 3.0, 10.0])
  def test_set_gap_replaces_the_personality_gap(self, gap):
    fl = ForkLongitudinal({"ForkFollowGap": gap})
    assert fl.follow_gap() == gap
    assert fl.base_t_follow(1.45) == gap and fl.base_t_follow(1.25) == gap

  def test_adaptive_following_steps_aside_only_with_a_set_gap(self):
    fl = ForkLongitudinal({"ForkAdaptiveFollowing": True, "ForkFollowGap": 0.0})
    assert fl.personality(1, 40 * KPH, True) == PERSONALITY_AGGRESSIVE
    fl = ForkLongitudinal({"ForkAdaptiveFollowing": True, "ForkFollowGap": 2.0})
    assert fl.personality(1, 40 * KPH, True) == 1

  def test_human_following_shapes_the_set_gap(self):
    fl = ForkLongitudinal({"ForkHumanFollowing": True, "ForkFollowGap": 3.0})
    lead = NS(present=True, dRel=30., vLead=25., aLeadK=0.)
    radar = NS(leadOne=lead)
    base = fl.base_t_follow(1.45)
    assert fl.t_follow(radar, 20., base, True) == human_t_follow(3.0, 30., 20., 25.)
    lead.vLead = 20.  # same speed: nothing to shape
    assert fl.t_follow(radar, 20., base, True) == 3.0

  def test_coast_lead_time(self):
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
  p = ForkParams(float_keys=("ForkFollowGap", "ForkCoastLeadTime"), params=_Params({"ForkFollowGap": 1.5, "ForkCoastLeadTime": 2.0}))
  assert p["ForkFollowGap"] == 1.5 and p["ForkCoastLeadTime"] == 2.0
  p = ForkParams(float_keys=("ForkFollowGap",), params=_Params({}))
  assert p["ForkFollowGap"] is None


def test_planner_uses_the_slider_gap_for_the_mpc_and_early_coasting():
  src = (OPENPILOT / "selfdrive/controls/lib/longitudinal_planner.py").read_text()
  assert "base_t_follow = self.fork_long.base_t_follow(get_T_FOLLOW(personality))" in src
  assert "t_follow = self.fork_long.t_follow(sm['radarState'], v_ego, base_t_follow, not reset_state)" in src
  assert re.search(r"self\.mpc\.update\(sm\['modelV2'\], sm\['radarState'\], personality=personality, t_follow=t_follow\)", src)
  assert "coast_t_follow = t_follow\n" in src
  sp = (OPENPILOT / "sunnypilot/selfdrive/controls/lib/longitudinal_planner.py").read_text()
  assert "float_keys=ForkLongitudinal.FLOAT_KEYS" in sp


def test_settings_page_has_both_time_settings_in_order():
  page = (OPENPILOT / "selfdrive/ui/sunnypilot/mici/layouts/fork.py").read_text()
  assert 'TenthsParamButton("following gap", "ForkFollowGap"' in page
  assert 'TenthsParamButton("coasting starts", "ForkCoastLeadTime"' in page
  assert "*self._toggles[4:6], self._follow_gap, self._toggles[6],\n" in page
  assert "self._follow_gap._load_value()" in page and "self._follow_gap.set_enabled(_unlocked)" in page


def test_sunnylink_ranges():
  import json
  ui = json.loads((OPENPILOT / "sunnypilot/sunnylink/settings_ui.json").read_text())
  found = {}

  def walk(node):
    if isinstance(node, dict):
      if node.get("key") in ("ForkFollowGap", "ForkCoastLeadTime"):
        found[node["key"]] = node
      for v in node.values():
        walk(v)
    elif isinstance(node, list):
      for v in node:
        walk(v)
  walk(ui)
  assert (found["ForkFollowGap"]["min"], found["ForkFollowGap"]["max"], found["ForkFollowGap"]["step"]) == (0.0, 10.0, 0.1)
  assert (found["ForkCoastLeadTime"]["min"], found["ForkCoastLeadTime"]["max"], found["ForkCoastLeadTime"]["step"]) == (0.1, 10.0, 0.1)
  assert not math.isnan(found["ForkFollowGap"]["step"])
