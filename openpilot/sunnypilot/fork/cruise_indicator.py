"""
Camry fork: which cruise mode is on, for the corner of the driving screen (param ForkCruiseModeDisplay).

Smart and classic cruise (sunnypilot/fork/cruise_modes.py) only exist while ForkCruiseModes is on and cruise is
engaged; every engagement starts in smart. So the indicator shows:
  engaged, smart          SMART    (white)
  engaged, classic        CLASSIC  (amber, like the top CLASSIC CRUISE label)
  main button on, no set  SMART    (dim: what the next engagement starts in)
  main button off         OFF      (dim)
With ForkCruiseModes off, cruise is stock sunnypilot and nothing is shown.

While the distance button is down with cruise engaged, the screen also fills a bar over HOLD_TIME, so it's plain whether
the car reports the hold at all (gap_button_down). A mode switch highlights the indicator for HIGHLIGHT_TIME.
"""
from typing import NamedTuple

from openpilot.sunnypilot.fork.cruise_modes import HOLD_TIME

SMART, CLASSIC, READY, OFF = "smart", "classic", "ready", "off"
GAP_ADJUST_CRUISE = 11   # car.capnp CarState.ButtonEvent.Type.gapAdjustCruise
HIGHLIGHT_TIME = 2.0     # s


class CruiseIndicator(NamedTuple):
  caption: str
  value: str
  kind: str


def cruise_indicator(cruise_modes_on: bool, enabled: bool, main_on: bool, classic: bool) -> CruiseIndicator | None:
  if not cruise_modes_on:
    return None
  if enabled:
    return CruiseIndicator("cruise", "CLASSIC", CLASSIC) if classic else CruiseIndicator("cruise", "SMART", SMART)
  if main_on:
    return CruiseIndicator("cruise ready", "SMART", READY)
  return CruiseIndicator("cruise", "OFF", OFF)


def indicator_from_sm(sm, cruise_modes_on: bool) -> CruiseIndicator | None:
  """Reads selfdriveState.enabled, carState.cruiseState.available and selfdriveStateSP.forkClassicCruise."""
  try:
    enabled = bool(sm.valid['selfdriveState'] and sm['selfdriveState'].enabled)
    main_on = bool(sm.valid['carState'] and sm['carState'].cruiseState.available)
    classic = bool(sm.valid['selfdriveStateSP'] and sm['selfdriveStateSP'].forkClassicCruise)
  except (KeyError, AttributeError):
    return None
  return cruise_indicator(cruise_modes_on, enabled, main_on, classic)


def gap_button_down(sm) -> bool:
  """The distance button is down right now (selfdriveStateSP.buttonsPressed, kept by selfdrived from carState.buttonEvents)."""
  try:
    return bool(sm.valid['selfdriveStateSP'] and sm['selfdriveStateSP'].buttonsPressed & (1 << GAP_ADJUST_CRUISE))
  except (KeyError, AttributeError, TypeError):
    return False


class CueTracker:
  """Times the hold bar and the highlight after a switch, from what the screen sees each frame."""
  def __init__(self):
    self._down_since: float | None = None
    self._prev_kind: str | None = None
    self._switched_at = -1e9

  def update(self, ind: CruiseIndicator | None, button_down: bool, now: float) -> tuple[float | None, bool]:
    """Returns (hold progress 0..1 while the button is down with cruise engaged, else None; highlight on)."""
    kind = ind.kind if ind is not None else None
    if kind in (SMART, CLASSIC) and self._prev_kind in (SMART, CLASSIC) and kind != self._prev_kind:
      self._switched_at = now
    self._prev_kind = kind

    progress = None
    if button_down and kind in (SMART, CLASSIC):
      if self._down_since is None:
        self._down_since = now
      progress = min((now - self._down_since) / HOLD_TIME, 1.)
    else:
      self._down_since = None
    return progress, now - self._switched_at < HIGHLIGHT_TIME
