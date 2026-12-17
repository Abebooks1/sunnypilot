"""
Camry fork: chime when the speed limit changes (param ForkSpeedLimitChime).

Works with whatever source sunnypilot's speed limit resolver has (map data from OpenStreetMap on
this car, since the Camry has no Road Sign Assist). A new limit has to stay the same for about a
second before it chimes, and the same limit coming back after a gap doesn't chime again.
"""
from openpilot.common.constants import CV
from openpilot.common.realtime import DT_MDL

DEBOUNCE_TIME = 1.0  # s
MIN_CHANGE = 1.0 * CV.KPH_TO_MS


class SpeedLimitChime:
  def __init__(self, dt: float = DT_MDL):
    self.dt = dt
    self.announced = 0.
    self.candidate = 0.
    self.candidate_time = 0.

  def update(self, enabled: bool, speed_limit: float) -> bool:
    """speed_limit in m/s, 0 when unknown. Returns True on the frame that should chime."""
    if not enabled or speed_limit <= 0.:
      self.candidate, self.candidate_time = 0., 0.
      return False

    if abs(speed_limit - self.candidate) >= MIN_CHANGE:
      self.candidate, self.candidate_time = speed_limit, 0.
      return False

    self.candidate_time += self.dt
    if self.candidate_time >= DEBOUNCE_TIME and abs(self.candidate - self.announced) >= MIN_CHANGE:
      self.announced = self.candidate
      return True
    return False
