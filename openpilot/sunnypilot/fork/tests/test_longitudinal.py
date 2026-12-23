from types import SimpleNamespace as NS

import numpy as np

from openpilot.selfdrive.modeld.constants import ModelConstants
from openpilot.sunnypilot.fork.longitudinal import ForkLongitudinal, StopLightDetector, ACCEL_PROFILE_ECO, ACCEL_PROFILE_SPORT, \
  MIN_T_FOLLOW_SLOWER_LEAD, human_t_follow

T = np.array(ModelConstants.T_IDXS)
NO_LEAD = NS(leadOne=NS(present=False, dRel=0., vLead=0., vRel=0., aLeadK=0.),
             leadTwo=NS(present=False, dRel=0., vLead=0., vRel=0., aLeadK=0.))
STOPPED_LEAD = NS(leadOne=NS(present=True, dRel=20., vLead=0., aLeadK=0.))


def _model(v0, stop):
  v = np.maximum(v0 - 2.0 * T, 0) if stop else np.full_like(T, v0)
  x = np.concatenate([[0.], np.cumsum((v[1:] + v[:-1]) / 2 * np.diff(T))])
  return NS(velocity=NS(t=T.tolist(), x=v.tolist()), position=NS(x=x.tolist()))


def _run(model, radar, frames=100):
  d = StopLightDetector()
  return [d.update(model, radar, 20., False) for _ in range(frames)]


class TestStopLightDetector:
  def test_no_detection_while_cruising(self):
    assert not any(_run(_model(20., False), NO_LEAD))

  def test_detects_model_stop_without_lead(self):
    out = _run(_model(20., True), NO_LEAD)
    assert out[-1]
    assert not out[5]  # filtered, needs about a second

  def test_lead_explains_stop(self):
    assert not any(_run(_model(20., True), STOPPED_LEAD))


class TestForkLongitudinal:
  def _sm(self, stop):
    return {'modelV2': _model(20., stop), 'radarState': NO_LEAD, 'carState': NS(standstill=False)}

  def test_stock_keeps_model(self):
    fl = ForkLongitudinal({"ForkCruiseModes": False, "ForkRedLightStops": False, "ForkAccelProfile": 0})
    assert fl.use_model_accel(self._sm(False), 20.)

  def test_classic_drops_model(self):
    fl = ForkLongitudinal({"ForkCruiseModes": True, "ForkRedLightStops": False})
    assert not any(fl.use_model_accel(self._sm(True), 20.) for _ in range(100))

  def test_classic_keeps_red_light_stops(self):
    fl = ForkLongitudinal({"ForkCruiseModes": True, "ForkRedLightStops": True})
    assert not fl.use_model_accel(self._sm(False), 20.)
    assert [fl.use_model_accel(self._sm(True), 20.) for _ in range(100)][-1]


class TestCruiseModes:
  MPC, CRUISE, E2E = (-2.0, "lead0", True), (0.1, "cruise", False), (-1.0, "e2e", True)

  def _sm(self, classic, stop=False):
    return {'modelV2': _model(20., stop), 'radarState': NO_LEAD, 'carState': NS(standstill=False),
            'selfdriveStateSP': NS(forkClassicCruise=classic)}

  def _fl(self, modes=True, red_lights=True):
    return ForkLongitudinal({"ForkCruiseModes": modes, "ForkRedLightStops": red_lights})

  def test_smart_follows_lead_without_autospeed(self):
    assert self._fl().plan_candidates(self._sm(False), 20., self.MPC, self.CRUISE, self.E2E) == [self.MPC, self.CRUISE]

  def test_classic_keeps_set_speed_only(self):
    fl = self._fl()
    for _ in range(100):
      out = fl.plan_candidates(self._sm(True, stop=True), 20., self.MPC, self.CRUISE, self.E2E)
    assert out == [self.CRUISE]

  def _guard_sm(self, lead_one, classic=True):
    return {'modelV2': _model(20., False), 'radarState': NS(leadOne=lead_one, leadTwo=_lead(0., 0., present=False)),
            'carState': NS(standstill=False), 'selfdriveStateSP': NS(forkClassicCruise=classic)}

  def test_classic_ignores_slower_moving_traffic(self):
    fl = self._fl()
    out = fl.plan_candidates(self._guard_sm(_lead(40., 15., v_ego=20.)), 20., self.MPC, self.CRUISE, self.E2E)
    assert out == [self.CRUISE]

  def test_classic_guard_for_a_stopped_car_ahead(self):
    fl = self._fl()
    out = fl.plan_candidates(self._guard_sm(_lead(25., 0., v_ego=0.)), 0., self.MPC, self.CRUISE, self.E2E)
    assert out == [self.CRUISE, self.MPC]   # min() keeps the following law: no pulling away into a stopped car
    out = fl.plan_candidates(self._guard_sm(_lead(80., 0., v_ego=25.)), 25., self.MPC, self.CRUISE, self.E2E)
    assert self.MPC in out                  # stopped car within 4 s at speed

  def test_classic_guard_when_impact_is_close_or_mpc_sees_a_crash(self):
    fl = self._fl()
    out = fl.plan_candidates(self._guard_sm(_lead(30., 5., v_ego=25.)), 25., self.MPC, self.CRUISE, self.E2E)
    assert self.MPC in out                  # 30 m at 20 m/s closing: 1.5 s
    fl = self._fl()
    out = fl.plan_candidates(self._guard_sm(_lead(60., 15., v_ego=20.)), 20., self.MPC, self.CRUISE, self.E2E, crash_cnt=1)
    assert self.MPC in out

  def test_classic_guard_lets_go_a_second_after(self):
    from openpilot.sunnypilot.fork.longitudinal import CLASSIC_GUARD_HOLD
    fl = self._fl()
    fl.plan_candidates(self._guard_sm(_lead(25., 0., v_ego=0.)), 0., self.MPC, self.CRUISE, self.E2E)
    moving = self._guard_sm(_lead(25., 5., v_ego=0.))
    outs = [fl.plan_candidates(moving, 0., self.MPC, self.CRUISE, self.E2E) for _ in range(int(CLASSIC_GUARD_HOLD / 0.05) + 2)]
    assert self.MPC in outs[0] and outs[-1] == [self.CRUISE]

  def test_classic_ignored_when_toggle_off(self):
    out = self._fl(modes=False).plan_candidates(self._sm(True), 20., self.MPC, self.CRUISE, self.E2E)
    assert out == [self.MPC, self.CRUISE, self.E2E]

  def test_smart_red_light_stop(self):
    fl = self._fl()
    for _ in range(100):
      out = fl.plan_candidates(self._sm(False, stop=True), 20., self.MPC, self.CRUISE, self.E2E)
    assert out == [self.MPC, self.CRUISE, self.E2E]


class TestAccelProfiles:
  def _fl(self, profile):
    return ForkLongitudinal({"ForkCruiseModes": False, "ForkRedLightStops": True, "ForkAccelProfile": profile})

  def test_stock_unchanged(self):
    assert self._fl(0).limit_accel(1.9, 5., 30.) == 1.9

  def test_eco_softer_than_sport(self):
    eco = self._fl(ACCEL_PROFILE_ECO).limit_accel(2.0, 10., 30.)
    sport = self._fl(ACCEL_PROFILE_SPORT).limit_accel(2.0, 10., 30.)
    assert eco < sport <= 2.0

  def test_braking_never_limited(self):
    assert self._fl(ACCEL_PROFILE_ECO).limit_accel(-3.0, 10., 30.) == -3.0

  def test_eases_off_at_set_speed(self):
    assert self._fl(ACCEL_PROFILE_SPORT).limit_accel(1.5, 29.9, 30.) < 0.1


class TestHumanFollowing:
  def test_same_speed_unchanged(self):
    assert human_t_follow(1.45, 40., 20., 20.) == 1.45

  def test_slower_lead_never_below_floor(self):
    for d in (30., 80., 150.):
      assert human_t_follow(1.45, d, 30., 15.) >= MIN_T_FOLLOW_SLOWER_LEAD

  def test_off_returns_none(self):
    fl = ForkLongitudinal({"ForkHumanFollowing": False})
    assert fl.t_follow(NS(leadOne=NS(present=True, dRel=30., vLead=10.)), 20., 1.45, True) is None


# --- Eco braking, early coasting, adaptive following ---
from openpilot.sunnypilot.fork.longitudinal import (
  AdaptiveFollowing, TrafficCoast, cruise_min_accel, get_coast_accel, DECEL_PROFILE_ECO, DECEL_PROFILE_ECO_PLUS,
  DECEL_PROFILE_STOCK, A_CRUISE_MIN_ECO, COAST_MIN_DECEL, COAST_MIN_GAP, COAST_MIN_HEADWAY, PERSONALITY_AGGRESSIVE)

KPH = 1 / 3.6


def _lead(d, v, a=0., present=True, v_ego=None):
  v_rel = 0. if v_ego is None else v - v_ego
  return NS(present=present, dRel=d, vLead=v, vRel=v_rel, aLeadK=a)


class TestDecelProfile:
  def test_stock_unchanged(self):
    assert cruise_min_accel(DECEL_PROFILE_STOCK, 0., -0.5) == -0.5

  def test_eco_gentler(self):
    assert cruise_min_accel(DECEL_PROFILE_ECO, 0., -0.5) == A_CRUISE_MIN_ECO > -0.5

  def test_eco_plus_coasts_on_the_flat(self):
    assert cruise_min_accel(DECEL_PROFILE_ECO_PLUS, 0., -0.5) == get_coast_accel(0.)

  def test_eco_plus_downhill_still_slows(self):
    assert cruise_min_accel(DECEL_PROFILE_ECO_PLUS, -0.1, -0.5) == COAST_MIN_DECEL

  def test_eco_plus_never_harder_than_stock_uphill(self):
    assert cruise_min_accel(DECEL_PROFILE_ECO_PLUS, 0.3, -0.5) == -0.5


class TestTrafficCoast:
  def _update(self, lead, v_ego, t_follow=1.45, lead_time=6., prev=0., crash=0.):
    return TrafficCoast().update(lead, v_ego, t_follow, lead_time, 0., crash, prev)

  def test_no_lead(self):
    assert self._update(_lead(50, 20, present=False), 20) is None

  def test_far_slower_lead_left_to_stock(self):
    # 150 m back, 5 m/s closing: normal gap is ~24 s away, beyond the 6 s slider
    assert self._update(_lead(150, 20), 25) is None

  def test_slider_starts_coasting_earlier(self):
    lead = _lead(80, 22)  # 3 m/s closing, normal gap ~38 m -> ~14 s away
    assert self._update(lead, 25, lead_time=6.) is None
    floor, cap = self._update(lead, 25, lead_time=15., prev=-1.)
    assert cap == floor == get_coast_accel(0.)  # coasting: no gas, no extra braking

  def test_gentle_braking_when_rolling_is_not_enough(self):
    tc = TrafficCoast()
    floor, cap = tc.update(_lead(45, 19), 25, 1.45, 6., 0., 0., -2.)
    assert tc.phase == "brake"
    assert -1.2 < floor < get_coast_accel(0.)
    assert cap == floor

  def test_cut_in_rolls_without_braking(self):
    tc = TrafficCoast()
    floor, cap = tc.update(_lead(25, 25.5), 25, 1.45, 6., 0., 0., -1.)  # 1 s gap, lead same speed
    assert tc.phase == "cut-in"
    assert floor == cap == get_coast_accel(0.)

  def test_resumes_when_lead_pulls_away_or_gap_back(self):
    assert self._update(_lead(25, 27), 25) is None   # lead clearly faster
    assert self._update(_lead(45, 25), 25) is None   # gap back to normal

  def test_stock_when_tight(self):
    assert self._update(_lead(30, 15), 25) is None                       # TTC 3 s
    assert self._update(_lead(60, 20, a=-1.5), 25) is None               # lead braking hard
    assert self._update(_lead(COAST_MIN_GAP + COAST_MIN_HEADWAY * 25 - 1, 25), 25) is None  # below gap floor
    assert self._update(_lead(40, 0.5), 15) is None                      # lead stopped
    assert self._update(_lead(40, 20), 25, crash=1.) is None             # collision warning building
    assert self._update(_lead(20, 3), 4) is None                         # below 20 km/h
    assert self._update(_lead(50, 15), 25) is None                       # would need more than gentle braking

  def test_gas_comes_off_smoothly(self):
    floor, cap = self._update(_lead(25, 25.5), 25, prev=0.8)
    assert cap > floor and cap >= 0.8 - 0.06

  def test_simulated_cut_in_and_slower_lead_stay_clear(self):
    # point-mass check of the coasting law alone: the plan never closes in below its own floor
    for d0, v_lead, v0 in [(22., 24., 27.), (60., 18., 25.), (30., 25., 25.), (70., 15., 22.)]:
      d, v, a_prev = d0, v0, 0.
      tc = TrafficCoast()
      for _ in range(400):
        res = tc.update(_lead(d, v_lead), v, 1.45, 15., 0., 0., a_prev)
        if res is None:
          break  # stock takes over from here
        a = res[1]
        assert a <= 0. and a >= -1.2
        v = max(v + a * 0.05, 0.)
        d += (v_lead - v) * 0.05
        a_prev = a
        assert d > COAST_MIN_GAP + COAST_MIN_HEADWAY * v


class TestCandidates:
  def test_coast_only_softens_lead_candidate(self):
    fl = ForkLongitudinal({"ForkCruiseModes": True, "ForkRedLightStops": False, "ForkTrafficCoast": True, "ForkCoastLeadTime": 6})
    sm = {'modelV2': _model(25., False), 'radarState': NS(leadOne=_lead(45, 19)), 'carState': NS(standstill=False),
          'selfdriveStateSP': NS(forkClassicCruise=False), 'carControl': NS(orientationNED=[0., 0., 0.])}
    cands = fl.plan_candidates(sm, 25., (-2.0, "lead0", False), (0.3, "cruise", False), (-3.0, "e2e", True),
                               t_follow=1.45, crash_cnt=0., prev_a_target=-1.)
    accels = [c[0] for c in cands]
    assert accels[1] == 0.3          # set-speed law untouched
    assert -1.2 < accels[0] < -0.3   # MPC's late hard braking softened to the gentle plan
    assert min(accels) < 0.

  def test_off_is_stock(self):
    fl = ForkLongitudinal({"ForkCruiseModes": True, "ForkRedLightStops": False, "ForkTrafficCoast": False, "ForkCoastLeadTime": 6})
    sm = {'modelV2': _model(25., False), 'radarState': NS(leadOne=_lead(45, 19)), 'carState': NS(standstill=False),
          'selfdriveStateSP': NS(forkClassicCruise=False)}
    assert fl.plan_candidates(sm, 25., (-2.0, "lead0", False), (0.3, "cruise", False), (-3.0, "e2e", True),
                              t_follow=1.45) == [(-2.0, "lead0", False), (0.3, "cruise", False)]


class TestAdaptiveFollowing:
  def test_city_then_open_road(self):
    af = AdaptiveFollowing()
    assert af.personality(2, 40 * KPH) == PERSONALITY_AGGRESSIVE
    assert af.personality(2, 65 * KPH) == PERSONALITY_AGGRESSIVE   # hysteresis
    assert af.personality(2, 75 * KPH) == 2
    assert af.personality(2, 65 * KPH) == 2
    assert af.personality(2, 55 * KPH) == PERSONALITY_AGGRESSIVE

  def test_off_or_disengaged_keeps_choice(self):
    fl = ForkLongitudinal({"ForkAdaptiveFollowing": False})
    assert fl.personality(1, 10., True) == 1
    fl = ForkLongitudinal({"ForkAdaptiveFollowing": True, "ForkComfortLevel": 0})
    assert fl.personality(1, 10., False) == 1
    assert fl.personality(1, 10., True) == PERSONALITY_AGGRESSIVE

  def test_comfort_band_on_leaves_the_choice_alone(self):
    fl = ForkLongitudinal({"ForkAdaptiveFollowing": True, "ForkComfortLevel": 5})
    assert fl.personality(1, 10., True) == 1


from openpilot.sunnypilot.fork.longitudinal import NoLeadCoast, NO_LEAD_COAST_OVERSPEED

NO_LEAD_ONE = _lead(0., 0., present=False)
DOWNHILL = -0.06  # rad, about 6 % down: rolling alone speeds the car up a little


def _coast_sm(lead_one=NO_LEAD_ONE, pitch=0., force_decel=False, classic=False):
  return {'modelV2': _model(25., False), 'radarState': NS(leadOne=lead_one, leadTwo=NO_LEAD_ONE),
          'carState': NS(standstill=False), 'controlsState': NS(forceDecel=force_decel),
          'selfdriveStateSP': NS(forkClassicCruise=classic), 'carControl': NS(orientationNED=[0., pitch, 0.])}


def _coast_fl(on=True):
  return ForkLongitudinal({"ForkCruiseModes": True, "ForkRedLightStops": True, "ForkTrafficCoast": True, "ForkCoastLeadTime": 6,
                           "ForkNoLeadCoast": on})


def _cruise_accel(fl, sm, v_ego, v_cruise, a_cruise=-0.3, frames=60, crash_cnt=0., long_active=True):
  out = None
  for _ in range(frames):
    cands = fl.plan_candidates(sm, v_ego, (1.0, "lead0", False), (a_cruise, "cruise", False), (0.5, "e2e", False),
                               t_follow=1.45, v_cruise=v_cruise, crash_cnt=crash_cnt, long_active=long_active)
    out = [c for c in cands if c[1] == "cruise"][0][0]
  return out


class TestNoLeadCoast:
  def test_downhill_rolls_instead_of_braking(self):
    out = _cruise_accel(_coast_fl(), _coast_sm(pitch=DOWNHILL), 25., 24.9)
    assert out > 0.   # no braking: it rolls on

  def test_flat_road_rolls_at_drag(self):
    out = _cruise_accel(_coast_fl(), _coast_sm(), 25., 24.8, a_cruise=-0.5)
    assert -0.35 < out < -0.25   # drag only, no braking beyond it

  def test_off_is_stock(self):
    assert _cruise_accel(_coast_fl(on=False), _coast_sm(pitch=DOWNHILL), 25., 24.9) == -0.3

  def test_not_engaged_is_stock(self):
    assert _cruise_accel(_coast_fl(), _coast_sm(pitch=DOWNHILL), 25., 24.9, long_active=False) == -0.3

  def test_eases_off_braking_gradually(self):
    fl = _coast_fl()
    first = _cruise_accel(fl, _coast_sm(pitch=DOWNHILL), 25., 24.8, frames=1)
    assert first <= -0.3 + 0.5 * 0.05 + 1e-6

  def test_well_over_set_speed_does_not_start(self):
    assert _cruise_accel(_coast_fl(), _coast_sm(pitch=DOWNHILL), 25., 24.5) == -0.3

  def test_close_car_keeps_braking(self):
    for lead in (_lead(40., 25.), _lead(20., 30.), _lead(150., 0.), _lead(100., 10.)):
      # 1.6 s gap, under 25 m, stopped car far ahead, closing within 8 s
      assert _cruise_accel(_coast_fl(), _coast_sm(lead_one=lead, pitch=DOWNHILL), 25., 24.9) == -0.3

  def test_far_car_allows_coasting(self):
    assert _cruise_accel(_coast_fl(), _coast_sm(lead_one=_lead(120., 27.), pitch=DOWNHILL), 25., 24.9) > 0.

  def test_hazards_keep_braking(self):
    assert _cruise_accel(_coast_fl(), _coast_sm(pitch=DOWNHILL, force_decel=True), 25., 24.9) == -0.3
    assert _cruise_accel(_coast_fl(), _coast_sm(pitch=DOWNHILL), 25., 24.9, crash_cnt=1.) == -0.3
    fl = _coast_fl()
    sm = _coast_sm(pitch=DOWNHILL)
    sm['modelV2'] = _model(25., True)   # red light ahead
    assert _cruise_accel(fl, sm, 25., 24.9) == -0.3

  def test_overspeed_limit_and_lowered_set_speed(self):
    fl = _coast_fl()
    assert _cruise_accel(fl, _coast_sm(pitch=DOWNHILL), 25., 24.9) > 0.
    assert _cruise_accel(fl, _coast_sm(pitch=DOWNHILL), 24.9 + NO_LEAD_COAST_OVERSPEED + 0.1, 24.9) == -0.3
    # back under the limit but still well over the set speed: stays off until near the set speed again
    assert _cruise_accel(fl, _coast_sm(pitch=DOWNHILL), 24.9 + 0.9, 24.9) == -0.3
    assert _cruise_accel(fl, _coast_sm(pitch=DOWNHILL), 25., 24.9) > 0.
    fl = _coast_fl()
    _cruise_accel(fl, _coast_sm(pitch=DOWNHILL), 25., 24.9)
    assert _cruise_accel(fl, _coast_sm(pitch=DOWNHILL), 25., 23.9, frames=1) == -0.3   # set speed lowered

  def test_never_touches_lead_or_red_light_candidates(self):
    fl = _coast_fl()
    sm = _coast_sm(pitch=DOWNHILL)
    for _ in range(40):
      cands = fl.plan_candidates(sm, 25., (-0.8, "lead0", False), (-0.3, "cruise", False), (-2.0, "e2e", True),
                                 t_follow=1.45, v_cruise=24.9, long_active=True)
    assert cands[0] == (-0.8, "lead0", False)

  def test_classic_cruise_rolls_too(self):
    out = _cruise_accel(_coast_fl(), _coast_sm(pitch=DOWNHILL, classic=True), 25., 24.9)
    assert out > 0.

  def test_hazard_static(self):
    assert NoLeadCoast.hazard(_lead(30., 0.5), 25.)
    assert not NoLeadCoast.hazard(_lead(0., 0., present=False), 25.)

  def test_long_downhill_stays_within_limit(self):
    fl = _coast_fl()
    sm = _coast_sm(pitch=-0.1)   # steep: rolling alone gains about 0.26 m/s^2
    v_cruise, v, a_cruise = 25., 25., 0.
    top = v
    for _ in range(20 * 120):
      a_cruise = float(np.clip(v_cruise - v, -0.3, 0.5))
      cands = fl.plan_candidates(sm, v, (2.0, "lead0", False), (a_cruise, "cruise", False), (0.5, "e2e", False),
                                 t_follow=1.45, v_cruise=v_cruise, long_active=True)
      v += min(c[0] for c in cands) * 0.05
      top = max(top, v)
    assert top < v_cruise + NO_LEAD_COAST_OVERSPEED + 0.3
    assert top > v_cruise + 0.5   # it did let the car roll faster

  def test_downhill_roll_survives_acceleration_profile(self):
    # the acceleration profile eases off to 0 at the set speed; that must not hold the car back while coasting
    for profile in (ACCEL_PROFILE_ECO, 2, ACCEL_PROFILE_SPORT):
      fl = ForkLongitudinal({"ForkCruiseModes": True, "ForkRedLightStops": True, "ForkTrafficCoast": True,
                             "ForkCoastLeadTime": 6, "ForkNoLeadCoast": True, "ForkAccelProfile": profile})
      sm = _coast_sm(pitch=-0.1)
      v_cruise, v = 25., 25.
      top = v
      for _ in range(20 * 120):
        a_cruise = float(np.clip(v_cruise - v, -0.3, 0.5))
        cands = fl.plan_candidates(sm, v, (2.0, "lead0", False), (a_cruise, "cruise", False), (0.5, "e2e", False),
                                   t_follow=1.45, v_cruise=v_cruise, long_active=True)
        v += fl.limit_accel(min(c[0] for c in cands), v, v_cruise) * 0.05
        top = max(top, v)
      assert v_cruise + 0.5 < top < v_cruise + NO_LEAD_COAST_OVERSPEED + 0.3

  def test_profile_still_caps_pull_away_without_coasting(self):
    fl = ForkLongitudinal({"ForkNoLeadCoast": False, "ForkAccelProfile": ACCEL_PROFILE_ECO})
    assert fl.limit_accel(0.4, 25., 25.) == 0.
