"""
Camry fork: which cruise mode is on, for the corner of the driving screen (param ForkCruiseModeDisplay).

Smart and classic cruise (sunnypilot/fork/cruise_modes.py) can be picked whenever the cruise main button is on, and the
choice is remembered. So the indicator shows the chosen mode while the main button is on:
  smart                   SMART    (white)
  classic                 CLASSIC  (amber, like the top CLASSIC CRUISE label)
  caption "cruise" while engaged, "cruise ready" with the main button on and no speed set
  main button off         OFF      (dim)
With ForkCruiseModes off, cruise is stock sunnypilot and nothing is shown.

While the distance button is down with the main button on, the screen also fills a bar over HOLD_TIME, so it's plain whether
the car reports the hold at all (gap_button_down). A mode switch highlights the indicator for HIGHLIGHT_TIME.
"""
from typing import NamedTuple

from openpilot.sunnypilot.fork.cruise_modes import HOLD_TIME

SMART, CLASSIC, OFF = "smart", "classic", "off"
GAP_ADJUST_CRUISE = 11   # car.capnp CarState.ButtonEvent.Type.gapAdjustCruise
HIGHLIGHT_TIME = 2.0     # s


class CruiseIndicator(NamedTuple):
  caption: str
  value: str
  kind: str


def cruise_indicator(cruise_modes_on: bool, enabled: bool, main_on: bool, classic: bool) -> CruiseIndicator | None:
  if not cruise_modes_on:
    return None
  if enabled or main_on:
    caption = "cruise" if enabled else "cruise ready"
    return CruiseIndicator(caption, "CLASSIC", CLASSIC) if classic else CruiseIndicator(caption, "SMART", SMART)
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
    """Returns (hold progress 0..1 while the button is down with the main button on, else None; highlight on)."""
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
