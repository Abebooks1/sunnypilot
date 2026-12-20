"""
Camry fork: OEM-style nudge-only lane keeping (param ForkNudgeLaneKeep).

Used while MADS lane keeping is on and the cruise main button is fully off (no set speed is not enough:
with the main button on, MADS centres as stock). Instead of centring all the time, steering only
switches on when the car reaches a lane line and switches off again once it is back inside the lane.
Nudges are silent: no chimes or warnings (the user's choice after the first drive).

When a nudge starts (ForkNudgePoint):
  early:       the tyre is about 10 cm from the painted line
  at the line: the tyre reaches the painted line (default)
  late:        the tyre is about halfway onto the painted line
A short look ahead (at most 12 cm, only while drifting toward the line) makes up for the steering delay.

Poor lines (construction zones, worn paint) are ignored rather than chased:
  - a line counts only with a high model probability and a small position spread (laneLineStds),
  - it must have been seen steadily for LINE_SETTLE_TIME before it can start a nudge,
  - a line that jumps more than LINE_JUMP between two model frames starts that wait again,
  - lane widths outside MIN_LANE_WIDTH..MAX_LANE_WIDTH (two sets of lines, a lost line) start nothing,
  - the car has to stay past the start point for NEAR_CONFIRM_TIME.

How hard it pushes (ForkNudgeStrength): while a nudge runs, push_accel adds a lateral acceleration away
from the line on top of the model's path (controlsd adds it to the desired curvature). It is full at
the start point and fades out as the car moves RELEASE_MARGIN back inside it or heads back at PUSH_STOP_SPEED. The panda's usual torque
limits still apply. Driver intent always wins: blinker on, or a steering press, ends or blocks a nudge.
"""
import math

import numpy as np

from openpilot.common.constants import CV
from openpilot.common.realtime import DT_CTRL

CAMERA_OFFSET = 0.04          # m, same as selfdrive/controls/lib/ldw.py
# m from the car's centre line to the middle of the painted line (Camry: tyre outer edge ~0.91 m, paint ~0.15 m wide)
TRIGGER_POINTS = (1.10, 0.99, 0.91)  # early, at the line, late
NUDGE_POINT_DEFAULT = 1
# m/s^2 of extra lateral acceleration away from the line while nudging: gentle (model path only), firm, strong
PUSH_ACCELS = (0.0, 0.6, 1.0)
NUDGE_STRENGTH_DEFAULT = 1
PUSH_STOP_SPEED = 0.3         # m/s heading back from the line at which the extra push is gone

PREDICT_TIME = 0.25           # s of drift looked ahead
MAX_PREDICT = 0.12            # m
NEAR_CONFIRM_TIME = 0.1       # s past the start point before a nudge starts
MIN_SPEED = 20 * CV.KPH_TO_MS

MIN_LINE_QUALITY = 0.6        # probability scaled down by the line's spread
LINE_STD_GOOD, LINE_STD_BAD = 0.15, 0.30  # m, as the old openpilot lane planner weighted uncertain lines
LINE_SETTLE_TIME = 0.5        # s a line must be seen steadily before it can start a nudge
LINE_JUMP = 0.25              # m between two model frames (5 m/s sideways): treated as a glitch
LINE_RATE_TAU = 0.25          # s, smoothing of how fast a line moves sideways
MIN_LANE_WIDTH = 2.6          # m
MAX_LANE_WIDTH = 4.8          # m
MIN_CAR_TO_LINE = 0.3         # m, the car is already over the line: leave it to the driver

MIN_ACTIVE_TIME = 0.6         # s
MAX_ACTIVE_TIME = 5.0         # s, a single nudge never steers longer than this
RELEASE_MARGIN = 0.30         # m back inside the start point
RELEASE_CENTER_DIST = 0.25    # m from the lane centre
LINE_LOST_TIME = 0.3          # s without a usable line ends a nudge
BLINKER_COOLDOWN = 3.0        # s
OVERRIDE_COOLDOWN = 1.5       # s after the driver steers
TIMEOUT_COOLDOWN = 2.0        # s, pause after a nudge hits MAX_ACTIVE_TIME

LEFT, RIGHT = 1, 2            # indices into modelV2.laneLines


def cruise_main_on(car_state, enabled: bool) -> bool:
  """The car's cruise main button is on (carState.cruiseState.available), with or without a set speed."""
  return bool(enabled or car_state.cruiseState.available)


def nudge_mode(toggle_on: bool, mads_active: bool, car_state, enabled: bool) -> bool:
  """Nudge-only lane keeping is in charge: toggle on, MADS lane keeping on, cruise main button fully off.
  As soon as the cruise main button is on, even before a speed is set, MADS centres as stock."""
  return bool(toggle_on and mads_active and not cruise_main_on(car_state, enabled))


def option(values: tuple, index, default: int):
  try:
    i = int(index)
  except (TypeError, ValueError):
    i = default
  return values[i] if 0 <= i < len(values) else values[default]


def line_quality(prob: float, std: float | None) -> float:
  if std is None or not math.isfinite(std):
    return prob
  return prob * float(np.interp(std, [LINE_STD_GOOD, LINE_STD_BAD], [1., 0.]))


class LineTracker:
  """One lane line, judged once per model frame: is it steady enough to act on, and how fast is it moving sideways."""
  def __init__(self):
    self.reset()

  def reset(self) -> None:
    self.y = float('nan')
    self.settled = 0.
    self.rate = 0.
    self._prev: float | None = None

  @property
  def usable(self) -> bool:
    return self.settled >= LINE_SETTLE_TIME

  def update(self, y: float, quality: float, frame_dt: float) -> None:
    if quality < MIN_LINE_QUALITY or not math.isfinite(y):
      self.reset()
      return
    if self._prev is not None:
      dy = y - self._prev
      if abs(dy) > LINE_JUMP:
        self.settled = 0.
        self.rate = 0.
      else:
        self.settled += frame_dt
        alpha = frame_dt / (LINE_RATE_TAU + frame_dt)
        self.rate += alpha * (dy / frame_dt - self.rate)
    self._prev = y
    self.y = y


class NudgeLaneKeep:
  def __init__(self, dt: float = DT_CTRL):
    self.dt = dt
    self.trigger_dist = TRIGGER_POINTS[NUDGE_POINT_DEFAULT]
    self.push_strength = PUSH_ACCELS[NUDGE_STRENGTH_DEFAULT]
    self.lines = {LEFT: LineTracker(), RIGHT: LineTracker()}
    self.active = False
    self.side = 0
    self.active_time = 0.
    self.near_time = 0.
    self.lost_time = 0.
    self.blinker_time = BLINKER_COOLDOWN
    self.override_time = OVERRIDE_COOLDOWN
    self.cooldown = 0.
    self.push_accel = 0.            # m/s^2, + = toward the left
    self._frame_id = None
    self._since_frame = 0.

  def set_options(self, nudge_point, nudge_strength) -> None:
    self.trigger_dist = option(TRIGGER_POINTS, nudge_point, NUDGE_POINT_DEFAULT)
    self.push_strength = option(PUSH_ACCELS, nudge_strength, NUDGE_STRENGTH_DEFAULT)

  def reset(self) -> None:
    self.active = False
    self.side = 0
    self.active_time = 0.
    self.near_time = 0.
    self.lost_time = 0.
    self.push_accel = 0.

  def curvature_offset(self, v_ego: float) -> float:
    """Extra desired curvature (1/m, + = left) for a firmer push away from the line, 0 when not nudging."""
    if not self.active:
      return 0.
    return self.push_accel / max(v_ego, MIN_SPEED) ** 2

  def _update_lines(self, model) -> None:
    self._since_frame += self.dt
    frame_id = getattr(model, 'frameId', None)
    if frame_id is not None and frame_id == self._frame_id:
      return
    frame_dt = self._since_frame if self._frame_id is not None else 0.05
    self._frame_id = frame_id
    self._since_frame = 0.
    stds = list(getattr(model, 'laneLineStds', []) or [])
    for idx, tracker in self.lines.items():
      line = model.laneLines[idx]
      y = float(line.y[0]) if len(line.y) else float('nan')
      std = float(stds[idx]) if len(stds) > idx else None
      tracker.update(y, line_quality(float(model.laneLineProbs[idx]), std), max(frame_dt, 1e-3))

  def _distances(self) -> dict[int, tuple[float, float]]:
    """Usable lines only: side -> (distance from the car's centre line to the line, sideways speed toward it)."""
    left, right = self.lines[LEFT], self.lines[RIGHT]
    out: dict[int, tuple[float, float]] = {}
    if left.usable and right.usable and not (MIN_LANE_WIDTH <= right.y - left.y <= MAX_LANE_WIDTH):
      return out
    if left.usable:
      out[LEFT] = (-left.y - CAMERA_OFFSET, left.rate)
    if right.usable:
      out[RIGHT] = (right.y + CAMERA_OFFSET, -right.rate)
    return out

  def should_nudge(self, model, CS) -> bool:
    if CS.leftBlinker or CS.rightBlinker:
      self.blinker_time = 0.
    else:
      self.blinker_time = min(self.blinker_time + self.dt, BLINKER_COOLDOWN)
    if CS.steeringPressed:
      self.override_time = 0.
    else:
      self.override_time = min(self.override_time + self.dt, OVERRIDE_COOLDOWN)
    self.cooldown = max(self.cooldown - self.dt, 0.)

    if len(model.laneLines) < 3 or len(model.laneLineProbs) < 3:
      for tracker in self.lines.values():
        tracker.reset()
      self.reset()
      return False
    self._update_lines(model)

    if self.override_time < OVERRIDE_COOLDOWN or self.cooldown > 0. or self.blinker_time < BLINKER_COOLDOWN or CS.vEgo < MIN_SPEED:
      self.reset()
      return False

    dists = self._distances()
    if self.active:
      self._update_active(dists)
    else:
      self._update_inactive(dists)
    return self.active

  def _update_inactive(self, dists) -> None:
    near = []
    for side, (d, approach) in dists.items():
      d_pred = d - float(np.clip(approach * PREDICT_TIME, 0., MAX_PREDICT))
      if d > MIN_CAR_TO_LINE and d_pred < self.trigger_dist:
        near.append((d, side))
    if not near:
      self.near_time = 0.
      return
    self.near_time += self.dt
    if self.near_time >= NEAR_CONFIRM_TIME:
      self.active = True
      self.side = min(near)[1]
      self.active_time = 0.
      self.lost_time = 0.
      self._update_push(dists)

  def _update_active(self, dists) -> None:
    self.active_time += self.dt
    if self.side in dists:
      self.lost_time = 0.
    else:
      self.lost_time += self.dt

    if self.active_time >= MAX_ACTIVE_TIME:
      self.reset()
      self.cooldown = TIMEOUT_COOLDOWN
      return
    if self.lost_time > LINE_LOST_TIME:
      self.reset()
      return

    if self.active_time >= MIN_ACTIVE_TIME:
      released = False
      if self.side in dists:
        d, approach = dists[self.side]
        released = d >= self.trigger_dist + RELEASE_MARGIN and approach <= 0.05
      if LEFT in dists and RIGHT in dists:
        centre_offset = (dists[RIGHT][0] - dists[LEFT][0]) / 2.
        released = released or abs(centre_offset) < RELEASE_CENTER_DIST
      if released:
        self.reset()
        return
    self._update_push(dists)

  def _update_push(self, dists) -> None:
    if self.side not in dists or self.push_strength <= 0.:
      self.push_accel = 0.
      return
    d, approach = dists[self.side]
    fade = float(np.clip((self.trigger_dist + RELEASE_MARGIN - d) / RELEASE_MARGIN, 0., 1.))
    # stop pushing once the car is already heading back briskly, so it isn't thrown toward the other line
    fade *= float(np.clip((approach + PUSH_STOP_SPEED) / PUSH_STOP_SPEED, 0., 1.))
    away = -1. if self.side == LEFT else 1.   # away from the left line is to the right
    self.push_accel = away * self.push_strength * fade
