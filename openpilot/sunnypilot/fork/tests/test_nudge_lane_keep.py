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
