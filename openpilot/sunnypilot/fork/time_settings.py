"""
Camry fork: the two time settings set in tenths of a second.

  ForkFollowGap      following time gap to the car ahead that smart cruise keeps, 0.1 to 10.0 s.
                     0 (shown as "auto") keeps the gap the distance button picks, with adaptive following as before.
  ForkCoastLeadTime  early coasting starts this long before the normal gap to a slower car is reached, 0.1 to 10.0 s.

Both are FLOAT params. Values are kept on the 0.1 s grid: anything read is rounded to the nearest tenth and clipped to
the range, so a stray value can never reach the planner. Kept free of other imports so the settings file process and the
comma's settings page can use it without pulling in the planner.
"""
import math

TIME_STEP = 0.1  # s

FOLLOW_GAP_MIN, FOLLOW_GAP_MAX = 0.1, 10.0  # s
FOLLOW_GAP_AUTO = 0.0                        # param value meaning "auto": the distance button's gap, as before
FOLLOW_GAP_AUTO_WORD = "auto"

COAST_LEAD_TIME_MIN, COAST_LEAD_TIME_MAX, COAST_LEAD_TIME_DEFAULT = 0.1, 10.0, 6.0  # s


def snap(value, low: float, high: float) -> float:
  """Nearest tenth of a second, inside low..high."""
  tenths = round(float(value) / TIME_STEP)
  tenths = min(max(tenths, round(low / TIME_STEP)), round(high / TIME_STEP))
  return round(tenths * TIME_STEP, 1)


def coast_lead_time(value) -> float:
  """ForkCoastLeadTime as read from params (None, text or a number) -> seconds on the grid."""
  try:
    v = float(value)
  except (TypeError, ValueError):
    return COAST_LEAD_TIME_DEFAULT
  if not math.isfinite(v):
    return COAST_LEAD_TIME_DEFAULT
  return snap(v, COAST_LEAD_TIME_MIN, COAST_LEAD_TIME_MAX)


def follow_gap(value) -> float | None:
  """ForkFollowGap as read from params -> the fixed gap in seconds, or None for auto (also for anything unreadable)."""
  try:
    v = float(value)
  except (TypeError, ValueError):
    return None
  if not math.isfinite(v) or v < FOLLOW_GAP_MIN - TIME_STEP / 2:
    return None
  return snap(v, FOLLOW_GAP_MIN, FOLLOW_GAP_MAX)


def show_seconds(value: float) -> str:
  """6.0 -> "6.0", 0.1 -> "0.1": always one decimal, as the settings file and the screens write it."""
  return f"{round(float(value), 1):.1f}"


FINE_STEP, COARSE_STEP = 0.1, 1.0  # s per tap on the comma's settings page


def tap_step(value: float, x_fraction: float, low: float, high: float, auto: bool = False) -> float:
  """The value after a tap on the comma's settings page at x_fraction across the button (0 = left edge, 1 = right edge).
  Right half raises, left half lowers; 0.1 s in the middle half, 1 s on the outer quarters. Stops at the ends.
  With auto, the value 0 ("auto") sits one step below low: lowering from low goes to auto, raising from auto starts at
  the step size."""
  step = COARSE_STEP if x_fraction < 0.25 or x_fraction > 0.75 else FINE_STEP
  up = x_fraction >= 0.5
  if auto and value < low - TIME_STEP / 2:
    return snap(step, low, high) if up else 0.0
  new = round(value + (step if up else -step), 1)
  if auto and new < low - TIME_STEP / 2:
    return 0.0 if value <= low + TIME_STEP / 2 else low  # the lowest value first, then auto
  return snap(new, low, high)
