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
