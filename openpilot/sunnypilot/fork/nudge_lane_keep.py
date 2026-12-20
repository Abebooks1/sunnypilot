"""
Camry fork: OEM-style nudge-only lane keeping (param ForkNudgeLaneKeep).

Used while MADS lane keeping is on and the cruise main button is fully off (no set speed is not enough:
with the main button on, MADS centres as stock). Instead of centring all the time,
steering only switches on when the car gets close to a visible lane line (now or about half a
second ahead) and switches off again once the car is back near the lane centre. While it is on,
the normal lateral controller steers toward the model's path, inside the panda's usual torque
limits. Driver intent always wins: blinker on, or a steering press, ends or blocks a nudge.
"""
import numpy as np

from openpilot.common.constants import CV
from openpilot.common.realtime import DT_CTRL

CAMERA_OFFSET = 0.04          # m, same as selfdrive/controls/lib/ldw.py
TRIGGER_DIST = 1.15           # m from camera to a line: about 0.2 m from the Camry's wheels to the line
RELEASE_CENTER_DIST = 0.25    # m from the lane centre
LOOKAHEAD_TIME = 0.5          # s
MIN_SPEED = 20 * CV.KPH_TO_MS
MIN_LINE_PROB = 0.5
MIN_LANE_WIDTH = 2.6          # m, narrower than this and the nudge stays off
MIN_ACTIVE_TIME = 1.0         # s
MAX_ACTIVE_TIME = 5.0         # s, a single nudge never steers longer than this
BLINKER_COOLDOWN = 3.0        # s
TIMEOUT_COOLDOWN = 2.0        # s, pause after a nudge hits MAX_ACTIVE_TIME


def cruise_main_on(car_state, enabled: bool) -> bool:
  """The car's cruise main button is on (carState.cruiseState.available), with or without a set speed."""
  return bool(enabled or car_state.cruiseState.available)


def nudge_mode(toggle_on: bool, mads_active: bool, car_state, enabled: bool) -> bool:
  """Nudge-only lane keeping is in charge: toggle on, MADS lane keeping on, cruise main button fully off.
  As soon as the cruise main button is on, even before a speed is set, MADS centres as stock."""
  return bool(toggle_on and mads_active and not cruise_main_on(car_state, enabled))


def _line_y(line, x_ahead: float) -> float:
  xs, ys = line.x, line.y
  if len(xs) == 0 or len(ys) != len(xs):
    return float('nan')
  return float(np.interp(x_ahead, xs, ys))


class NudgeLaneKeep:
  def __init__(self, dt: float = DT_CTRL):
    self.dt = dt
    self.active = False
    self.active_time = 0.
    self.blinker_time = BLINKER_COOLDOWN
    self.cooldown = 0.

  def reset(self) -> None:
    self.active = False
    self.active_time = 0.

  def should_nudge(self, model, CS) -> bool:
    if CS.leftBlinker or CS.rightBlinker:
      self.blinker_time = 0.
    else:
      self.blinker_time = min(self.blinker_time + self.dt, BLINKER_COOLDOWN)

    self.cooldown = max(self.cooldown - self.dt, 0.)
    if CS.steeringPressed or self.cooldown > 0. or self.blinker_time < BLINKER_COOLDOWN or CS.vEgo < MIN_SPEED or len(model.laneLines) < 3 \
       or len(model.laneLineProbs) < 3:
      self.reset()
      return False

    left_ok = model.laneLineProbs[1] > MIN_LINE_PROB
    right_ok = model.laneLineProbs[2] > MIN_LINE_PROB
    if not (left_ok or right_ok):
      self.reset()
      return False

    x_ahead = CS.vEgo * LOOKAHEAD_TIME
    left_now, right_now = model.laneLines[1].y[0] if left_ok else float('nan'), model.laneLines[2].y[0] if right_ok else float('nan')
    left_ahead, right_ahead = _line_y(model.laneLines[1], x_ahead), _line_y(model.laneLines[2], x_ahead)

    if left_ok and right_ok and (right_now - left_now) < MIN_LANE_WIDTH:
      self.reset()
      return False

    near_left = left_ok and min(-left_now, -left_ahead) < TRIGGER_DIST + CAMERA_OFFSET
    near_right = right_ok and min(right_now, right_ahead) < TRIGGER_DIST - CAMERA_OFFSET

    if self.active:
      self.active_time += self.dt
      if left_ok and right_ok:
        centered = abs((left_now + right_now) / 2. + CAMERA_OFFSET) < RELEASE_CENTER_DIST
      else:
        # one line only: let go once the car is a comfortable distance from it again
        centered = not near_left and not near_right
      if self.active_time >= MAX_ACTIVE_TIME:
        self.reset()
        self.cooldown = TIMEOUT_COOLDOWN
      elif self.active_time >= MIN_ACTIVE_TIME and centered:
        self.reset()
    elif near_left or near_right:
      self.active = True
      self.active_time = 0.

    return self.active
