"""
Camry fork: which cruise mode is on, for the corner of the driving screen (param ForkCruiseModeDisplay).

Smart and classic cruise (sunnypilot/fork/cruise_modes.py) only exist while ForkCruiseModes is on and cruise is
engaged; every engagement starts in smart. So the indicator shows:
  engaged, smart          SMART    (white)
  engaged, classic        CLASSIC  (amber, like the top CLASSIC CRUISE label)
  main button on, no set  SMART    (dim: what the next engagement starts in)
  main button off         OFF      (dim)
With ForkCruiseModes off, cruise is stock sunnypilot and nothing is shown.
"""
from typing import NamedTuple

SMART, CLASSIC, READY, OFF = "smart", "classic", "ready", "off"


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
