from types import SimpleNamespace as NS

import numpy as np

from openpilot.sunnypilot.fork import nudge_lane_keep as nlk
from openpilot.sunnypilot.fork.nudge_lane_keep import NudgeLaneKeep, MAX_ACTIVE_TIME, TRIGGER_POINTS, CAMERA_OFFSET

X = np.linspace(0., 50., 33)
CTRL_PER_MODEL = 5  # controlsd runs at 100 Hz, the model at 20 Hz


class Road:
  """Stand-in modelV2 with the real field names (laneLines, laneLineProbs, laneLineStds, frameId)."""
  MAX_STEP = 0.02  # m per model frame: the car drifts at most 0.4 m/s sideways unless a test asks for a jump

  def __init__(self, width=3.6, step=MAX_STEP):
    self.width = width
    self.step = step
    self.frame = 0
    self.offset = 0.

  def model(self, offset, prob=0.9, std=0.08, width=None, jump=False, edge_gap=None, edge_std=0.3, plan_y1=None):
    """edge_gap: (left, right) m from the car's centre to each road edge (None: no road edges);
    plan_y1: the model's planned path, m to the right at PATH_TIME (None: no plan)."""
    # offset > 0: the car's centre is right of the lane centre, so the right line is closer
    width = self.width if width is None else width
    self.frame += 1
    if not jump:
      offset = float(np.clip(offset, self.offset - self.step, self.offset + self.step))
    self.offset = offset
    ly = -(width / 2) - offset - CAMERA_OFFSET
    ry = width / 2 - offset - CAMERA_OFFSET
    lines = [NS(x=X.tolist(), y=[ly - 3.6] * len(X)), NS(x=X.tolist(), y=[ly] * len(X)),
             NS(x=X.tolist(), y=[ry] * len(X)), NS(x=X.tolist(), y=[ry + 3.6] * len(X))]
    edges, edge_stds = [], []
    if edge_gap is not None:
      lg, rg = edge_gap
      edges = [NS(x=X.tolist(), y=[-lg - CAMERA_OFFSET] * len(X)), NS(x=X.tolist(), y=[rg - CAMERA_OFFSET] * len(X))]
      edge_stds = [edge_std, edge_std]
    position = NS(t=[], y=[]) if plan_y1 is None else NS(t=[0., 1., 2.], y=[0., plan_y1, 2 * plan_y1])
    return NS(frameId=self.frame, laneLines=lines, laneLineProbs=[0.5, prob, prob, 0.5], laneLineStds=[0.3, std, std, 0.3],
              roadEdges=edges, roadEdgeStds=edge_stds, position=position)


def _cs(**kw):
  d = {'vEgo': 25., 'leftBlinker': False, 'rightBlinker': False, 'steeringPressed': False, 'steeringTorque': 0.}
  d.update(kw)
  return NS(**d)


def offset_for_right_gap(gap):
  """Car offset (m right of centre) that puts the car's centre `gap` m from the right line's middle (3.6 m lane)."""
  return 1.8 - gap


def drive(nudge, road, frames, cs=None, curvature=None, **model_kw):
  """Feed `frames` model frames, each seen by 5 control frames; returns the nudge state per control frame."""
  cs = cs or _cs()
  out = []
  for _ in range(frames):
    m = road.model(**model_kw)
    for _ in range(CTRL_PER_MODEL):
      out.append(nudge.should_nudge(m, cs, curvature))
  return out


def settled(road, offset=0., **kw):
  n = NudgeLaneKeep()
  assert not any(drive(n, road, 15, offset=offset, **kw))
  return n


def approach(n, road, offset, frames=120, **kw):
  """Drift (at most 0.4 m/s) toward `offset`; returns the nudge states on the way."""
  return drive(n, road, frames, offset=offset, **kw)


class TestTriggerPoint:
  def test_centered_no_nudge(self):
    road = Road()
    n = settled(road)
    assert not any(drive(n, road, 100, offset=0.))

  def test_no_nudge_short_of_the_start_point(self):
    road = Road(step=0.004)  # slow drift (0.08 m/s), so the look ahead adds only 4 cm
    n = settled(road)
    assert not any(drive(n, road, 250, offset=offset_for_right_gap(TRIGGER_POINTS[1] + 0.08)))

  def test_starts_before_the_line_now(self):
    """User, 22 Dec: "early" (then 1.10 m) acted at the line. The default now starts further out than that."""
    road = Road(step=0.004)
    n = settled(road)
    assert drive(n, road, 250, offset=offset_for_right_gap(1.10))[-1]
    assert TRIGGER_POINTS[1] > 1.10 and TRIGGER_POINTS[0] > TRIGGER_POINTS[1] > TRIGGER_POINTS[2]

  def test_nudges_at_the_line(self):
    road = Road()
    n = settled(road)
    out = drive(n, road, 60, offset=offset_for_right_gap(TRIGGER_POINTS[1] - 0.02))
    assert out[-1] and n.side == nlk.RIGHT

  def test_early_and_late_options(self):
    road = Road()
    early = settled(road)
    early.set_options(0, 1)
    assert drive(early, road, 60, offset=offset_for_right_gap(TRIGGER_POINTS[0] - 0.05))[-1]
    road = Road(step=0.004)  # slow drift, so the look ahead adds only a few centimetres
    early = settled(road)
    early.set_options(0, 1)
    assert not any(drive(early, road, 250, offset=offset_for_right_gap(TRIGGER_POINTS[0] + 0.08)))
    road = Road(step=0.004)
    late = settled(road)
    late.set_options(2, 1)
    assert not any(drive(late, road, 250, offset=offset_for_right_gap(TRIGGER_POINTS[2] + 0.06)))
    assert drive(late, road, 60, offset=offset_for_right_gap(TRIGGER_POINTS[2] - 0.02))[-1]

  def test_bad_option_values_fall_back_to_defaults(self):
    n = NudgeLaneKeep()
    n.set_options(None, b"7")
    assert n.trigger_dist == TRIGGER_POINTS[1] and n.push_strength == nlk.PUSH_ACCELS[1]
    n.set_options(b"2", 0)
    assert n.trigger_dist == TRIGGER_POINTS[2] and n.push_strength == 0.

  def test_drifting_fast_starts_a_little_earlier_but_capped(self):
    road = Road()
    n = settled(road)
    gap = TRIGGER_POINTS[1] + 0.3
    assert not any(drive(n, road, 60, offset=offset_for_right_gap(gap)))
    hit = None
    for _ in range(80):  # 0.5 m/s toward the right line
      gap -= 0.5 * 0.05
      if any(drive(n, road, 1, offset=offset_for_right_gap(gap), jump=True)):
        hit = gap
        break
    assert hit is not None
    assert TRIGGER_POINTS[1] < hit <= TRIGGER_POINTS[1] + nlk.MAX_PREDICT + 0.03

  def test_left_side(self):
    road = Road()
    n = settled(road)
    assert drive(n, road, 60, offset=-offset_for_right_gap(TRIGGER_POINTS[1] - 0.05))[-1]
    assert n.side == nlk.LEFT


class TestLines:
  def test_weak_lines_ignored(self):
    road = Road()
    n = settled(road, prob=0.3)
    assert not any(drive(n, road, 90, offset=0.9, prob=0.3))
    road = Road()
    n = settled(road, std=0.85)
    assert not any(drive(n, road, 90, offset=0.9, std=0.85))

  def test_faint_lines_still_count(self):
    # any line the model reports with fair confidence counts (the earlier strict line test made nudges rare)
    road = Road()
    n = settled(road, prob=0.45, std=0.35)
    assert drive(n, road, 60, offset=0.9, prob=0.45, std=0.35)[-1]

  def test_no_wait_for_a_line_to_settle(self):
    # the half-second steady-line rule is gone: a line already at the start point acts after NEAR_CONFIRM_TIME
    road = Road()
    n = NudgeLaneKeep()
    out = drive(n, road, 10, offset=0.9, jump=True)
    assert out.index(True) <= int(nlk.NEAR_CONFIRM_TIME / n.dt) + CTRL_PER_MODEL
    assert not hasattr(nlk, "LINE_SETTLE_TIME") and not hasattr(nlk, "LINE_JUMP")

  def test_jumpy_line_at_the_start_point_still_nudges(self):
    road = Road()
    n = NudgeLaneKeep()
    out = []
    for i in range(60):
      out += drive(n, road, 1, offset=0.92 if i % 2 else 0.88, jump=True)
    assert any(out)

  def test_odd_lane_width_ignored(self):
    road = Road(width=5.8)  # two sets of lines in a work zone, or a lost line: no road edge, no path, nothing to go on
    n = settled(road)
    assert not any(drive(n, road, 90, offset=2.0))

  def test_line_lost_mid_nudge_lets_go(self):
    road = Road()
    n = settled(road)
    assert drive(n, road, 60, offset=0.9)[-1]
    out = drive(n, road, 20, offset=0.9, prob=0.2)
    assert not out[-1]


class TestNoLines:
  """Worn paint, construction, dirt roads: road edges and the model's planned path."""
  def test_road_edge_nudges_inside_the_edge(self):
    road = Road()
    trigger = TRIGGER_POINTS[1] + nlk.EDGE_MARGIN
    n = settled(road, prob=0.1, edge_gap=(3., trigger + 0.15))   # steady just outside the start point: quiet
    assert not any(drive(n, road, 60, offset=0., prob=0.1, edge_gap=(3., trigger + 0.15)))
    out = drive(n, road, 60, offset=0., prob=0.1, edge_gap=(3., trigger - 0.05))
    assert out[-1] and n.side == nlk.RIGHT and n.mode == nlk.LINE_MODE and n.push_accel > 0.

  def test_uncertain_road_edge_ignored(self):
    road = Road()
    n = settled(road, prob=0.1)
    assert not any(drive(n, road, 60, offset=0., prob=0.1, edge_gap=(3., 1.0), edge_std=0.9))

  def test_nearer_of_line_and_edge(self):
    road = Road()
    n = settled(road, edge_gap=(5., 5.))
    # line still 1.4 m away, kerb right next to the car: the kerb decides
    out = drive(n, road, 60, offset=offset_for_right_gap(1.4), edge_gap=(5., TRIGGER_POINTS[1] + nlk.EDGE_MARGIN - 0.05))
    assert out[-1] and n.side == nlk.RIGHT

  def test_path_nudges_on_an_unmarked_road(self):
    road = Road()
    n = settled(road, prob=0.1)
    # straight wheel, the model's path bends 0.3 m left of the car's line within 1 s: not yet
    assert not any(drive(n, road, 40, offset=0., prob=0.1, plan_y1=-0.3, curvature=0.))
    out = drive(n, road, 40, offset=0., prob=0.1, plan_y1=-(nlk.PATH_TRIGGERS[1] + 0.05), curvature=0.)
    assert out[-1] and n.mode == nlk.PATH_MODE and n.side == nlk.RIGHT and n.push_accel > 0.   # heading right: push left

  def test_path_uses_the_cars_actual_curvature(self):
    # on a left bend the model's path is far left of a straight line; a car already turning with it is fine
    road = Road()
    n = settled(road, prob=0.1)
    v, plan = 25., -3.0
    k = 2 * plan / v ** 2   # openpilot's curvature is right-positive, like the model's y: a left bend is negative
    assert not any(drive(n, road, 60, offset=0., prob=0.1, plan_y1=plan, curvature=k))
    out = drive(n, road, 60, offset=0., prob=0.1, plan_y1=plan, curvature=k * 0.8)   # turning in too little
    assert out[-1] and n.side == nlk.RIGHT

  def test_path_left_side_and_release(self):
    road = Road()
    n = settled(road, prob=0.1)
    assert drive(n, road, 40, offset=0., prob=0.1, plan_y1=0.6, curvature=0.)[-1]
    assert n.side == nlk.LEFT and n.push_accel < 0.
    out = drive(n, road, 40, offset=0., prob=0.1, plan_y1=0.05, curvature=0.)
    assert not out[-1]

  def test_path_waits_where_there_is_a_line(self):
    # with a good line on that side the line decides, so drifting inside the lane doesn't nudge early
    road = Road()
    n = settled(road)
    assert not any(drive(n, road, 60, offset=0.3, plan_y1=-0.9, curvature=0.))

  def test_no_path_without_actual_curvature(self):
    road = Road()
    n = settled(road, prob=0.1)
    assert not any(drive(n, road, 40, offset=0., prob=0.1, plan_y1=-0.9))

  def test_path_options(self):
    for point, trig in enumerate(nlk.PATH_TRIGGERS):
      road = Road()
      n = settled(road, prob=0.1)
      n.set_options(point, 1)
      assert not any(drive(n, road, 30, offset=0., prob=0.1, plan_y1=-(trig - 0.05), curvature=0.))
      assert drive(n, road, 30, offset=0., prob=0.1, plan_y1=-(trig + 0.05), curvature=0.)[-1]


def test_armed_cue_logic():
  assert nlk.nudge_armed(True, True, False, 25.)
  assert not nlk.nudge_armed(True, True, True, 25.)      # cruise main on: full centring instead
  assert not nlk.nudge_armed(True, False, False, 25.)    # MADS lane keeping off
  assert not nlk.nudge_armed(False, True, False, 25.)
  assert not nlk.nudge_armed(True, True, False, 19 / 3.6)


class TestNudgeLifecycle:
  def test_holds_centre_then_lets_go(self):
    """Toyota-style: back near the line's start point isn't the end; it holds the car near the centre and lets go only
    after it has been centred and steady for HOLD_TIME."""
    road = Road()
    n = settled(road)
    assert drive(n, road, 60, offset=0.85)[-1]
    out = drive(n, road, 50, offset=0.)          # back to the centre (0.4 m/s, about 2.1 s), then steady
    assert all(out) and n.phase == nlk.HOLD     # still holding well after reaching the line's start point
    out = drive(n, road, int((nlk.HOLD_TIME + 1.) / 0.05), offset=0.)
    assert not out[-1]                          # let go once centred and steady for HOLD_TIME
    held = out.index(False) * n.dt + 50 * 0.05 - 2.1
    assert nlk.HOLD_TIME <= held + 0.5

  def test_no_letting_go_while_swinging(self):
    road = Road(step=0.01)                       # 0.2 m/s sideways, faster than CENTRE_SPEED
    n = settled(road)
    assert drive(n, road, 120, offset=0.85)[-1]
    out = drive(n, road, int(nlk.HOLD_TIME / 0.05) + 20, offset=-0.6)  # swinging through the centre
    assert all(out)

  def test_swing_to_other_line_corrects_from_that_side(self):
    road = Road()
    n = settled(road)
    assert drive(n, road, 60, offset=0.85)[-1] and n.side == nlk.RIGHT
    out = drive(n, road, 120, offset=-0.85)      # over to the left line without letting go
    assert all(out) and n.side == nlk.LEFT and n.push_accel < 0.   # now pushes to the right

  def test_never_longer_than_max(self):
    road = Road()
    n = settled(road)
    out = drive(n, road, int(MAX_ACTIVE_TIME / 0.05) + 10, offset=0.9)
    start = out.index(True)
    assert all(out[start:start + int(MAX_ACTIVE_TIME / n.dt) - 1])
    assert not any(out[start + int(MAX_ACTIVE_TIME / n.dt) + 2:])  # pauses after the longest nudge

  def test_driver_intent_wins(self):
    road = Road()
    n = settled(road)
    assert not any(drive(n, road, 60, offset=0.4))
    assert not any(drive(n, road, 20, offset=0.9, cs=_cs(rightBlinker=True)))
    assert not any(drive(n, road, 5, offset=0.9))  # blinker cooldown
    road = Road()
    n2 = settled(road)
    assert drive(n2, road, 60, offset=0.9)[-1]
    # the driver steering the same way as the nudge (back toward the centre: right line, so to the left, +torque) helps
    assert drive(n2, road, 5, offset=0.9, cs=_cs(steeringPressed=True, steeringTorque=150.))[-1]
    # steering toward the line ends it
    assert not drive(n2, road, 1, offset=0.9, cs=_cs(steeringPressed=True, steeringTorque=-150.))[-1]
    # a nudge can start again the moment the driver lets go
    assert drive(n2, road, 3, offset=0.9)[-1]   # just the usual 0.1 s confirm

  def test_works_from_20_kph(self):
    road = Road()
    n = settled(road)
    assert drive(n, road, 60, offset=0.9, cs=_cs(vEgo=21 / 3.6))[-1]
    road = Road()
    n = settled(road)
    assert not any(drive(n, road, 60, offset=0.9, cs=_cs(vEgo=19 / 3.6)))


class TestPush:
  def test_push_is_away_from_the_line_and_fades(self):
    road = Road(step=0.004)
    n = settled(road)
    drive(n, road, 230, offset=offset_for_right_gap(TRIGGER_POINTS[1] - 0.05))
    assert n.active and n.push_accel == nlk.PUSH_ACCELS[1]   # right line: push to the left (+)
    assert n.curvature_offset(25.) < 0.   # openpilot's curvature: negative turns left
    drive(n, road, 40, offset=offset_for_right_gap(TRIGGER_POINTS[1] + 0.15))   # heading back slowly
    assert n.active and 0. < n.push_accel < nlk.PUSH_ACCELS[1]

  def test_no_push_once_heading_back_briskly(self):
    road = Road(step=0.004)
    n = settled(road)
    drive(n, road, 230, offset=offset_for_right_gap(TRIGGER_POINTS[1] - 0.05))
    road.step = 0.025   # 0.5 m/s back toward the lane centre
    drive(n, road, 20, offset=0.)
    # no more push away from the line; holding now, it damps the swing instead (a little to the right, toward the line)
    assert n.active and n.phase == nlk.HOLD and n.push_accel < 0.
    road = Road(step=0.004)
    n = settled(road)
    drive(n, road, 230, offset=-offset_for_right_gap(TRIGGER_POINTS[1] - 0.05))
    assert n.push_accel < 0. and n.curvature_offset(25.) > 0.   # left line: push to the right (openpilot: + = right)

  def test_strength_options(self):
    for strength, accel in enumerate(nlk.PUSH_ACCELS):
      road = Road()
      n = settled(road)
      n.set_options(1, strength)
      drive(n, road, 60, offset=0.9)
      assert n.active and abs(n.push_accel) == accel

  def test_no_offset_outside_a_nudge(self):
    road = Road()
    n = settled(road)
    assert n.curvature_offset(25.) == 0.

  def test_offset_stays_within_the_chosen_push_at_low_speed(self):
    road = Road()
    n = settled(road)
    n.set_options(1, 2)
    drive(n, road, 60, offset=0.9, cs=_cs(vEgo=21 / 3.6))
    assert n.active
    assert abs(n.curvature_offset(21 / 3.6)) * (21 / 3.6) ** 2 <= nlk.PUSH_ACCELS[2] + 1e-6


class TestNudgeMode:
  """Nudge-only lane keeping only with the cruise main button fully off; main button on = stock MADS centring."""
  @staticmethod
  def _cs(main_on):
    return NS(cruiseState=NS(available=main_on))

  def test_main_off_nudges(self):
    from openpilot.sunnypilot.fork.nudge_lane_keep import nudge_mode
    assert nudge_mode(True, True, self._cs(False), False)

  def test_main_on_without_set_speed_centres(self):
    from openpilot.sunnypilot.fork.nudge_lane_keep import nudge_mode
    assert not nudge_mode(True, True, self._cs(True), False)

  def test_engaged_centres(self):
    from openpilot.sunnypilot.fork.nudge_lane_keep import nudge_mode
    assert not nudge_mode(True, True, self._cs(True), True)
    assert not nudge_mode(True, True, self._cs(False), True)


def test_brief_steering_wobble_off_the_path_is_ignored():
  road = Road()
  n = settled(road, prob=0.1)
  frames = int(nlk.PATH_CONFIRM_TIME / 0.05) - 2
  assert not any(drive(n, road, frames, offset=0., prob=0.1, plan_y1=-0.8, curvature=0.))
  assert not any(drive(n, road, 20, offset=0., prob=0.1, plan_y1=0., curvature=0.))


class TestSteersAwayFromTheLine:
  """The push must steer the car away from the line in openpilot's own sign convention.

  openpilot's curvature is right-positive (tools/lateral_maneuvers/lateral_maneuversd.py: "step right" is +0.5 m/s^2,
  desiredCurvature = baseline + accel / v^2; controlsd's actual curvature is minus the vehicle model's left-positive
  steering curvature). An earlier build added the push with the opposite sign, so it steered toward the line it was
  meant to keep the car off. This drives a point-mass car on the controlsd curvature, model path left out (gentle
  steering straight ahead), and checks that a nudge moves the car back inside.
  """
  @staticmethod
  def _run(side_sign):
    road = Road(step=1.0)
    n = settled(road)
    v, dt = 25., 0.01
    y = side_sign * offset_for_right_gap(TRIGGER_POINTS[1] - 0.05)   # m right of the lane centre, past the start point
    psi = 0.                                                         # heading, right-positive like y
    start = y
    nudged = False
    for i in range(int(1.5 / dt)):
      if i % CTRL_PER_MODEL == 0:
        m = road.model(offset=y, jump=True)
      nudged = n.should_nudge(m, _cs(vEgo=v), 0.) or nudged
      curvature = n.curvature_offset(v)          # what controlsd adds to the model's curvature (+ = right)
      psi += v * curvature * dt
      y += v * np.sin(psi) * dt
    return start, y, nudged

  def test_right_line_pushes_left(self):
    start, end, nudged = self._run(+1)
    assert nudged and end < start - 0.1

  def test_left_line_pushes_right(self):
    start, end, nudged = self._run(-1)
    assert nudged and end > start + 0.1


def test_path_drift_follows_openpilots_curvature_sign():
  # straight plan, the car turning right on its own (openpilot: + curvature): heading off the path to the right
  road = Road()
  n = settled(road, prob=0.1)
  k = 2 * (nlk.PATH_TRIGGERS[1] + 0.1) / 25. ** 2
  out = drive(n, road, 40, offset=0., prob=0.1, plan_y1=0., curvature=k)
  assert out[-1] and n.side == nlk.RIGHT and n.curvature_offset(25.) < 0.   # pushes back left



def closed_loop(strength, point, drift, side=1, seconds=20., v_ego=25.):
  """The car drifts toward a line with nobody steering. While a nudge steers: model path (stand-in: PD toward the lane
  centre) + push, through a 0.3 s actuator lag. Returns (furthest toward the first line, furthest toward the other),
  up to 2 s after the nudge lets go."""
  n = NudgeLaneKeep()
  n.set_options(point, strength)
  road = Road(step=10.)
  y, v, a = 0., drift * side, 0.
  ys, model, was_active, released_at = [], None, False, None
  cs = NS(vEgo=v_ego, leftBlinker=False, rightBlinker=False, steeringPressed=False, steeringTorque=0.)
  for i in range(int(seconds / n.dt)):
    if i % CTRL_PER_MODEL == 0:
      model = road.model(y, jump=True)
    active = n.should_nudge(model, cs, None)
    if was_active and not active and released_at is None:
      released_at = i
    was_active = was_active or active
    if released_at is not None and i - released_at > 2. / n.dt:
      break   # after letting go nobody steers here (no driver, no heading): only the nudge itself is judged
    a_cmd = (-0.35 * y - 1.0 * v - n.push_accel) if active else 0.   # y and v right-positive, push_accel left-positive
    a += (a_cmd - a) * n.dt / 0.3
    v += a * n.dt
    y += v * n.dt
    ys.append(y * side)
  return max(ys), -min(ys)


def test_closed_loop_no_swing_to_the_other_line():
  """User, 22 Dec: early + strong pushed them from one line all the way to the other. Tyre on the line is about
  0.88 m from the centre in a 3.6 m lane (car half width 0.92)."""
  for strength in range(3):
    for point in range(3):
      for drift in (0.2, 0.35, 0.5):
        for side in (1, -1):
          toward, other = closed_loop(strength, point, drift, side)
          assert other < 0.5, (strength, point, drift, side, other)
          assert toward < 1.15, (strength, point, drift, side, toward)
