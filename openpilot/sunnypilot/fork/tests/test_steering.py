import itertools
import math
import random

import pytest

from openpilot.sunnypilot.fork import settings_file as sf
from openpilot.sunnypilot.fork import steering as st
from openpilot.sunnypilot.fork import steering_report as rep
from openpilot.sunnypilot.fork.park import FORK_DRIVING_KEYS

DT = 0.01


# ---- settings ----

def test_settings_numbers_match():
  assert (sf.STEER_STRENGTH_MIN, sf.STEER_STRENGTH_MAX, sf.STEER_STRENGTH_STEP, sf.STEER_STRENGTH_DEFAULT) == \
         (st.STEER_STRENGTH_MIN, st.STEER_STRENGTH_MAX, st.STEER_STRENGTH_STEP, st.STEER_STRENGTH_DEFAULT)
  assert (sf.CURVE_OFFSET_MIN, sf.CURVE_OFFSET_MAX, sf.CURVE_OFFSET_STEP, sf.CURVE_OFFSET_DEFAULT) == \
         (st.CURVE_OFFSET_MIN, st.CURVE_OFFSET_MAX, st.CURVE_OFFSET_STEP, st.CURVE_OFFSET_DEFAULT)
  for k in ("ForkSteerStrength", "ForkCurveCentring", "ForkCurveOffset"):
    assert k in sf.BY_KEY and k in FORK_DRIVING_KEYS


def test_defaults_keep_strength_stock_and_lane_centre():
  assert st.strength_scale(None) == 1.0
  assert st.curve_offset_m(None) == 0.0
  assert sf.BY_KEY["ForkSteerStrength"].default == 100
  assert sf.BY_KEY["ForkCurveOffset"].default == 0
  assert sf.BY_KEY["ForkCurveCentring"].default is True


@pytest.mark.parametrize("value,scale", [(70, 0.7), ("150", 1.5), (100, 1.0), (75, 1.0), (200, 1.0), ("x", 1.0), (60, 1.0)])
def test_strength_scale(value, scale):
  assert st.strength_scale(value) == pytest.approx(scale)


@pytest.mark.parametrize("value,m", [(-30, -0.3), (50, 0.5), ("20", 0.2), (25, 0.0), (60, 0.0), (b"10", 0.1)])
def test_curve_offset(value, m):
  assert st.curve_offset_m(value) == pytest.approx(m)


@pytest.mark.parametrize("text,value", [("+20", 20), ("20 cm", 20), ("-30", -30), ("0", 0), ("50cm", 50)])
def test_settings_file_curve_offset(text, value):
  assert sf.BY_KEY["ForkCurveOffset"].check(text) == (value, "")


@pytest.mark.parametrize("text", ["-40", "60", "15", "left"])
def test_settings_file_curve_offset_rejects(text):
  assert sf.BY_KEY["ForkCurveOffset"].check(text)[0] is None


@pytest.mark.parametrize("text,value", [("110", 110), ("110 %", 110), ("70%", 70)])
def test_settings_file_strength(text, value):
  assert sf.BY_KEY["ForkSteerStrength"].check(text) == (value, "")


def test_settings_file_strength_rejects():
  for text in ("160", "65", "105"):
    assert sf.BY_KEY["ForkSteerStrength"].check(text)[0] is None


# ---- steering strength ----

class FakeLac:
  def __init__(self):
    self.limits_updates = 0
    self.torque_from_lateral_accel = lambda a, p: a / p
    self.lateral_accel_from_torque = lambda t, p: t * p

  def update_limits(self):
    self.limits_updates += 1


def test_strength_wrap_identity_at_stock():
  lac = FakeLac()
  s = st.wrap_steer_strength(lac)
  assert lac.torque_from_lateral_accel(2.0, 2.0) == pytest.approx(1.0)
  s.set_scale(1.0)
  assert lac.limits_updates == 0


def test_strength_wrap_scales_both_ways_and_keeps_full_torque_clamp():
  lac = FakeLac()
  s = st.wrap_steer_strength(lac)
  s.set_scale(1.2)
  assert lac.limits_updates == 1
  assert lac.torque_from_lateral_accel(1.0, 2.35) == pytest.approx(1.2 / 2.35)
  # the PID clamp in lateral accel still maps to exactly full torque
  clamp = lac.lateral_accel_from_torque(1.0, 2.35)
  assert lac.torque_from_lateral_accel(clamp, 2.35) == pytest.approx(1.0)
  s.set_scale(5.0)  # out of range is clipped
  assert s.scale == pytest.approx(1.5)


def test_strength_wrap_skips_other_controllers():
  assert st.wrap_steer_strength(object()) is None


# ---- curve position ----

def lines_for(pos, width=3.6, q=0.9):
  return (-width / 2 - pos, width / 2 - pos, q, q)


def simulate(enabled=True, offset_cm=0, cut=0.35, v=22., radius=250., side=1, t_curve=12., noise=0., camera_bias=0.,
             override_at=None, jump_at=None, kpm=0.4, kdm=1.2, lag=0.2):
  """A road-relative model of the car: the 'model' follows the road but likes a line `cut` m inside the curve, and
  closes position errors itself (kpm, kdm). The fork's correction rides on top. Returns (t, pos, accel, offset) samples."""
  rnd = random.Random(1)
  cp = st.CurvePosition()
  cp.set_options(enabled, offset_cm)
  y = yd = k_act = 0.
  out = []
  t_start = 40.
  for i in range(int((t_start + t_curve + 10) / DT)):
    t = i * DT
    in_curve = t_start <= t < t_start + t_curve
    k_road = side / radius if in_curve else 0.
    y_pref = cut * side if in_curve else 0.
    k_model = k_road + (kpm * (y_pref - y) - kdm * yd) / v ** 2
    lines, dtl = None, 0.
    if i % 5 == 0:
      pos = y + camera_bias + rnd.gauss(0., noise)
      if jump_at is not None and jump_at <= t < jump_at + 0.5:
        pos += 0.8
      lines, dtl = lines_for(pos), 0.05
    override = override_at is not None and t >= override_at
    dk = cp.update(DT, v, k_model, lines, dtl, True, override)
    k_act += (k_model + dk - k_act) * DT / lag
    yd += (k_act - k_road) * v ** 2 * DT
    y += yd * DT
    out.append((t, y, cp.accel, dk))
  return out


def at(out, t):
  return out[int(round(t / DT))]


def test_without_fork_the_model_hugs_the_inside():
  out = simulate(enabled=False)
  assert at(out, 51.9)[1] > 0.3


@pytest.mark.parametrize("side", [1, -1])
def test_holds_the_lane_centre_in_curves(side):
  out = simulate(side=side)
  assert abs(at(out, 51.9)[1]) < 0.08
  # never pushed out past 15 cm, and the correction stays gentle
  assert min(y * side for _, y, _, _ in out) > -0.15
  assert max(abs(a) for _, _, a, _ in out) <= st.ACCEL_MAX + 1e-6


def test_correction_steers_outward():
  out = simulate(side=1)
  # right curve: outward is left, openpilot curvature is right-positive
  dks = [dk for t, _, _, dk in out if 42 < t < 50]
  assert max(dks) <= 1e-9 and min(dks) < 0


@pytest.mark.parametrize("offset_cm", [20, 50, -30])
def test_curve_position_offset(offset_cm):
  out = simulate(offset_cm=offset_cm)
  assert at(out, 51.9)[1] == pytest.approx(-offset_cm / 100., abs=0.08)


def test_straight_road_untouched():
  out = simulate(t_curve=0.)
  assert all(dk == 0. for _, _, _, dk in out)


def test_camera_bias_is_learned_on_straights():
  # lines say the car sits 15 cm right on straight road: that is its centre, curves hold the same spot
  out = simulate(camera_bias=0.15)
  assert abs(at(out, 51.9)[1]) < 0.08


def test_noisy_lines_stay_smooth():
  out = simulate(noise=0.08)
  assert abs(at(out, 51.9)[1]) < 0.12
  accels = [a for _, _, a, _ in out]
  assert max(abs(b - a) for a, b in itertools.pairwise(accels)) <= st.JERK_MAX * DT * 1.001


def test_steering_press_hands_back():
  out = simulate(override_at=46.)
  assert abs(at(out, 45.9)[2]) > 0.05
  assert at(out, 46.5)[2] == 0. and at(out, 46.5)[3] == 0.


def test_line_jump_pauses():
  out = simulate(jump_at=46.)
  # a lane line jump (exit, merge) must not yank the car: the correction doesn't jump toward the new 'centre'
  accels = [a for t, _, a, _ in out if 45.9 < t < 47.6]
  assert max(accels) - min(accels) < 0.3


def test_inactive_or_off_returns_zero():
  cp = st.CurvePosition()
  assert cp.update(DT, 22., 0.004, lines_for(0.3), 0.05, False, False) == 0.
  cp.set_options(False, 0)
  for _ in range(100):
    assert cp.update(DT, 22., 0.004, lines_for(0.3), 0.05, True, False) == 0.


def test_slow_speed_untouched():
  cp = st.CurvePosition()
  for i in range(500):
    dk = cp.update(DT, 6., 0.05, lines_for(0.4) if i % 5 == 0 else None, 0.05, True, False)
    assert dk == 0.


def test_s_bend_never_pushes_into_the_new_curve():
  cp = st.CurvePosition()
  dks = []
  for i in range(1200):
    k = 0.004 if i < 600 else -0.004
    pos = 0.35 if i < 600 else -0.1    # inside of the right curve, then slightly inside the left one
    dks.append(cp.update(DT, 22., k, lines_for(pos) if i % 5 == 0 else None, 0.05, True, False))
  # just after the switch the left-curve side must not get a rightward (inward for the left curve) correction
  # beyond what fades from the right curve
  assert all(dk <= 1e-9 for dk in dks[:600])
  assert dks[-1] >= 0.  # left curve, car inside: pushed right (outward)


# ---- report ----

def test_decode_cam_lta():
  # request bit, angle +10 deg -> raw 174.5 -> 175 = 0x00AF
  assert rep.decode_cam_lta(bytes([0x01, 0x00, 0xAF, 0, 0, 0, 0, 0])) == (True, pytest.approx(175 * 0.0573))
  req, ang = rep.decode_cam_lta(bytes([0x00, 0xFF, 0x51, 0, 0, 0, 0, 0]))
  assert not req and ang == pytest.approx(-175 * 0.0573)


def rows_for(saturate: bool, inward: float = 0.3):
  rows = []
  t = 0.
  for _ in range(6000):     # 60 s at 100 Hz
    curve = 20. <= t < 40.
    desired = 2.6 if curve else 0.
    actual = 2.1 if (curve and saturate) else desired
    out = 1.0 if (curve and saturate) else (0.5 if curve else 0.02)
    pos = inward if curve else 0.05
    rows.append(rep.Row(t=t, v=22., active=True, pressed=False, desired=desired, actual=actual, cmd=out, out=out,
                        eps=1400. * out, rate=5., angle=20. if curve else 0., lane_pos=pos))
    t += 0.01
  return rows


def test_report_torque_ran_out():
  text = rep.analyse(rows_for(True), rep.Meta(segments=1))
  assert "torque ran out in those curves" in text
  assert "wanted 2.6 m/s^2, got 2.1" in text


def test_report_torque_to_spare_and_lane_position():
  text = rep.analyse(rows_for(False, inward=0.3), rep.Meta(segments=1, laf=2.8, friction=0.12, learned=True, delay=0.2))
  assert "torque never ran out" in text
  assert "right-hand curves: +25 cm toward the inside" in text
  assert "84 % of the stock torque" in text


def test_report_nothing_steered():
  rows = [rep.Row(t=i * 0.01, v=5., active=False, pressed=False, desired=0., actual=0., cmd=0., out=0., eps=0., rate=0.,
                  angle=0.) for i in range(100)]
  assert "Nothing to check" in rep.analyse(rows, rep.Meta(segments=1))


def test_report_camera_compare():
  rows = rows_for(False)
  for r in rows:
    if r.desired:
      r.cam_req, r.cam_angle = True, r.angle + 3.
  text = rep.analyse(rows, rep.Meta(segments=1, cam_frames=2000))
  assert "wanted 3.0 deg more wheel angle" in text


def test_report_runs_without_openpilot_imports():
  # the analysis half is plain python so it can be tested off the device
  assert math.isfinite(rep.STOCK_LAT_ACCEL_FACTOR)


# ---- controlsd hook ----

class FakeSM(dict):
  def __init__(self, model, updated=True, maneuver=False):
    super().__init__(modelV2=model)
    self.updated = {'modelV2': updated}
    self.logMonoTime = {'modelV2': 0}
    self.valid = {'lateralManeuverPlan': maneuver}


def _model(pos):
  from types import SimpleNamespace as NS
  yl, yr, _, _ = lines_for(pos)
  return NS(laneLines=[NS(y=[-5.]), NS(y=[yl]), NS(y=[yr]), NS(y=[5.])], laneLineProbs=[0.1, 0.9, 0.9, 0.1],
            laneLineStds=[1., 0.2, 0.2, 1.])


def test_controls_hook():
  from types import SimpleNamespace as NS
  from openpilot.sunnypilot.selfdrive.controls.controlsd_ext import ControlsExt
  ext = NS(fork_curve_position=st.CurvePosition(), _fork_lines_time=0., fork_nudging=False)
  cs = NS(vEgo=22., steeringPressed=False, leftBlinker=False, rightBlinker=False)
  dks = []
  for i in range(400):
    sm = FakeSM(_model(0.35), updated=(i % 5 == 0))
    sm.logMonoTime['modelV2'] = int(i * 0.01 * 1e9)
    dks.append(ControlsExt.fork_curve_curvature(ext, sm, cs, 0.004, True, False))
  assert dks[-1] < 0.   # right curve, car inside: pushed left
  # nudging, a maneuver plan or a lane change switch it off
  ext.fork_nudging = True
  for _ in range(300):
    dk = ControlsExt.fork_curve_curvature(ext, FakeSM(_model(0.35)), cs, 0.004, True, False)
  assert dk == 0.
  ext.fork_nudging = False
  for _ in range(300):
    dk = ControlsExt.fork_curve_curvature(ext, FakeSM(_model(0.35)), cs, 0.004, True, True)
  assert dk == 0.


def test_lane_lines_quality():
  m = _model(0.)
  assert st.lane_lines(m)[2:] == (0.9, 0.9)
  m.laneLineStds = [1., 0.9, 0.2, 1.]
  assert st.lane_lines(m)[2] == 0.
  assert st.lane_lines(object()) is None
