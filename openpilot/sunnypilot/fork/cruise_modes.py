"""
Camry fork: smart and classic cruise, switched with the steering wheel
distance button (param ForkCruiseModes).

Both modes drop Autospeed (the driving model's own speed request), so the
set speed is the cruising speed.

- Smart cruise (what every engagement starts in): holds the set speed and slows
  for the car ahead. Red-light and stop-sign stops follow ForkRedLightStops.
- Classic cruise: holds the set speed and does not slow for traffic; the
  driver handles the car ahead. The comma keeps steering, the forward
  collision warning still sounds, and the brake pedal still disengages.

Holding the distance button for HOLD_TIME switches mode, like the Camry's own
cruise. A short press still changes the following distance. Classic cruise
can only be picked above MIN_CLASSIC_KPH, and it drops back to smart below
DROP_CLASSIC_KPH, so the comma never pulls away from a stop without
watching the car ahead.
"""
from openpilot.common.constants import CV

HOLD_TIME = 1.0          # s the distance button is held to switch mode
MIN_CLASSIC_KPH = 30.0   # classic cruise can be picked from this speed
DROP_CLASSIC_KPH = 25.0  # below this, classic falls back to smart

# what update() reports
SWITCHED_CLASSIC = "classic"
SWITCHED_SMART = "smart"
CLASSIC_UNAVAILABLE = "classicUnavailable"


class CruiseModes:
  def __init__(self):
    self.classic = False
    self._press_start: float | None = None
    self._press_used = False

  def reset(self) -> None:
    self.classic = False
    self._press_start = None
    self._press_used = False

  def update(self, gap_presses: list[bool], v_ego: float, now: float, enabled: bool) -> tuple[str | None, bool]:
    """gap_presses: distance-button events this frame, True for press and False for release.

    Returns (what changed or None, whether this frame's distance-button release was used for a mode switch).

    When the second value is True the caller skips the usual following-distance change for that release.
    """
    if not enabled:
      self.reset()
      return None, False

    used_release = False
    for pressed in gap_presses:
      if pressed:
        self._press_start = now
        self._press_used = False
      else:
        used_release = self._press_used
        self._press_start = None
        self._press_used = False

    change = None
    if self._press_start is not None and not self._press_used and now - self._press_start >= HOLD_TIME:
      self._press_used = True
      if self.classic:
        self.classic = False
        change = SWITCHED_SMART
      elif v_ego * CV.MS_TO_KPH >= MIN_CLASSIC_KPH:
        self.classic = True
        change = SWITCHED_CLASSIC
      else:
        change = CLASSIC_UNAVAILABLE

    if self.classic and v_ego * CV.MS_TO_KPH < DROP_CLASSIC_KPH:
      self.classic = False
      change = SWITCHED_SMART

    return change, used_release
