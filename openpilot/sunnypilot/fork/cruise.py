"""Fork: higher top cruise speed (param ForkHighCruise)."""
from openpilot.common.constants import CV

V_CRUISE_MAX_STOCK = 145  # km/h
V_CRUISE_MAX_FORK = 180  # km/h, the Camry's own cruise top set speed


def v_cruise_max(high_cruise: bool) -> int:
  return V_CRUISE_MAX_FORK if high_cruise else V_CRUISE_MAX_STOCK


def max_ctrl_speed(high_cruise: bool) -> float:
  # same margin as opendbc's MAX_CTRL_SPEED, (V_CRUISE_MAX + 4) km/h
  return (v_cruise_max(high_cruise) + 4) * CV.KPH_TO_MS
