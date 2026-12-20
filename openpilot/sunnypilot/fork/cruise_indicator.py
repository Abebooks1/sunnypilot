"""
Camry fork: which cruise mode is on, for the corner of the driving screen (param ForkCruiseModeDisplay).

Smart and classic cruise (sunnypilot/fork/cruise_modes.py) can be picked whenever the car is on, with the cruise main
button on or off, and the choice is remembered. So the indicator always shows the mode:
  smart                   SMART    (white)
  classic                 CLASSIC  (amber)
  caption "cruise" while engaged, "cruise ready" with the main button on and no speed set, "cruise off" with the
  main button off (then the mode is drawn dim: it's what cruise will start in). With the main button off and
  nudge-only lane keeping ready (sunnypilot/fork/nudge_lane_keep.py nudge_armed), the caption reads "lane nudge",
  and "nudging" while a nudge steers: the silent nudges' only cue.
With ForkCruiseModes off, cruise is stock sunnypilot and nothing is shown.

While the distance button is down, the screen also fills a bar over HOLD_TIME, so it's plain whether the car reports the
hold at all (gap_button_down). A mode switch highlights the indicator for HIGHLIGHT_TIME. A tap on the indicator
switches the mode too (the screen bumps ForkCruiseModeTap; selfdrived switches and saves it).
"""
from typing import NamedTuple

from openpilot.sunnypilot.fork.cruise_modes import HOLD_TIME
from openpilot.sunnypilot.fork.nudge_lane_keep import nudge_armed

SMART, CLASSIC = "smart", "classic"
GAP_ADJUST_CRUISE = 11   # car.capnp CarState.ButtonEvent.Type.gapAdjustCruise
HIGHLIGHT_TIME = 2.0     # s


class CruiseIndicator(NamedTuple):
  caption: str
  value: str
  kind: str
  dim: bool = False   # main button off: the mode cruise will start in


def cruise_indicator(cruise_modes_on: bool, enabled: bool, main_on: bool, classic: bool,
                     nudge_ready: bool = False, nudging: bool = False) -> CruiseIndicator | None:
  if not cruise_modes_on:
    return None
  if enabled:
    caption = "cruise"
  elif main_on:
    caption = "cruise ready"
  else:
    caption = ("nudging" if nudging else "lane nudge") if nudge_ready else "cruise off"
  dim = not (enabled or main_on)
  if classic:
    return CruiseIndicator(caption, "CLASSIC", CLASSIC, dim)
  return CruiseIndicator(caption, "SMART", SMART, dim)


def next_tap_value(current) -> int:
  """What the screen writes to ForkCruiseModeTap for one tap: any change asks selfdrived to switch once."""
  try:
    n = int(current or 0)
  except (TypeError, ValueError):
    n = 0
  return (n + 1) % 1_000_000


def indicator_from_sm(sm, cruise_modes_on: bool, nudge_toggle_on: bool = False) -> CruiseIndicator | None:
  """Reads selfdriveState.enabled, carState.cruiseState.available and .vEgo, selfdriveStateSP.forkClassicCruise and
  .mads.active, and carControl.latActive."""
  try:
    enabled = bool(sm.valid['selfdriveState'] and sm['selfdriveState'].enabled)
    main_on = bool(sm.valid['carState'] and sm['carState'].cruiseState.available)
    classic = bool(sm.valid['selfdriveStateSP'] and sm['selfdriveStateSP'].forkClassicCruise)
  except (KeyError, AttributeError):
    return None
  nudge_ready = nudging = False
  try:
    if nudge_toggle_on and sm.valid['carState'] and sm.valid['selfdriveStateSP']:
      nudge_ready = nudge_armed(True, bool(sm['selfdriveStateSP'].mads.active), main_on or enabled, float(sm['carState'].vEgo))
      nudging = nudge_ready and bool(sm.valid['carControl'] and sm['carControl'].latActive)
  except (KeyError, AttributeError, TypeError, ValueError):
    nudge_ready = nudging = False
  return cruise_indicator(cruise_modes_on, enabled, main_on, classic, nudge_ready, nudging)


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
    """Returns (hold progress 0..1 while the button is down, else None; highlight on)."""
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
