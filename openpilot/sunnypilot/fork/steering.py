"""
Camry fork: steering strength and the car's place in the lane through curves.

Steering strength (ForkSteerStrength, %): how much steering torque lateral control asks for to make a given curve, on top
of the torque tune (live learned or stock). 100 % is stock. It scales the torque controller's lateral-acceleration-to-
torque conversion both ways, so feedforward, P and I all scale and the controller's clamp stays at full torque. It does
not raise the ceiling: the panda still caps the command at 1500 units, rising at most 15 units per 10 ms (1 s to full),
and the car controller still cuts torque briefly above 100 deg/s of wheel speed so the EPS doesn't fault.

Curve position (ForkCurveCentring on/off, ForkCurveOffset cm): the driving model drives a human line and cuts curves
toward the inside (curb side on a right-hand curve). In a curve this adds a small lateral acceleration that brings the
car back to the lane centre, or a chosen distance toward the outside (positive) or inside (negative) of the curve:
  - "the lane centre" is where the car sits on straight road (a slow average with good lines), so the camera's mounting
    offset and the model's own straight-road habit are not counted as curve hugging;
  - it acts only in a curve (model's curve above about 0.5 m/s^2 of lateral acceleration, full from 1.2) above 30 km/h,
    with both painted lines seen well and a lane 2.6 to 4.8 m wide; it fades out on straights, when a line is lost,
    jumps (exits, merges) or the lane width changes fast;
  - PID on the position error, at most 0.8 m/s^2 and changing at most 1.5 m/s^3, so it feels like a steady lean;
  - a steering press, the blinker or a lane change hands it straight back (the correction fades to zero);
  - it never runs during a nudge (nudge-only lane keeping keeps its own behaviour).

Frames: modelV2 y is to the right and openpilot's curvature is right-positive (see nudge_lane_keep.py). Positions here
are right-positive; "inward" is toward the inside of the curve and "outward" the other way.
"""
import math

import numpy as np

from openpilot.common.constants import CV

# settings (same numbers in settings_file.py, test_steering checks)
STEER_STRENGTH_MIN, STEER_STRENGTH_MAX, STEER_STRENGTH_STEP, STEER_STRENGTH_DEFAULT = 70, 150, 10, 100  # %
CURVE_OFFSET_MIN, CURVE_OFFSET_MAX, CURVE_OFFSET_STEP, CURVE_OFFSET_DEFAULT = -30, 50, 10, 0         # cm toward outside

MIN_SPEED = 30 * CV.KPH_TO_MS
FULL_SPEED = 40 * CV.KPH_TO_MS
CURVE_START, CURVE_FULL = 0.5, 1.2     # m/s^2 of the model's curve where the correction starts and is full
STRAIGHT_MAX = 0.3                     # m/s^2: below this the road counts as straight for the centre average
STRAIGHT_MIN_SPEED = 40 * CV.KPH_TO_MS

KP = 0.6                               # m/s^2 per m of position error
KD = 1.0                               # m/s^2 per m/s
KI = 0.2                               # m/s^2 per m*s
I_MAX = 0.4                            # m/s^2
ACCEL_MAX = 0.8                        # m/s^2 of correction at most
JERK_MAX = 1.5                         # m/s^3
LEAK_TAU = 1.0                         # s, integral fades when the correction isn't allowed to act
RATE_TAU = 0.3                         # s, smoothing of the position rate

MIN_LINE_PROB = 0.5
LINE_STD_MAX = 0.6                     # m
MIN_LANE_WIDTH, MAX_LANE_WIDTH = 2.6, 4.8
MAX_CENTRE_JUMP = 0.35                 # m between two model frames
MAX_WIDTH_JUMP = 0.4                   # m between two model frames
JUMP_HOLD = 1.0                        # s without correction after a jump
LINES_STALE = 0.3                      # s without a good model frame: no correction

CENTRE_TAU = 20.0                      # s, the straight-road centre average
CENTRE_MAX = 0.3                       # m


def _clip_int(value, low: int, high: int, step: int, default: int) -> int:
  try:
    v = int(value)
  except (TypeError, ValueError):
    return default
  if not low <= v <= high or (v - low) % step:
    return default
  return v


def strength_scale(value) -> float:
  """ForkSteerStrength param -> torque multiplier (1.0 = stock)."""
  return _clip_int(value, STEER_STRENGTH_MIN, STEER_STRENGTH_MAX, STEER_STRENGTH_STEP, STEER_STRENGTH_DEFAULT) / 100.


def curve_offset_m(value) -> float:
  """ForkCurveOffset param -> metres toward the outside of the curve."""
  return _clip_int(value, CURVE_OFFSET_MIN, CURVE_OFFSET_MAX, CURVE_OFFSET_STEP, CURVE_OFFSET_DEFAULT) / 100.


class SteerStrength:
  """Wraps a torque lateral controller's conversions so the torque it asks for is scaled by ForkSteerStrength."""

  def __init__(self, lac):
    self.scale = 1.0
    self.lac = lac
    base_torque = lac.torque_from_lateral_accel
    base_accel = lac.lateral_accel_from_torque
    lac.torque_from_lateral_accel = lambda lat_accel, torque_params: base_torque(lat_accel, torque_params) * self.scale
    lac.lateral_accel_from_torque = lambda torque, torque_params: base_accel(torque / self.scale, torque_params)

  def set_scale(self, scale: float) -> None:
    scale = float(np.clip(scale, STEER_STRENGTH_MIN / 100., STEER_STRENGTH_MAX / 100.))
    if abs(scale - self.scale) > 1e-6:
      self.scale = scale
      if hasattr(self.lac, "update_limits"):
        self.lac.update_limits()


def wrap_steer_strength(lac) -> SteerStrength | None:
  """SteerStrength for a torque controller (it has both conversions), None for other lateral controllers."""
  if hasattr(lac, "torque_from_lateral_accel") and hasattr(lac, "lateral_accel_from_torque"):
    return SteerStrength(lac)
  return None


def lane_lines(model_v2) -> tuple[float, float, float, float] | None:
  """(left y, right y, left quality, right quality) of the ego lane's lines at the car from a modelV2, or None."""
  try:
    lines = model_v2.laneLines
    probs = model_v2.laneLineProbs
    stds = model_v2.laneLineStds
    if len(lines) < 3 or len(probs) < 3:
      return None
    y_left, y_right = float(lines[1].y[0]), float(lines[2].y[0])
    q = []
    for i in (1, 2):
      std = float(stds[i]) if len(stds) > i else 0.
      q.append(float(probs[i]) if (math.isfinite(std) and std <= LINE_STD_MAX) else 0.)
    return y_left, y_right, q[0], q[1]
  except (AttributeError, IndexError, TypeError, ValueError):
    return None


class CurvePosition:
  def __init__(self):
    self.enabled = True
    self.offset_m = 0.
    self.centre = 0.          # m, right-positive, where the car sits on straight road
    self.reset()

  def set_options(self, enabled: bool, offset_cm) -> None:
    self.enabled = bool(enabled)
    self.offset_m = curve_offset_m(offset_cm)

  def reset(self) -> None:
    self.accel = 0.           # m/s^2 toward the outside of the curve (self.side)
    self.integral = 0.
    self.side = 0.            # +1 right curve, -1 left curve
    self.pos = None           # m, right-positive, last good lane position
    self.pos_rate = 0.
    self.lines_age = math.inf
    self.hold = 0.
    self._prev_centre = None
    self._prev_width = None
    self.error = 0.           # m, last error (positive: further inside than wanted), for tests and the screen
    self.weight = 0.

  def _new_lines(self, lines, dt_lines: float, straight: bool) -> None:
    y_left, y_right, q_left, q_right = lines
    width = y_right - y_left
    good = (q_left >= MIN_LINE_PROB and q_right >= MIN_LINE_PROB and MIN_LANE_WIDTH <= width <= MAX_LANE_WIDTH)
    if not good:
      self._prev_centre = self._prev_width = None
      return
    centre = (y_left + y_right) / 2.
    if self._prev_centre is not None and (abs(centre - self._prev_centre) > MAX_CENTRE_JUMP or
                                          abs(width - self._prev_width) > MAX_WIDTH_JUMP):
      self.hold = JUMP_HOLD
      self.pos = None
    self._prev_centre, self._prev_width = centre, width
    pos = -centre
    if self.pos is not None and 0. < dt_lines < 0.5:
      raw_rate = (pos - self.pos) / dt_lines
      a = dt_lines / (RATE_TAU + dt_lines)
      self.pos_rate += a * (raw_rate - self.pos_rate)
    else:
      self.pos_rate = 0.
    self.pos = pos
    self.lines_age = 0.
    if straight:
      a = dt_lines / (CENTRE_TAU + dt_lines)
      self.centre = float(np.clip(self.centre + a * (pos - self.centre), -CENTRE_MAX, CENTRE_MAX))

  def update(self, dt: float, v_ego: float, model_curvature: float, lines, dt_lines: float,
             active: bool, override: bool) -> float:
    """Extra desired curvature (right-positive). lines: lane_lines() of a new modelV2 frame, or None between frames.
    active: centring lateral control is on (not nudging). override: steering press, blinker or lane change."""
    curve_accel = model_curvature * v_ego ** 2
    straight = active and abs(curve_accel) < STRAIGHT_MAX and v_ego > STRAIGHT_MIN_SPEED and not override
    if lines is not None:
      self._new_lines(lines, dt_lines, straight)
    self.lines_age += dt
    self.hold = max(self.hold - dt, 0.)

    if not self.enabled or not active or v_ego < 1.:
      self.accel = self.integral = 0.
      self.weight = 0.
      return 0.

    weight = float(np.interp(abs(curve_accel), [CURVE_START, CURVE_FULL], [0., 1.]) *
                   np.interp(v_ego, [MIN_SPEED, FULL_SPEED], [0., 1.]))
    usable = (weight > 0. and not override and self.hold == 0. and self.pos is not None and self.lines_age < LINES_STALE)
    side = math.copysign(1., curve_accel)
    if usable and side != self.side:
      if self.accel != 0. or self.integral != 0.:
        usable = False      # S-bend: let the old side's correction fade before the new one starts
      else:
        self.side = side

    if usable:
      inward = (self.pos - self.centre) * self.side
      inward_rate = self.pos_rate * self.side
      self.error = inward + self.offset_m     # wanted inward position is -offset
      self.integral = float(np.clip(self.integral + KI * self.error * weight * dt, -I_MAX, I_MAX))
      target = weight * (KP * self.error + KD * inward_rate) + self.integral
    else:
      self.integral *= max(1. - dt / LEAK_TAU, 0.)
      if override or abs(self.integral) < 1e-3:
        self.integral = 0.
      target = self.integral
    target = float(np.clip(target, -ACCEL_MAX, ACCEL_MAX))
    step = JERK_MAX * dt
    if override:
      step *= 3.          # hand back quickly
    self.accel = float(np.clip(target, self.accel - step, self.accel + step))
    self.weight = weight if usable else 0.
    if abs(self.accel) < 1e-4 and self.integral == 0.:
      self.accel = 0.
    # outward is the opposite side of the curve; curvature is right-positive
    return -self.side * self.accel / max(v_ego, MIN_SPEED) ** 2
