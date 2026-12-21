"""
Camry fork: the speed the car's own dash shows, so the car-ahead radar speed reads on the same scale (display only).

openpilot's own speed (carState.vEgo) and the radar's car-ahead speed (radard: radar relative speed + vEgo) are true
road speeds from the wheel sensors. Toyota's dash deliberately reads higher than that, and the comma screen also shows
a raised figure (carState.vEgoCluster = vEgo x 1.015 in opendbc). So while following a car at a steady gap, the radar
correctly said the car ahead was going the same true speed as us, but that figure looked several km/h lower than the
speed on the dash.

Toyota's body bus carries the dash figure itself: BODY_CONTROL_STATE_2 (0x610) UI_SPEED, a whole number in the dash's
own unit (UNITS 1/2 km, 3/4 miles). opendbc's Toyota car state already parses that message (it reads UNITS from it),
so reading it here changes nothing in opendbc or the panda. DashScale learns dash / true speed while driving above
30 km/h, smoothed over several seconds so the whole-number steps average out, and card publishes it as
carStateSP.forkDashScale. Before it has learned (or on other makes, or if the signal is missing) it uses the comma
screen's own ratio, vEgoCluster / vEgo.

Never used for control: only the driving screen's car-ahead speed multiplies by it.
"""
from opendbc.car import Bus

KPH_TO_MS = 1 / 3.6
MPH_TO_MS = 0.44704

LEARN_MIN_SPEED = 30 * KPH_TO_MS   # m/s; below this one whole-number step of the dash is too big a share of the speed
SCALE_MIN = 1.0                    # dash never reads below true speed (by law it may not); clamp anything odd
SCALE_MAX = 1.12                   # a ratio beyond this is a bad reading (wrong unit, stale message), not a dash
LEARN_TIME = 8.0                   # s; smoothing time constant
DT = 0.01                          # card runs at 100 Hz


def dash_speed(CP, can_parsers) -> float:
  """m/s the Toyota dash shows, or 0. when unknown (other makes, message missing, dash showing 0)."""
  if getattr(CP, "brand", "") != "toyota":
    return 0.
  cp = can_parsers.get(Bus.pt) if can_parsers else None
  if cp is None:
    return 0.
  vl = cp.vl
  # plain dict lookups: opendbc's parser adds a message on a missing [] lookup, which must not happen here
  if not dict.__contains__(vl, "BODY_CONTROL_STATE_2"):
    return 0.
  msg = dict.__getitem__(vl, "BODY_CONTROL_STATE_2")
  ui_speed = float(msg.get("UI_SPEED", 0.))
  units = int(msg.get("UNITS", 0))
  if ui_speed <= 0. or units not in (1, 2, 3, 4):
    return 0.
  return ui_speed * (KPH_TO_MS if units in (1, 2) else MPH_TO_MS)


def clamp_scale(scale: float) -> float:
  return min(max(float(scale), SCALE_MIN), SCALE_MAX)


def cluster_scale(v_ego: float, v_ego_cluster: float) -> float:
  """The comma screen's own ratio (vEgoCluster / vEgo), 1. when stopped or unknown."""
  if v_ego < 1. or v_ego_cluster <= 0.:
    return 1.
  return clamp_scale(v_ego_cluster / v_ego)


class DashScale:
  """dash speed / true speed, learned while driving. scale stays 0. until learned (the screen then falls back)."""

  def __init__(self):
    self.scale = 0.
    self._alpha = DT / (LEARN_TIME + DT)

  def update(self, dash_ms: float, v_ego: float) -> float:
    if dash_ms > 0. and v_ego >= LEARN_MIN_SPEED:
      raw = dash_ms / v_ego
      if SCALE_MIN - 0.03 <= raw <= SCALE_MAX + 0.03:   # one whole-number step either side is normal
        self.scale = raw if self.scale == 0. else self.scale + self._alpha * (raw - self.scale)
    return clamp_scale(self.scale) if self.scale > 0. else 0.


def display_scale(car_state_sp, car_state) -> float:
  """Ratio to put a true road speed on the dash's scale: the learned dash ratio, else the comma screen's own."""
  learned = float(getattr(car_state_sp, "forkDashScale", 0.) or 0.)
  if learned > 0.:
    return clamp_scale(learned)
  return cluster_scale(float(car_state.vEgo), float(car_state.vEgoCluster))
