from openpilot.common.constants import CV
from openpilot.sunnypilot.fork.cruise_modes import (CruiseModes, SWITCHED_CLASSIC, SWITCHED_SMART, CLASSIC_UNAVAILABLE,
                                                    HOLD_TIME)

DT = 0.01
FAST = 80 * CV.KPH_TO_MS


def _ev(pressed):
  return [pressed]


def _hold(cm, seconds, v_ego=FAST, start=0.0):
  """Press, hold, release. Returns every change seen and whether the release was used."""
  changes = []
  t = start
  c, _ = cm.update(_ev(True), v_ego, t, True)
  changes.append(c)
  while t < start + seconds:
    t += DT
    c, _ = cm.update([], v_ego, t, True)
    changes.append(c)
  c, used = cm.update(_ev(False), v_ego, t + DT, True)
  changes.append(c)
  return [c for c in changes if c], used


def test_starts_in_smart():
  assert not CruiseModes().classic


def test_short_press_keeps_mode_and_distance_change():
  cm = CruiseModes()
  changes, used = _hold(cm, 0.3)
  assert changes == [] and not used and not cm.classic


def test_long_press_switches_once_per_hold():
  cm = CruiseModes()
  changes, used = _hold(cm, HOLD_TIME + 2.0)
  assert changes == [SWITCHED_CLASSIC] and used and cm.classic
  changes, used = _hold(cm, HOLD_TIME + 0.1, start=10.0)
  assert changes == [SWITCHED_SMART] and used and not cm.classic


def test_classic_needs_speed():
  cm = CruiseModes()
  changes, _ = _hold(cm, HOLD_TIME + 0.1, v_ego=20 * CV.KPH_TO_MS)
  assert changes == [CLASSIC_UNAVAILABLE] and not cm.classic


def test_classic_drops_to_smart_when_slow():
  cm = CruiseModes()
  _hold(cm, HOLD_TIME + 0.1)
  assert cm.classic
  change, _ = cm.update([], 24 * CV.KPH_TO_MS, 20.0, True)
  assert change == SWITCHED_SMART and not cm.classic


def test_toggle_off_resets():
  cm = CruiseModes()
  _hold(cm, HOLD_TIME + 0.1)
  cm.update([], FAST, 20.0, False)
  assert not cm.classic


def test_no_button_no_change():
  cm = CruiseModes()
  change, _ = cm.update([], FAST, 5.0, True)
  assert change is None and not cm.classic


def _tap(cm, t, v_ego=FAST, length=0.15):
  """A short press at time t. Returns (change, release used, undo_tap) from the release frame."""
  cm.update(_ev(True), v_ego, t, True)
  change, used = cm.update(_ev(False), v_ego, t + length, True)
  return change, used, cm.undo_tap


def test_double_tap_switches_and_undoes_the_first_distance_step():
  cm = CruiseModes()
  assert _tap(cm, 0.0) == (None, False, False)   # first tap: a normal following-distance press
  assert _tap(cm, 0.4) == (SWITCHED_CLASSIC, True, True)
  assert cm.classic
  cm.update([], FAST, 0.6, True)
  assert not cm.undo_tap   # only on the switching frame
  assert _tap(cm, 5.0) == (None, False, False)
  assert _tap(cm, 5.45) == (SWITCHED_SMART, True, True)
  assert not cm.classic


def test_slow_taps_stay_distance_presses():
  cm = CruiseModes()
  assert _tap(cm, 0.0) == (None, False, False)
  assert _tap(cm, 1.5) == (None, False, False)
  assert not cm.classic


def test_triple_tap_switches_once():
  cm = CruiseModes()
  _tap(cm, 0.0)
  assert _tap(cm, 0.3)[0] == SWITCHED_CLASSIC
  assert _tap(cm, 0.6) == (None, False, False)
  assert cm.classic


def test_double_tap_classic_needs_speed():
  cm = CruiseModes()
  _tap(cm, 0.0, v_ego=20 * CV.KPH_TO_MS)
  assert _tap(cm, 0.4, v_ego=20 * CV.KPH_TO_MS) == (CLASSIC_UNAVAILABLE, True, True)
  assert not cm.classic


def test_double_tap_needs_engaged_cruise():
  cm = CruiseModes()
  cm.update(_ev(True), FAST, 0.0, False)
  cm.update(_ev(False), FAST, 0.1, False)
  cm.update(_ev(True), FAST, 0.3, False)
  change, used = cm.update(_ev(False), FAST, 0.4, False)
  assert change is None and not used and not cm.classic


def test_hold_after_a_tap_switches_once():
  cm = CruiseModes()
  _tap(cm, 0.0)
  changes, used = _hold(cm, HOLD_TIME + 0.2, start=0.3)
  assert changes == [SWITCHED_CLASSIC] and used and not cm.undo_tap
