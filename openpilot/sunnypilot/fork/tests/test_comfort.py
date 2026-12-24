"""Comfort band following: the comfort level, the band and its slider, the TTC slider, learning, the planner wiring."""
import json
import re
from pathlib import Path
from types import SimpleNamespace as NS

import itertools

import pytest

from openpilot.sunnypilot.fork import comfort
from openpilot.sunnypilot.fork.longitudinal import ComfortBand, ForkLongitudinal, human_t_follow, t_follow_for_level
from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import COMFORT_BRAKE, STOP_DISTANCE

OPENPILOT = Path(__file__).resolve().parents[3]
KPH = 1 / 3.6
NO_LEAD = NS(present=False, dRel=0., vLead=0., aLeadK=0.)


def _lead(dRel, vLead, aLeadK=0., present=True):
  return NS(present=present, dRel=dRel, vLead=vLead, aLeadK=aLeadK)


def _radar(one, two=NO_LEAD):
  return NS(leadOne=one, leadTwo=two)


# ---------- the comfort level ----------

class TestLevel:
  def test_closing_and_lead_braking_read_tighter_than_the_same_gap_steady(self):
    steady = comfort.required_decel(30., 25., 25.)
    closing = comfort.required_decel(30., 25., 20.)
    braking = comfort.required_decel(30., 25., 25., a_lead=-4.)
    assert closing > steady and braking > steady

  def test_shrinking_2s_gap_feels_worse_than_steady_1s(self):
    v = 25.
    assert comfort.required_decel(2. * v, v, v - 8.) > comfort.required_decel(1. * v, v, v)

  def test_speed_counts(self):
    # the same 1 s reads calmer at low speed (less room needed to stop)
    assert comfort.required_decel(1. * 5., 5., 5.) < comfort.required_decel(1. * 30., 30., 30.)

  def test_no_room_and_stopped(self):
    assert comfort.required_decel(1., 25., 0.) == comfort.LEVEL_CAP
    assert comfort.required_decel(10., 0., 0.) == 0.

  def test_second_car_counts_when_tighter(self):
    one = _lead(40., 20.)
    stopped_two = _lead(60., 0.)
    assert comfort.comfort_level(_radar(one, stopped_two), 20.) == comfort.required_decel(60., 20., 0.)
    assert comfort.comfort_level(_radar(one), 20.) == comfort.required_decel(40., 20., 20.)
    assert comfort.comfort_level(_radar(NO_LEAD), 20.) is None

  @pytest.mark.parametrize("v", [5., 15., 25., 35.])
  @pytest.mark.parametrize("level", [2.0, 2.3, 2.6, 3.0])
  def test_gap_for_level_inverts_the_level(self, v, level):
    d = comfort.gap_for_level(level, v)
    assert comfort.required_decel(d, v, v) == pytest.approx(level, rel=1e-6)


# ---------- the band and the sliders ----------

class TestBand:
  def test_auto_and_default(self):
    assert comfort.band_edges(comfort.LEVEL_AUTO, None) is None
    assert comfort.band_edges(5, None) == (comfort.DEFAULT_RELAXED, comfort.DEFAULT_SAFE)
    assert comfort.level_value(None) == 5 and comfort.level_value("x") == 5
    assert comfort.level_value(0) == 0 and comfort.level_value(-3) == 0 and comfort.level_value(12) == 9

  def test_slider_moves_both_edges_relaxed_to_tight(self):
    edges = [comfort.band_edges(level, None) for level in range(1, 10)]
    assert edges[0][1] < edges[4][1] < edges[8][1]
    assert edges[8] == pytest.approx((2.3 + 0.75, 2.6 + 0.75))
    assert edges[0] == pytest.approx((2.3 - 0.6, 2.6 - 0.6))
    for relaxed, safe in edges:
      assert comfort.SAFE_EDGE_MIN <= safe <= comfort.SAFE_EDGE_MAX and relaxed < safe

  def test_band_in_seconds_at_60(self):
    # level 5 default: about 1.1 to 1.5 s at 60 km/h following a car at the same speed
    assert comfort.show_band(comfort.band_edges(5, None), 60 / 3.6) == "1.09 to 1.51 s at 60 km/h"
    assert comfort.show_band(comfort.band_edges(5, None)) == "1.35 to 2.05 s at 100 km/h"

  def test_level_9_close_edge_is_015_s_at_100_kph_and_never_less(self):
    """User, 23 Dec: the tightest option is a 0.15 s gap (was about 0.35 s at 100 km/h)."""
    edges = comfort.band_edges(9, None)
    assert comfort.show_band(edges).startswith("0.15 to ")
    for kph in (100, 115, 130, 145, 180):
      v = kph / 3.6
      near = comfort.gap_seconds_for_level(comfort.edges_at(edges, v)[1], v)
      assert near >= comfort.MIN_GAP_S - 0.005, kph
    # level 1 to 5 are unchanged; 6 to 8 step evenly up to 9
    assert comfort.band_edges(1, None) == pytest.approx((1.7, 2.0))
    safes = [comfort.band_edges(lv, None)[1] for lv in range(5, 10)]
    steps = [b - a for a, b in itertools.pairwise(safes)]
    assert max(steps) - min(steps) < 1e-9 and safes[-1] == pytest.approx(comfort.LEVEL9_SAFE)

  def test_level_9_mpc_gap_reaches_015_s(self):
    from openpilot.sunnypilot.fork.longitudinal import t_follow_for_level
    from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import STOP_DISTANCE
    for kph in (100, 130):
      v = kph / 3.6
      safe = comfort.edges_at(comfort.band_edges(9, None), v)[1]
      t = t_follow_for_level(safe, v, v, 0.)
      assert (t * v + STOP_DISTANCE) / v == pytest.approx(0.15, abs=0.01), kph
    # tightest slider at 100 km/h: 0.15 s
    assert comfort.gap_seconds_for_level(comfort.band_edges(9, None)[1], 100 * KPH) == pytest.approx(0.15, abs=0.01)

  def test_slider_nudges_the_learned_band(self):
    learned = comfort.Learned(relaxed=2.6, safe=2.9, samples=comfort.LEARN_FULL_SAMPLES)
    assert comfort.band_edges(5, learned) == pytest.approx((2.6, 2.9))
    assert comfort.band_edges(6, learned) == pytest.approx((2.6 + comfort.TIGHT_STEP, 2.9 + comfort.TIGHT_STEP))
    assert comfort.band_edges(4, learned) == pytest.approx((2.45, 2.75))

  def test_learned_band_comes_in_with_driving(self):
    learned = comfort.Learned(relaxed=2.6, safe=2.9, samples=comfort.LEARN_FULL_SAMPLES // 2)
    assert comfort.band_edges(5, learned) == pytest.approx((2.45, 2.75))
    assert comfort.band_edges(5, comfort.Learned(relaxed=2.6, safe=2.9)) == (2.3, 2.6)  # nothing taught yet

  def test_ttc_slider(self):
    assert (comfort.TTC_MIN, comfort.TTC_MAX, comfort.TTC_DEFAULT) == (1.0, 10.0, 4.0)
    assert comfort.ttc_value(None) == 4.0 and comfort.ttc_value(0.2) == 1.0 and comfort.ttc_value(42) == 10.0
    assert comfort.ttc_value(2.34) == 2.3

  def test_readout_colour(self):
    edges = (2.3, 2.6)
    assert comfort.band_state(2.5, edges, 25.) == comfort.BAND_INSIDE
    assert comfort.band_state(2.8, edges, 25.) == comfort.BAND_OUTSIDE
    assert comfort.band_state(2.0, edges, 25.) == comfort.BAND_OUTSIDE
    assert comfort.band_state(2.5, None, 25.) is None
    assert comfort.band_state(None, edges, 25.) is None
    assert comfort.band_state(2.5, edges, 10 * KPH) is None


# ---------- learning ----------

def _follow(learner, level, n, **kw):
  args = {"level": level, "v_ego": 40 * KPH, "a_ego": 0., "gap_s": 1.5, "engaged": False, "band_driving": False, "gas": False, "brake": False}
  args.update(kw)
  for _ in range(n):
    learner.update(0.05, **args)


class TestLearning:
  def test_hand_driving_teaches_the_band(self):
    learner = comfort.ComfortLearner()
    _follow(learner, 3.0, 20 * 60 * 30)  # 30 min at 20 Hz following tighter than the default
    L = learner.learned
    assert L.samples == pytest.approx(30 * 60 * 2, abs=2)
    assert L.safe > comfort.DEFAULT_SAFE and L.relaxed > comfort.DEFAULT_RELAXED
    assert L.safe <= comfort.LEARNED_SAFE_MAX

  def test_only_traffic_speeds_and_cruise_off(self):
    learner = comfort.ComfortLearner()
    _follow(learner, 3.4, 400, v_ego=100 * KPH)
    _follow(learner, 3.4, 400, v_ego=10 * KPH)
    _follow(learner, 3.4, 400, engaged=True)
    _follow(learner, 3.4, 400, gap_s=6.)
    _follow(learner, 3.4, 400, a_ego=-2.)
    assert learner.learned.samples == 0

  def test_gas_while_the_band_drives_makes_it_tighter(self):
    learner = comfort.ComfortLearner()
    before = learner.learned.relaxed
    learner.update(0.05, level=2.9, v_ego=20., a_ego=0., gap_s=1.6, engaged=True, band_driving=True, gas=True, brake=False)
    learner.update(0.05, level=2.9, v_ego=20., a_ego=0., gap_s=1.6, engaged=True, band_driving=True, gas=True, brake=False)
    assert learner.learned.relaxed > before and learner.learned.gas == 1   # one press, not one per frame

  def test_brake_that_ends_the_band_makes_it_more_relaxed(self):
    learner = comfort.ComfortLearner()
    before = learner.learned.safe
    learner.update(0.05, level=2.5, v_ego=20., a_ego=0., gap_s=1.1, engaged=True, band_driving=True, gas=False, brake=False)
    learner.update(0.05, level=2.5, v_ego=20., a_ego=0., gap_s=1.1, engaged=False, band_driving=False, gas=False, brake=True)
    assert learner.learned.safe < before and learner.learned.brake == 1

  def test_learning_never_moves_the_safe_edge_past_its_limit(self):
    learner = comfort.ComfortLearner()
    for _ in range(500):
      learner.update(0.05, level=6., v_ego=20., a_ego=0., gap_s=0.5, engaged=True, band_driving=True, gas=True, brake=False)
      learner.update(0.05, level=6., v_ego=20., a_ego=0., gap_s=0.5, engaged=True, band_driving=True, gas=False, brake=False)
    assert learner.learned.safe <= comfort.LEARNED_SAFE_MAX
    assert comfort.band_edges(9, learner.learned)[1] <= comfort.SAFE_EDGE_MAX

  def test_reset_and_saved_state(self):
    learner = comfort.ComfortLearner()
    assert not learner.check_reset(0)        # first value is only remembered
    _follow(learner, 3.0, 4000)
    assert learner.learned.samples > 0
    saved = learner.learned.to_json()
    again = comfort.ComfortLearner(comfort.Learned.from_json(saved))
    assert again.learned == learner.learned
    assert not again.check_reset(0)
    assert again.check_reset(1) and again.learned.samples == 0 and again.learned.reset_seen == 1
    assert comfort.band_edges(5, again.learned) == (comfort.DEFAULT_RELAXED, comfort.DEFAULT_SAFE)

  def test_bad_saved_state(self):
    assert comfort.Learned.from_json("not json") == comfort.Learned()
    L = comfort.Learned.from_json(json.dumps({"relaxed": 9, "safe": 9, "samples": -4}))
    assert L.safe == comfort.LEARNED_SAFE_MAX and L.relaxed < L.safe and L.samples == 0

  def test_page_lines(self):
    L = comfort.Learned(relaxed=2.6, safe=2.9, samples=2 * 60 * 42, gas=3, brake=1)
    main, detail = comfort.learned_lines(L, True)
    assert main.startswith("learned ") and detail == "learned: 42 min, 3 gas, 1 brake"
    assert comfort.learned_lines(comfort.Learned(), False)[1] == "nothing learned yet (off)"


# ---------- in the planner ----------

def _fl(**kw):
  params = {"ForkComfortLevel": 5, "ForkComfortTtc": 4.0, "ForkComfortLearn": True, "ForkComfortReset": 0,
            "ForkHumanFollowing": False, "ForkAdaptiveFollowing": True, "ForkTrafficCoast": True, "ForkCoastLeadTime": 6.0,
            "ForkCruiseModes": False, "ForkRedLightStops": False, "ForkNoLeadCoast": False}
  params.update(kw)
  return ForkLongitudinal(params)


class TestPlanner:
  @pytest.mark.parametrize("v,vl", [(25., 25.), (25., 20.), (15., 15.), (30., 33.)])
  def test_mpc_time_puts_the_safe_edge_at_the_mpc_distance(self, v, vl):
    safe = 2.6
    t = t_follow_for_level(safe, v, vl, 0.)
    d_mpc = v ** 2 / (2 * COMFORT_BRAKE) + t * v + STOP_DISTANCE - vl ** 2 / (2 * COMFORT_BRAKE)
    if 0.1 < t < 6.0:
      assert comfort.required_decel(d_mpc, v, vl) == pytest.approx(safe, rel=1e-6)

  def test_auto_is_stock_following(self):
    fl = _fl(ForkComfortLevel=0, ForkHumanFollowing=True)
    radar = _radar(_lead(40., 25.))
    assert fl.mpc_t_follow(radar, 20., 1.45, True) == human_t_follow(1.45, 40., 20., 25.)
    assert not fl.comfort_band.active and fl.personality(1, 40 * KPH, True) == 0  # adaptive back with auto

  def test_band_drives_above_18_kmh_and_blends_below(self):
    fl = _fl()
    radar = _radar(_lead(37.5, 25.))
    t = fl.mpc_t_follow(radar, 25., 1.45, True)
    assert t == pytest.approx(t_follow_for_level(2.6, 25., 25., 0.)) and fl.comfort_band.active
    fl = _fl()
    assert fl.mpc_t_follow(_radar(_lead(10., 3.)), 10 * KPH, 1.45, True) == pytest.approx(1.45)
    assert not fl.comfort_band.active
    assert fl.personality(1, 40 * KPH, True) == 1   # adaptive following steps aside with the band on

  @pytest.mark.parametrize("lead", [_lead(30., 15.),            # closing 10 m/s: 3 s to collision
                                    _lead(50., 25., aLeadK=-2.),  # car ahead braking hard
                                    _lead(8., 25.)])              # cut-in far past the safe edge
  def test_hazards_bring_in_the_firmer_following(self, lead):
    fl = _fl()
    t = fl.mpc_t_follow(_radar(lead), 25., 1.45, True)
    assert fl.comfort_band.hazard and t >= 1.45

  def test_ttc_slider_sets_the_hazard(self):
    lead = _lead(80., 15.)   # closing 10 m/s: 8 s to collision
    fl = _fl(ForkComfortTtc=6.0)
    fl.mpc_t_follow(_radar(lead), 25., 1.45, True)
    assert not fl.comfort_band.hazard
    fl = _fl(ForkComfortTtc=9.0)
    fl.mpc_t_follow(_radar(lead), 25., 1.45, True)
    assert fl.comfort_band.hazard

  def test_after_a_hazard_the_time_eases_back(self):
    fl = _fl()
    fl.mpc_t_follow(_radar(_lead(8., 25.)), 25., 1.45, True)
    calm = t_follow_for_level(2.6, 25., 25., 0.)
    t = fl.mpc_t_follow(_radar(_lead(40., 25.)), 25., 1.45, True)
    assert calm < t <= 1.45
    for _ in range(400):
      t = fl.mpc_t_follow(_radar(_lead(40., 25.)), 25., 1.45, True)
    assert t == pytest.approx(calm)

  @pytest.mark.parametrize("gap_s,expect", [(1.0, 0.), (1.5, 0.), (2.5, None), (8.0, 2.0)])
  def test_no_gas_until_past_the_relaxed_edge(self, gap_s, expect):
    fl = _fl()
    radar = _radar(_lead(gap_s * 25., 25.))
    fl.mpc_t_follow(radar, 25., 1.45, True)
    cap = fl.comfort_band.accel_cap()
    if expect is None:
      assert 0. < cap < 2.0
    else:
      assert cap == pytest.approx(expect)
    a, _, _ = fl.apply_comfort_band((-1.5, "lead0", False))
    assert a == -1.5   # braking is never capped

  def test_band_replaces_early_coasting(self):
    fl = _fl()
    radar = _radar(_lead(37.5, 22.))
    t = fl.mpc_t_follow(radar, 25., 1.45, True)
    cands = fl.plan_candidates({"radarState": radar}, 25., (0.5, "lead0", False), (0.2, "cruise", False),
                               (0.3, "e2e", False), t_follow=t, long_active=True)
    assert cands[0][0] <= 0. and not fl.traffic_coast.active

  def test_learning_in_the_planner_and_reset(self):
    store = {}

    class Store:
      def get(self, k):
        return store.get(k)

      def put(self, k, v):
        store[k] = v

    class P(dict):
      params = Store()
    fl = ForkLongitudinal(P(ForkComfortLevel=5, ForkComfortLearn=True, ForkComfortReset=0, ForkHumanFollowing=False))
    sm = {"radarState": _radar(_lead(15., 11.)), "carState": NS(aEgo=0., gasPressed=False, brakePressed=False),
          "selfdriveState": NS(enabled=False)}
    for _ in range(int(20 * 70)):   # 70 s of hand following
      fl.comfort_learn(sm, 11.)
    saved = json.loads(store["ForkComfortLearned"])
    assert saved["samples"] > 100 and saved["reset_seen"] == 0
    fl.fork_params["ForkComfortReset"] = 1
    fl.comfort_learn(sm, 11.)
    fl.comfort_learn(sm, 11.)
    assert json.loads(store["ForkComfortLearned"])["samples"] <= 1

  @staticmethod
  def _presses(pedal: str, lag_ms: float, classic: bool = False, n: int = 60):
    """n presses behind a car, seen as on the comma: a planner frame every 50 ms, the pedal down at any moment in between,
    and long control reporting off (which pauses the band) lag_ms after the pedal. Returns what was learned."""
    import random
    r = random.Random(1)
    fl = _fl(ForkCruiseModes=True)
    v = 100 * KPH
    radar = _radar(_lead(2.2 * v, v))
    for _ in range(n):
      down_at = 100 + r.uniform(0, 50)
      for t in range(0, 900, 50):
        down = down_at <= t < down_at + 400
        off = down_at + lag_ms <= t < down_at + 400 + lag_ms
        sm = {"radarState": radar, "carState": NS(aEgo=0., gasPressed=down and pedal == "gas", brakePressed=down and pedal == "brake"),
              "selfdriveState": NS(enabled=not (off and pedal == "brake")), "selfdriveStateSP": NS(forkClassicCruise=classic)}
        fl.mpc_t_follow(radar, v, 1.45, not off)
        fl.comfort_learn(sm, v)
    return fl.learner.learned

  @pytest.mark.parametrize("lag_ms", [3, 10, 30, 60])
  @pytest.mark.parametrize("pedal", ["gas", "brake"])
  def test_every_press_counts_once_whenever_the_band_pauses(self, pedal, lag_ms):
    learned = self._presses(pedal, lag_ms)
    assert (learned.gas, learned.brake) == ((60, 0) if pedal == "gas" else (0, 60))

  @pytest.mark.parametrize("pedal", ["gas", "brake"])
  def test_presses_in_classic_cruise_teach_nothing(self, pedal):
    learned = self._presses(pedal, 10, classic=True)
    assert (learned.gas, learned.brake) == (0, 0)
    assert (learned.relaxed, learned.safe) == (comfort.DEFAULT_RELAXED, comfort.DEFAULT_SAFE)

  def test_gas_with_cruise_off_is_not_a_press_on_the_band(self):
    learner = comfort.ComfortLearner()
    kw = {"level": 2.5, "v_ego": 20., "a_ego": 0., "gap_s": 1.6, "brake": False}
    learner.update(0.05, engaged=True, band_driving=True, gas=False, **kw)
    learner.update(0.05, engaged=False, band_driving=False, gas=True, **kw)   # cancelled and gas in the same frame
    assert learner.learned.gas == 0

  def test_learning_off_keeps_what_it_learned(self):
    fl = _fl(ForkComfortLearn=False)
    fl.learner.learned = comfort.Learned(relaxed=2.9, safe=3.3, samples=500, reset_seen=0)
    sm = {"radarState": _radar(_lead(15., 11.)), "carState": NS(aEgo=0., gasPressed=False, brakePressed=False),
          "selfdriveState": NS(enabled=False)}
    for _ in range(200):
      fl.comfort_learn(sm, 11.)
    assert fl.learner.learned.samples == 500 and fl.learner.learned.relaxed == 2.9


def test_planner_wiring():
  src = (OPENPILOT / "selfdrive/controls/lib/longitudinal_planner.py").read_text()
  assert "t_follow = self.fork_long.mpc_t_follow(sm['radarState'], v_ego, get_T_FOLLOW(personality), not reset_state)" in src
  assert "self.fork_long.comfort_learn(sm, v_ego)" in src
  assert re.search(r"self\.mpc\.update\(sm\['modelV2'\], sm\['radarState'\], personality=personality, t_follow=t_follow\)", src)
  sp = (OPENPILOT / "sunnypilot/selfdrive/controls/lib/longitudinal_planner.py").read_text()
  assert "float_keys=ForkLongitudinal.FLOAT_KEYS" in sp
  assert "ForkComfortLearn" in ForkLongitudinal.BOOL_KEYS
  assert {"ForkComfortLevel", "ForkComfortReset"} <= set(ForkLongitudinal.INT_KEYS)
  assert set(ForkLongitudinal.FLOAT_KEYS) == {"ForkCoastLeadTime", "ForkComfortTtc"}


def test_params_keys():
  src = (OPENPILOT / "common/params_keys.h").read_text()
  for line in ('{"ForkComfortLevel", {PERSISTENT | BACKUP, INT, "5"}}', '{"ForkComfortTtc", {PERSISTENT | BACKUP, FLOAT, "4.0"}}',
               '{"ForkComfortLearn", {PERSISTENT | BACKUP, BOOL, "1"}}', '{"ForkComfortReset", {PERSISTENT | BACKUP, INT, "0"}}',
               '{"ForkComfortLearned", {PERSISTENT | BACKUP, STRING}}'):
    assert line in src, line


def test_settings_page():
  page = (OPENPILOT / "selfdrive/ui/sunnypilot/mici/layouts/fork.py").read_text()
  assert 'LevelParamButton("comfort band", "ForkComfortLevel"' in page
  assert 'TenthsParamButton("firmer below collision time", "ForkComfortTtc"' in page
  assert 'toggle("learn from my traffic driving", "ForkComfortLearn"' in page
  assert 'BigButton("reset learned comfort"' in page and 'params.put("ForkComfortReset"' in page
  assert "self._comfort_info, self._comfort_ttc, self._comfort_learn, self._comfort_reset, self._toggles[6]," in page
  assert "self._coast_lead_time.set_enabled(lambda: _unlocked() and not self._comfort_on())" in page
  view = (OPENPILOT / "selfdrive/ui/sunnypilot/mici/onroad/time_gap.py").read_text()
  assert "comfort.band_state(level, self._read_band(), v_ego)" in view


def test_comfort_band_class_resets():
  band = ComfortBand()
  band.t_follow(_radar(_lead(30., 25.)), 25., 1.45, (2.6, 3.0))
  assert band.active
  band.reset()
  assert not band.active and band.accel_cap() is None
