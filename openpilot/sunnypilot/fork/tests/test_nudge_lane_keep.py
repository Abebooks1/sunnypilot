from types import SimpleNamespace as NS

import numpy as np

from openpilot.sunnypilot.fork.nudge_lane_keep import NudgeLaneKeep, MAX_ACTIVE_TIME

X = np.linspace(0., 50., 33)


def _model(offset, prob=0.9, width=3.6):
  # offset > 0: car is right of lane centre, so the right line is closer
  left = -(width / 2) - offset
  right = width / 2 - offset
  lines = [NS(x=X.tolist(), y=[-5.4 - offset] * len(X)), NS(x=X.tolist(), y=[left] * len(X)),
           NS(x=X.tolist(), y=[right] * len(X)), NS(x=X.tolist(), y=[5.4 - offset] * len(X))]
  return NS(laneLines=lines, laneLineProbs=[0.5, prob, prob, 0.5])


def _cs(**kw):
  d = {'vEgo': 25., 'leftBlinker': False, 'rightBlinker': False, 'steeringPressed': False}
  d.update(kw)
  return NS(**d)


class TestNudgeLaneKeep:
  def test_centered_no_nudge(self):
    n = NudgeLaneKeep()
    assert not any(n.should_nudge(_model(0.), _cs()) for _ in range(300))

  def test_drift_triggers_then_releases_when_centered(self):
    n = NudgeLaneKeep()
    assert n.should_nudge(_model(0.75), _cs())
    # still drifting: stays on
    assert all(n.should_nudge(_model(0.6), _cs()) for _ in range(50))
    # back in the centre after the minimum time: lets go
    out = [n.should_nudge(_model(0.05), _cs()) for _ in range(150)]
    assert out[0] and not out[-1]

  def test_never_longer_than_max(self):
    n = NudgeLaneKeep()
    out = [n.should_nudge(_model(0.75), _cs()) for _ in range(int(MAX_ACTIVE_TIME / n.dt) + 50)]
    assert all(out[:int(MAX_ACTIVE_TIME / n.dt) - 1])
    assert not any(out[int(MAX_ACTIVE_TIME / n.dt) + 2:])  # pauses after the longest nudge

  def test_driver_intent_wins(self):
    n = NudgeLaneKeep()
    assert not n.should_nudge(_model(0.75), _cs(rightBlinker=True))
    assert not n.should_nudge(_model(0.75), _cs())  # blinker cooldown
    n2 = NudgeLaneKeep()
    assert n2.should_nudge(_model(0.75), _cs())
    assert not n2.should_nudge(_model(0.75), _cs(steeringPressed=True))

  def test_low_speed_or_no_lines(self):
    n = NudgeLaneKeep()
    assert not n.should_nudge(_model(0.75), _cs(vEgo=5.))
    assert not n.should_nudge(_model(0.75, prob=0.1), _cs())

  def test_works_from_20_kph(self):
    assert NudgeLaneKeep().should_nudge(_model(0.75), _cs(vEgo=21 / 3.6))
    assert not NudgeLaneKeep().should_nudge(_model(0.75), _cs(vEgo=19 / 3.6))


class TestNudgeMode:
  """Nudge-only lane keeping only with the cruise main button fully off; main button on = stock MADS centring."""
  @staticmethod
  def _cs(main_on):
    return NS(cruiseState=NS(available=main_on))

  def test_main_off_nudges(self):
    from openpilot.sunnypilot.fork.nudge_lane_keep import nudge_mode
    assert nudge_mode(True, True, self._cs(False), False)

  def test_main_on_without_set_speed_centres(self):
    from openpilot.sunnypilot.fork.nudge_lane_keep import nudge_mode
    assert not nudge_mode(True, True, self._cs(True), False)

  def test_engaged_centres(self):
    from openpilot.sunnypilot.fork.nudge_lane_keep import nudge_mode
    assert not nudge_mode(True, True, self._cs(True), True)
    assert not nudge_mode(True, True, self._cs(False), True)

  def test_toggle_off_or_mads_off(self):
    from openpilot.sunnypilot.fork.nudge_lane_keep import nudge_mode
    assert not nudge_mode(False, True, self._cs(False), False)
    assert not nudge_mode(True, False, self._cs(False), False)


class TestNudgeModeMonitoring:
  """Driver monitoring is quiet only in nudge mode (main button off); main button on without a set speed is stock."""
  @staticmethod
  def _op_engaged(main_on, sd_enabled=False, lat_active=True, toggle=True):
    from openpilot.selfdrive.monitoring.policy import DriverMonitoring
    dm = DriverMonitoring()
    dm.fork_nudge_lane_keep = toggle
    seen = {}
    dm._set_pose_strictness = lambda **k: None
    dm._update_states = lambda **k: seen.setdefault('states', k['op_engaged'])
    dm._update_events = lambda **k: seen.setdefault('events', k['op_engaged'])
    sm = {
      'carState': NS(vEgo=25., cruiseState=NS(available=main_on), gearShifter=0, steeringPressed=False, gasPressed=False,
                     steeringAngleDeg=0.),
      'selfdriveState': NS(enabled=sd_enabled),
      'carControl': NS(latActive=lat_active),
      'modelV2': NS(meta=NS(disengagePredictions=NS(brakeDisengageProbs=[0.]))),
      'extrinsicsCalibration': NS(rpyCalib=[0., 0., 0.]),
      'driverStateV2': NS(),
    }
    dm.run_step(sm)
    assert seen['states'] == seen['events']
    return seen['events']

  def test_main_off_quiet(self):
    assert self._op_engaged(main_on=False) is False

  def test_main_on_no_set_speed_counts(self):
    assert self._op_engaged(main_on=True) is True

  def test_toggle_off_counts(self):
    assert self._op_engaged(main_on=False, toggle=False) is True
