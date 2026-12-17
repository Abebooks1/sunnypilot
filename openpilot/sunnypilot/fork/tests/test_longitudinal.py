from types import SimpleNamespace as NS

import numpy as np

from openpilot.selfdrive.modeld.constants import ModelConstants
from openpilot.sunnypilot.fork.longitudinal import ForkLongitudinal, StopLightDetector, ACCEL_PROFILE_ECO, ACCEL_PROFILE_SPORT, \
  MIN_T_FOLLOW_SLOWER_LEAD, human_t_follow

T = np.array(ModelConstants.T_IDXS)
NO_LEAD = NS(leadOne=NS(status=False, dRel=0., vLead=0., aLeadK=0.))
STOPPED_LEAD = NS(leadOne=NS(status=True, dRel=20., vLead=0., aLeadK=0.))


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
    assert fl.t_follow(NS(leadOne=NS(status=True, dRel=30., vLead=10.)), 20., 1.45, True) is None
