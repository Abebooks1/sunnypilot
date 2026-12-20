"""
Camry fork: smart and classic cruise, switched with the steering wheel
distance button (param ForkCruiseModes).

Both modes drop Autospeed (the driving model's own speed request), so the
set speed is the cruising speed.

- Smart cruise: holds the set speed and slows for the car ahead. Red-light and
  stop-sign stops follow ForkRedLightStops.
- Classic cruise: holds the set speed and does not slow for traffic; the
  driver handles the car ahead. The comma keeps steering, the forward
  collision warning still sounds, the brake pedal still disengages, and the
  stopped-car guard in sunnypilot/fork/longitudinal.py (ClassicGuard) still
  brakes for a car that is stopped close ahead or about to be hit.

Holding the distance button for HOLD_TIME switches mode, like the Camry's own
cruise. A short press still changes the following distance (no double tap: the
user asked for the long press only). Tapping the mode label at the bottom left
of the driving screen switches too (toggle(), asked by the screen through param
ForkCruiseModeTap). Switching works whenever the car is on with openpilot
longitudinal: cruise main button on or off, engaged or not, with or without a
set speed, at any speed. With the main button off this needs the car to report
the distance button; the screen's hold bar shows whether it does. The choice is
remembered (param ForkCruiseClassic, saved by selfdrived) across engagements,
drives and restarts.

Optional classic minimum speed (ForkClassicMinSpeedOn, off by default, and
ForkClassicMinSpeed in km/h): with classic chosen, smart runs below that speed
and classic comes back by itself once the car is CLASSIC_MIN_SPEED_HYST above
it. The chosen (remembered) mode stays classic; `classic` is the mode actually
running and `chosen_classic` the driver's choice. With smart chosen nothing
switches.
"""
HOLD_TIME = 1.0          # s the distance button is held to switch mode
CLASSIC_MIN_SPEED_DEFAULT = 30  # km/h, when the optional minimum speed is turned on
CLASSIC_MIN_SPEED_MIN, CLASSIC_MIN_SPEED_MAX, CLASSIC_MIN_SPEED_STEP = 10, 180, 5  # 180 = the fork's top cruise speed
CLASSIC_MIN_SPEED_HYST = 5.     # km/h above the minimum before classic comes back

# what update() reports
SWITCHED_CLASSIC = "classic"
SWITCHED_SMART = "smart"


class CruiseModes:
  def __init__(self, classic: bool = False):
    self.chosen_classic = bool(classic)   # the driver's choice, remembered
    self.below_min_speed = False          # optional minimum speed: smart runs for now
    self._press_start: float | None = None
    self._press_used = False

  def clear_presses(self) -> None:
    """Forget a press in progress; the chosen mode stays."""
    self._press_start = None
    self._press_used = False

  @property
  def classic(self) -> bool:
    """The mode actually running (what the planner and the screen use)."""
    return self.chosen_classic and not self.below_min_speed

  def apply_min_speed(self, v_ego_kph: float, min_speed_kph: float | None) -> str | None:
    """Optional classic minimum speed. Returns SWITCHED_SMART / SWITCHED_CLASSIC when the running mode changes by itself."""
    before = self.classic
    if min_speed_kph is None:
      self.below_min_speed = False
    elif self.below_min_speed:
      self.below_min_speed = v_ego_kph < min_speed_kph + CLASSIC_MIN_SPEED_HYST
    else:
      self.below_min_speed = v_ego_kph < min_speed_kph
    if self.classic != before:
      return SWITCHED_CLASSIC if self.classic else SWITCHED_SMART
    return None

  def _switch(self) -> str:
    self.chosen_classic = not self.chosen_classic
    return SWITCHED_CLASSIC if self.chosen_classic else SWITCHED_SMART

  def toggle(self, available: bool) -> str | None:
    """A tap on the screen's mode label. Returns what changed, or None when switching isn't possible."""
    return self._switch() if available else None

  def update(self, gap_presses: list[bool], now: float, available: bool) -> tuple[str | None, bool]:
    """gap_presses: distance-button events this frame, True for press and False for release.
    available: switching is possible (toggle on, openpilot longitudinal; the cruise main button may be on or off).

    Returns (what changed or None, whether this frame's distance-button release ended a hold that switched mode).
    When the second value is True the caller skips the usual following-distance change for that release.
    """
    if not available:
      self.clear_presses()
      return None, False

    change = None
    used_release = False
    for pressed in gap_presses:
      if pressed:
        self._press_start = now
        self._press_used = False
      else:
        used_release = self._press_used
        self._press_start = None
        self._press_used = False

    if self._press_start is not None and not self._press_used and now - self._press_start >= HOLD_TIME:
      self._press_used = True
      change = self._switch()

    return change, used_release


def classic_min_speed(enabled, value) -> float | None:
  """The minimum speed in km/h, or None when the option is off. Bad values fall back to the default, clipped to the range."""
  if not enabled:
    return None
  try:
    v = int(value)
  except (TypeError, ValueError):
    v = CLASSIC_MIN_SPEED_DEFAULT
  return float(min(max(v, CLASSIC_MIN_SPEED_MIN), CLASSIC_MIN_SPEED_MAX))
