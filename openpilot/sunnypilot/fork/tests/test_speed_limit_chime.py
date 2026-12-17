from openpilot.common.constants import CV
from openpilot.sunnypilot.fork.speed_limit_chime import SpeedLimitChime, DEBOUNCE_TIME


def _feed(chime, limit_kph, seconds, enabled=True):
  n = int(seconds / chime.dt)
  return sum(chime.update(enabled, limit_kph * CV.KPH_TO_MS) for _ in range(n))


class TestSpeedLimitChime:
  def test_chimes_once_per_change(self):
    c = SpeedLimitChime()
    assert _feed(c, 80, 5) == 1
    assert _feed(c, 120, 5) == 1
    assert _feed(c, 120, 5) == 0

  def test_debounced(self):
    c = SpeedLimitChime()
    assert _feed(c, 80, DEBOUNCE_TIME / 2) == 0

  def test_gap_with_same_limit_is_quiet(self):
    c = SpeedLimitChime()
    _feed(c, 80, 3)
    _feed(c, 0, 3)
    assert _feed(c, 80, 3) == 0

  def test_off(self):
    c = SpeedLimitChime()
    assert _feed(c, 80, 5, enabled=False) == 0
