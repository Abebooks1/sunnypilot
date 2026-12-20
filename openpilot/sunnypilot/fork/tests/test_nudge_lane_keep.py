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

  def model(self, offset, prob=0.9, std=0.08, width=None, jump=False):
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
    return NS(frameId=self.frame, laneLines=lines, laneLineProbs=[0.5, prob, prob, 0.5], laneLineStds=[0.3, std, std, 0.3])


def _cs(**kw):
  d = {'vEgo': 25., 'leftBlinker': False, 'rightBlinker': False, 'steeringPressed': False}
  d.update(kw)
  return NS(**d)


def offset_for_right_gap(gap):
  """Car offset (m right of centre) that puts the car's centre `gap` m from the right line's middle (3.6 m lane)."""
  return 1.8 - gap


def drive(nudge, road, frames, cs=None, **model_kw):
  """Feed `frames` model frames, each seen by 5 control frames; returns the nudge state per control frame."""
  cs = cs or _cs()
  out = []
  for _ in range(frames):
    m = road.model(**model_kw)
    for _ in range(CTRL_PER_MODEL):
      out.append(nudge.should_nudge(m, cs))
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

  def test_no_nudge_before_the_line(self):
    road = Road()
    n = settled(road)
    assert not any(drive(n, road, 60, offset=offset_for_right_gap(TRIGGER_POINTS[1] + 0.12)))

  def test_old_start_point_is_now_quiet(self):
    # the first version started 1.15 m from the line's middle (tyre about 17 cm from the paint)
    road = Road()
    n = settled(road)
    assert not any(drive(n, road, 60, offset=offset_for_right_gap(1.15)))

  def test_nudges_at_the_line(self):
    road = Road()
    n = settled(road)
    out = drive(n, road, 60, offset=offset_for_right_gap(TRIGGER_POINTS[1] - 0.02))
    assert out[-1] and n.side == nlk.RIGHT

  def test_early_and_late_options(self):
    road = Road()
    early = settled(road)
    early.set_options(0, 1)
    assert drive(early, road, 60, offset=offset_for_right_gap(1.04))[-1]
    road = Road(step=0.004)  # slow drift, so the short look ahead adds only a centimetre or two
    late = settled(road)
    late.set_options(2, 1)
    assert not any(drive(late, road, 250, offset=offset_for_right_gap(0.95)))
    assert drive(late, road, 60, offset=offset_for_right_gap(0.89))[-1]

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


class TestPoorLines:
  def test_low_probability_or_wide_spread_ignored(self):
    road = Road()
    n = settled(road, prob=0.4)
    assert not any(drive(n, road, 90, offset=0.9, prob=0.4))
    road = Road()
    n = settled(road, std=0.35)
    assert not any(drive(n, road, 90, offset=0.9, std=0.35))

  def test_new_line_must_settle_first(self):
    road = Road()
    n = NudgeLaneKeep()
    out = drive(n, road, 30, offset=0.9, jump=True)
    assert out.index(True) >= int(nlk.LINE_SETTLE_TIME / 0.05) * CTRL_PER_MODEL

  def test_jumping_line_ignored(self):
    # a construction-zone line that jumps between frames never settles, so it never starts a nudge
    road = Road()
    n = NudgeLaneKeep()
    out = []
    for i in range(60):
      out += drive(n, road, 1, offset=0.9 if i % 2 else 0.4, jump=True)
    assert not any(out)

  def test_one_glitch_waits_again(self):
    road = Road()
    n = settled(road)
    assert not any(drive(n, road, 60, offset=0.6))
    drive(n, road, 1, offset=0.9 + 0.4, jump=True)  # a single 40 cm jump
    out = drive(n, road, 20, offset=0.9, jump=True)
    assert not any(out[:5 * CTRL_PER_MODEL]) and out[-1]

  def test_odd_lane_width_ignored(self):
    road = Road(width=5.4)  # two sets of lines in a work zone, or a lost line
    n = settled(road)
    assert not any(drive(n, road, 90, offset=1.8))

  def test_line_lost_mid_nudge_lets_go(self):
    road = Road()
    n = settled(road)
    assert drive(n, road, 60, offset=0.9)[-1]
    out = drive(n, road, 20, offset=0.9, prob=0.2)
    assert not out[-1]


class TestNudgeLifecycle:
  def test_releases_when_back_inside(self):
    road = Road()
    n = settled(road)
    assert drive(n, road, 60, offset=0.85)[-1]
    out = drive(n, road, 40, offset=0.3)
    assert out[0] and not out[-1]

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
    assert not any(drive(n, road, 60, offset=0.6))
    assert not any(drive(n, road, 20, offset=0.9, cs=_cs(rightBlinker=True)))
    assert not any(drive(n, road, 5, offset=0.9))  # blinker cooldown
    road = Road()
    n2 = settled(road)
    assert drive(n2, road, 60, offset=0.9)[-1]
    assert not drive(n2, road, 1, offset=0.9, cs=_cs(steeringPressed=True))[-1]
    # no nudge right after the driver steered
    assert not any(drive(n2, road, int(nlk.OVERRIDE_COOLDOWN / 0.05) - 2, offset=0.9))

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
    assert n.curvature_offset(25.) > 0.
    drive(n, road, 40, offset=offset_for_right_gap(TRIGGER_POINTS[1] + 0.15))   # heading back slowly
    assert n.active and 0. < n.push_accel < nlk.PUSH_ACCELS[1]

  def test_no_push_once_heading_back_briskly(self):
    road = Road(step=0.004)
    n = settled(road)
    drive(n, road, 230, offset=offset_for_right_gap(TRIGGER_POINTS[1] - 0.05))
    road.step = 0.025   # 0.5 m/s back toward the lane centre
    drive(n, road, 6, offset=0.)
    assert n.active and n.push_accel == 0.
    road = Road(step=0.004)
    n = settled(road)
    drive(n, road, 230, offset=-offset_for_right_gap(TRIGGER_POINTS[1] - 0.05))
    assert n.push_accel < 0. and n.curvature_offset(25.) < 0.   # left line: push to the right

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
