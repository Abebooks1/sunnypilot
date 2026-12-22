"""
Camry fork: OEM-style nudge-only lane keeping (param ForkNudgeLaneKeep).

Used while MADS lane keeping is on and the cruise main button is fully off (on a Toyota this needs the panda flag
set up in lane_assist.py; no set speed is not enough:
with the main button on, MADS centres as stock). Instead of centring all the time, steering only
switches on when the car reaches the edge of its lane and switches off again once it is back inside.
Nudges are silent: no chimes or warnings (the user's choice after the first drive).

What counts as the edge of the lane, per side, from the driving model (modelV2):
  1. a painted line the model sees (laneLines: any line the model reports with fair confidence, its
     probability softened by the line's position spread; no waiting for a line to settle),
  2. the road edge (roadEdges: kerb, gravel or dirt edge), with EDGE_MARGIN kept inside it,
  3. on a side with no painted line (worn paint, dirt roads, no markings), the model's own planned path:
     a nudge starts when the car is heading off the model's path by PATH_TRIGGERS within PATH_TIME
     (where the car goes on its actual curvature, versus where the model would drive).
The nearer of 1 and 2 is the boundary; 3 runs alongside 2 on a side with no line.

When a nudge starts (ForkNudgePoint):
  early:       the tyre is about 30 cm from the line (path: 0.25 m off the model's path within 1 s)
  line:        the tyre is about 15 cm from the line (default) (path: 0.35 m)
  late:        the tyre reaches the line (path: 0.5 m)
A look ahead (0.5 s of drift, at most 25 cm, only while drifting toward the line) makes up for the steering delay,
and the car has to stay past the start point for NEAR_CONFIRM_TIME (PATH_CONFIRM_TIME off the path).

How hard it pushes (ForkNudgeStrength): while a nudge runs, push_accel adds a lateral acceleration away
from the boundary on top of the model's path (controlsd adds it to the desired curvature). It is full at
the start point and fades out as the car moves back inside or heads back at PUSH_STOP_SPEED. The panda's
usual torque limits still apply.

After the push (Toyota-style, user's road test 22 Dec 2026): the nudge doesn't let go as soon as the car is back
inside, which threw it across to the other line. It holds the car near the lane centre (the model's path, plus damping
of the car's sideways speed) and lets go only once the car has been centred and steady for HOLD_TIME. If it swings to
the other side's start point meanwhile, it corrects from that side without letting go.

Driver intent wins: blinker on blocks or ends a nudge, and so does steering toward the boundary. Steering the same way
as the nudge (back toward the centre) doesn't end it.

Frames: modelV2 y is to the right, and so is openpilot's curvature (controlsd's desired and actual curvature: a
positive curvature turns right; tools/lateral_maneuvers' "step right" is a positive lateral acceleration, and
controlsd's actual curvature is minus the vehicle model's left-positive steering curvature). push_accel is kept
left-positive here for readability and is turned into openpilot's right-positive curvature in curvature_offset().
"""
import math

import numpy as np

from openpilot.common.constants import CV
from openpilot.common.realtime import DT_CTRL

CAMERA_OFFSET = 0.04          # m, same as selfdrive/controls/lib/ldw.py
# m from the car's centre line to the middle of the painted line (Camry: tyre outer edge ~0.91 m, paint ~0.15 m wide)
# m from the car's centre to the middle of the line, where a nudge starts. Moved out 22 Dec 2026 (user: "early" acted at
# the line): steering is only felt a few tenths of a second after the start, by which time the car has drifted on.
TRIGGER_POINTS = (1.30, 1.15, 0.99)  # early (~30 cm before the line), before the line (default, ~15 cm), at the line
PATH_TRIGGERS = (0.25, 0.35, 0.50)   # m off the model's path within PATH_TIME, same order
NUDGE_POINT_DEFAULT = 1
# m/s^2 of extra lateral acceleration away from the line while nudging: gentle (model path only), firm, strong
PUSH_ACCELS = (0.0, 0.6, 1.0)
NUDGE_STRENGTH_DEFAULT = 1
PUSH_STOP_SPEED = 0.3         # m/s heading back from the line at which the extra push is gone

PREDICT_TIME = 0.5            # s of drift looked ahead (about the time until the steering is felt)
MAX_PREDICT = 0.25            # m
NEAR_CONFIRM_TIME = 0.1       # s past the start point before a nudge starts
MIN_SPEED = 20 * CV.KPH_TO_MS

MIN_LINE_QUALITY = 0.35       # probability scaled down by the line's spread
LINE_STD_GOOD, LINE_STD_BAD = 0.3, 0.8  # m (sunnypilot's Blendful uses 0.2-0.6 further ahead)
LINE_RATE_TAU = 0.25          # s, smoothing of how fast a boundary moves sideways
MIN_LANE_WIDTH = 2.4          # m: two lines closer or further apart than this aren't one lane, so edges and path decide
MAX_LANE_WIDTH = 5.5          # m
EDGE_MARGIN = 0.25            # m kept inside a road edge, on top of the line start point
EDGE_STD_MAX = 0.8            # m, a road edge less certain than this is not used
MIN_CAR_TO_LINE = 0.15        # m, the car's centre is nearly over the boundary: leave it to the driver

PATH_TIME = 1.0               # s ahead where the car and the model's path are compared
PATH_RELEASE = 0.15           # m off the path at which a path nudge has done its job
PATH_CONFIRM_TIME = 0.3       # s heading off the path before a path nudge starts (rides out small steering corrections)

MIN_ACTIVE_TIME = 0.6         # s
MAX_ACTIVE_TIME = 10.0        # s, a single nudge (push and centring hold) never steers longer than this
RELEASE_MARGIN = 0.30         # m back inside the start point: the extra push is gone here
RELEASE_CENTER_DIST = 0.25    # m from the lane centre that counts as centred
# Toyota-style: after the push the nudge keeps the car near the lane centre (model path, plus damping of sideways speed
# so it doesn't swing over to the other line) and only lets go once the car has been centred and steady for HOLD_TIME
HOLD_TIME = 2.0               # s centred and steady before letting go
CENTRE_SPEED = 0.10           # m/s sideways (to the lane) that counts as steady
ONE_LINE_CENTRE = 0.55        # m inside the start point that counts as centred when only one boundary is known
ONE_LINE_MAX = 1.6            # m from that boundary is always enough (narrow lanes with an early start point)
DAMP_GAIN = 1.2               # m/s^2 per m/s of sideways speed, while holding
DAMP_DEADBAND = 0.08          # m/s
DAMP_MAX = (0.5, 0.6, 0.8)    # m/s^2 cap of the damping, by nudge strength
CORRECT, HOLD = "correct", "hold"
LINE_LOST_TIME = 0.3          # s without a usable boundary (or path) ends a nudge
BLINKER_COOLDOWN = 3.0        # s
OVERRIDE_COOLDOWN = 0.0       # s after the driver steers: none, a nudge can start the moment you let go (user, 22 Dec)
TIMEOUT_COOLDOWN = 2.0        # s, pause after a nudge hits MAX_ACTIVE_TIME

LEFT, RIGHT = 1, 2            # indices into modelV2.laneLines
EDGE_IDX = {LEFT: 0, RIGHT: 1}   # modelV2.roadEdges
LINE_MODE, PATH_MODE = "line", "path"


def cruise_main_on(car_state, enabled: bool) -> bool:
  """The car's cruise main button is on (carState.cruiseState.available), with or without a set speed."""
  return bool(enabled or car_state.cruiseState.available)


def nudge_mode(toggle_on: bool, mads_active: bool, car_state, enabled: bool) -> bool:
  """Nudge-only lane keeping is in charge: toggle on, MADS lane keeping on, cruise main button fully off.
  As soon as the cruise main button is on, even before a speed is set, MADS centres as stock."""
  return bool(toggle_on and mads_active and not cruise_main_on(car_state, enabled))


def nudge_armed(toggle_on: bool, mads_active: bool, main_on: bool, v_ego: float) -> bool:
  """For the screen: nudges can start now (nudge mode and fast enough)."""
  return bool(toggle_on and mads_active and not main_on and v_ego >= MIN_SPEED)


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


def _first(values) -> float:
  return float(values[0]) if len(values) else float('nan')


def _side_dist(side: int, y: float) -> float:
  """Distance from the car's centre line to something at model y (right-positive) on that side."""
  return (-y - CAMERA_OFFSET) if side == LEFT else (y + CAMERA_OFFSET)


def _at_time(xyzt, t: float) -> float | None:
  ts, ys = list(getattr(xyzt, 't', []) or []), list(getattr(xyzt, 'y', []) or [])
  if len(ts) < 2 or len(ts) != len(ys):
    return None
  return float(np.interp(t, ts, ys))


class NudgeLaneKeep:
  def __init__(self, dt: float = DT_CTRL):
    self.dt = dt
    self.trigger_dist = TRIGGER_POINTS[NUDGE_POINT_DEFAULT]
    self.path_trigger = PATH_TRIGGERS[NUDGE_POINT_DEFAULT]
    self.push_strength = PUSH_ACCELS[NUDGE_STRENGTH_DEFAULT]
    self.active = False
    self.mode = LINE_MODE
    self.phase = CORRECT
    self.side = 0
    self.active_time = 0.
    self.near_time = 0.
    self.lost_time = 0.
    self.centred_time = 0.
    self.damp_max = DAMP_MAX[NUDGE_STRENGTH_DEFAULT]
    self.blinker_time = BLINKER_COOLDOWN
    self.override_time = OVERRIDE_COOLDOWN
    self.cooldown = 0.
    self.push_accel = 0.            # m/s^2, + = toward the left
    self.dists: dict[int, tuple[float, float]] = {}   # side -> (distance to boundary, speed toward it)
    self.lined: set[int] = set()                      # sides with a usable painted line
    self.path_drift: float | None = None              # m the car heads right of the model's path within PATH_TIME
    self._prev_d: dict[int, float] = {}
    self._rate: dict[int, float] = {LEFT: 0., RIGHT: 0.}
    self._frame_id = None
    self._since_frame = 0.

  def set_options(self, nudge_point, nudge_strength) -> None:
    self.trigger_dist = option(TRIGGER_POINTS, nudge_point, NUDGE_POINT_DEFAULT)
    self.path_trigger = option(PATH_TRIGGERS, nudge_point, NUDGE_POINT_DEFAULT)
    self.push_strength = option(PUSH_ACCELS, nudge_strength, NUDGE_STRENGTH_DEFAULT)
    self.damp_max = option(DAMP_MAX, nudge_strength, NUDGE_STRENGTH_DEFAULT)

  def reset(self) -> None:
    self.active = False
    self.mode = LINE_MODE
    self.phase = CORRECT
    self.side = 0
    self.active_time = 0.
    self.near_time = 0.
    self.lost_time = 0.
    self.centred_time = 0.
    self.push_accel = 0.

  def curvature_offset(self, v_ego: float) -> float:
    """Extra desired curvature for controlsd (1/m, openpilot's sign: + = right) that pushes away from the boundary,
    0 when not nudging. push_accel is left-positive, hence the minus."""
    if not self.active:
      return 0.
    return -self.push_accel / max(v_ego, MIN_SPEED) ** 2

  # --- reading the model -------------------------------------------------------------------------------------
  def _read_boundaries(self, model) -> None:
    """Once per model frame: each side's distance to its boundary and how fast it closes."""
    self._since_frame += self.dt
    frame_id = getattr(model, 'frameId', None)
    if frame_id is not None and frame_id == self._frame_id:
      return
    frame_dt = max(self._since_frame if self._frame_id is not None else 0.05, 1e-3)
    self._frame_id = frame_id
    self._since_frame = 0.

    lines: dict[int, float] = {}
    lane_lines, probs = list(model.laneLines), list(model.laneLineProbs)
    stds = list(getattr(model, 'laneLineStds', []) or [])
    if len(lane_lines) >= 3 and len(probs) >= 3:
      for side in (LEFT, RIGHT):
        y = _first(lane_lines[side].y)
        std = float(stds[side]) if len(stds) > side else None
        if math.isfinite(y) and line_quality(float(probs[side]), std) >= MIN_LINE_QUALITY:
          lines[side] = _side_dist(side, y)
      if LEFT in lines and RIGHT in lines and not (MIN_LANE_WIDTH <= lines[LEFT] + lines[RIGHT] <= MAX_LANE_WIDTH):
        lines = {}   # two sets of lines or a stray line (construction): not one lane, so edges and the path decide

    edges: dict[int, float] = {}
    road_edges = list(getattr(model, 'roadEdges', []) or [])
    edge_stds = list(getattr(model, 'roadEdgeStds', []) or [])
    for side, idx in EDGE_IDX.items():
      if len(road_edges) > idx and len(edge_stds) > idx and math.isfinite(edge_stds[idx]) and edge_stds[idx] <= EDGE_STD_MAX:
        y = _first(road_edges[idx].y)
        if math.isfinite(y):
          edges[side] = _side_dist(side, y) - EDGE_MARGIN

    self.lined = set(lines)
    dists: dict[int, tuple[float, float]] = {}
    for side in (LEFT, RIGHT):
      candidates = [d for d in (lines.get(side), edges.get(side)) if d is not None]
      if not candidates:
        self._prev_d.pop(side, None)
        self._rate[side] = 0.
        continue
      d = min(candidates)
      prev = self._prev_d.get(side)
      if prev is not None:
        alpha = frame_dt / (LINE_RATE_TAU + frame_dt)
        self._rate[side] += alpha * ((prev - d) / frame_dt - self._rate[side])
      self._prev_d[side] = d
      dists[side] = (d, self._rate[side])
    self.dists = dists

  def _read_path(self, model, v_ego: float, curvature: float | None) -> None:
    """How far right of the model's planned path the car will be within PATH_TIME, on its actual curvature
    (controlsd's self.curvature, openpilot's sign: + = right, like the model's y)."""
    plan_y = _at_time(getattr(model, 'position', None), PATH_TIME)
    if plan_y is None or curvature is None or not math.isfinite(curvature):
      self.path_drift = None
      return
    dist = v_ego * PATH_TIME
    car_y = 0.5 * curvature * dist ** 2    # both right-positive
    self.path_drift = car_y - plan_y

  def _path_toward(self, side: int) -> float | None:
    """m the car heads off the model's path toward this side within PATH_TIME, or None without a path reading."""
    if self.path_drift is None:
      return None
    return self.path_drift if side == RIGHT else -self.path_drift

  # --- deciding ----------------------------------------------------------------------------------------------
  def should_nudge(self, model, CS, curvature: float | None = None) -> bool:
    """curvature: the car's actual curvature (1/m, + right; controlsd's self.curvature). Without it only lines and edges count."""
    if CS.leftBlinker or CS.rightBlinker:
      self.blinker_time = 0.
    else:
      self.blinker_time = min(self.blinker_time + self.dt, BLINKER_COOLDOWN)
    if CS.steeringPressed and not self._driver_helps(CS):
      self.override_time = 0.
    else:
      self.override_time = min(self.override_time + self.dt, OVERRIDE_COOLDOWN)
    self.cooldown = max(self.cooldown - self.dt, 0.)

    self._read_boundaries(model)
    self._read_path(model, CS.vEgo, curvature)

    overriding = CS.steeringPressed and not self._driver_helps(CS)
    if overriding or self.override_time < OVERRIDE_COOLDOWN or self.cooldown > 0. or self.blinker_time < BLINKER_COOLDOWN or CS.vEgo < MIN_SPEED:
      self.reset()
      return False

    if self.active:
      self._update_active()
    else:
      self._update_inactive()
    return self.active

  def _driver_helps(self, CS) -> bool:
    """During a nudge, the driver steering the same way as the nudge (back toward the lane centre) doesn't end it.
    carState.steeringTorque is left-positive; away from the left boundary is to the right."""
    if not self.active:
      return False
    torque = float(getattr(CS, 'steeringTorque', 0.) or 0.)
    away_left = -1. if self.side == LEFT else 1.
    return torque * away_left > 0.

  def _near(self, side: int) -> bool:
    """The car is at (or about to reach) this side's start point, and its centre isn't over the boundary yet."""
    if side not in self.dists:
      return False
    d, approach = self.dists[side]
    d_pred = d - float(np.clip(approach * PREDICT_TIME, 0., MAX_PREDICT))
    return d > MIN_CAR_TO_LINE and d_pred < self.trigger_dist

  def _start(self, side: int, mode: str) -> None:
    self.active, self.side, self.mode, self.phase = True, side, mode, CORRECT
    self.active_time = 0.
    self.lost_time = 0.
    self.centred_time = 0.
    self._update_push()

  def _update_inactive(self) -> None:
    near = []
    for side, (d, _) in self.dists.items():
      if self._near(side):
        near.append((0, d, side, LINE_MODE))
    for side in (LEFT, RIGHT):
      drift = self._path_toward(side)
      if side not in self.lined and drift is not None and drift >= self.path_trigger:
        near.append((1, -drift, side, PATH_MODE))   # a nearby boundary comes first, then the stronger drift
    if not near:
      self.near_time = 0.
      return
    self.near_time += self.dt
    _, _, side, mode = min(near)
    if self.near_time >= (NEAR_CONFIRM_TIME if mode == LINE_MODE else PATH_CONFIRM_TIME):
      self._start(side, mode)

  def _lateral_speed_left(self) -> float | None:
    """m/s the car moves sideways to the left in its lane, from how fast the boundaries come closer."""
    if LEFT in self.dists:
      return self.dists[LEFT][1]
    if RIGHT in self.dists:
      return -self.dists[RIGHT][1]
    return None

  def _centred(self) -> bool:
    if self.mode == PATH_MODE:
      drift = self.path_drift
      return drift is not None and abs(drift) < PATH_RELEASE
    if LEFT in self.lined and RIGHT in self.lined and LEFT in self.dists and RIGHT in self.dists:
      centred = abs((self.dists[RIGHT][0] - self.dists[LEFT][0]) / 2.) < RELEASE_CENTER_DIST
    else:
      centred = self.side in self.dists and self.dists[self.side][0] >= min(self.trigger_dist + ONE_LINE_CENTRE, ONE_LINE_MAX)
    v_left = self._lateral_speed_left()
    return centred and v_left is not None and abs(v_left) < CENTRE_SPEED

  def _update_active(self) -> None:
    self.active_time += self.dt
    have = (self.side in self.dists) if self.mode == LINE_MODE else (self.path_drift is not None)
    self.lost_time = 0. if have else self.lost_time + self.dt

    if self.active_time >= MAX_ACTIVE_TIME:
      self.reset()
      self.cooldown = TIMEOUT_COOLDOWN
      return
    if self.lost_time > LINE_LOST_TIME:
      self.reset()
      return

    # swung over to the other side's start point: correct from that side (no letting go in between)
    other = RIGHT if self.side == LEFT else LEFT
    if self.mode == LINE_MODE and self._near(other) and not self._near(self.side):
      self.side, self.phase = other, CORRECT
      self.centred_time = 0.

    if self.phase == CORRECT:
      self._update_push()
      if self.active_time >= MIN_ACTIVE_TIME and self.push_accel == 0.:
        self.phase = HOLD   # pushed back far enough or already heading back: now keep the car near the centre
    if self.phase == HOLD:
      self.centred_time = self.centred_time + self.dt if self._centred() else 0.
      if self.centred_time >= HOLD_TIME:
        self.reset()
        return
      self._update_hold()

  def _update_hold(self) -> None:
    """Model path (lane centre) plus damping of the car's sideways speed, so it settles instead of swinging across."""
    v_left = self._lateral_speed_left() if self.mode == LINE_MODE else None
    if v_left is None:
      self.push_accel = 0.
      return
    excess = float(np.sign(v_left)) * max(abs(v_left) - DAMP_DEADBAND, 0.)
    self.push_accel = float(np.clip(-DAMP_GAIN * excess, -self.damp_max, self.damp_max))

  def _update_push(self) -> None:
    away = -1. if self.side == LEFT else 1.   # away from the left boundary is to the right
    if self.push_strength <= 0.:
      self.push_accel = 0.
      return
    if self.mode == PATH_MODE:
      drift = self._path_toward(self.side)
      span = max(self.path_trigger - PATH_RELEASE, 1e-3)
      fade = 0. if drift is None else float(np.clip((drift - PATH_RELEASE) / span, 0., 1.))
      self.push_accel = away * self.push_strength * fade
      return
    if self.side not in self.dists:
      self.push_accel = 0.
      return
    d, approach = self.dists[self.side]
    fade = float(np.clip((self.trigger_dist + RELEASE_MARGIN - d) / RELEASE_MARGIN, 0., 1.))
    # stop pushing once the car is already heading back briskly, so it isn't thrown toward the other side
    fade *= float(np.clip((approach + PUSH_STOP_SPEED) / PUSH_STOP_SPEED, 0., 1.))
    self.push_accel = away * self.push_strength * fade
