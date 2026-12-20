from openpilot.sunnypilot.fork.cruise_modes import CruiseModes, SWITCHED_CLASSIC, SWITCHED_SMART, HOLD_TIME

DT = 0.01


def _ev(pressed):
  return [pressed]


def _hold(cm, seconds, start=0.0, available=True):
  """Press, hold, release. Returns every change seen and whether the release was used."""
  changes = []
  t = start
  c, _ = cm.update(_ev(True), t, available)
  changes.append(c)
  while t < start + seconds:
    t += DT
    c, _ = cm.update([], t, available)
    changes.append(c)
  c, used = cm.update(_ev(False), t + DT, available)
  changes.append(c)
  return [c for c in changes if c], used


def _tap(cm, t, length=0.15, available=True):
  """A short press at time t. Returns (change, release used, undo_tap) from the release frame."""
  cm.update(_ev(True), t, available)
  change, used = cm.update(_ev(False), t + length, available)
  return change, used, cm.undo_tap


def test_starts_in_the_remembered_mode():
  assert not CruiseModes().classic
  assert CruiseModes(classic=True).classic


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


def test_no_speed_limit():
  # the mode no longer depends on speed at all: update() doesn't take one, and classic stays on at a standstill
  cm = CruiseModes()
  _hold(cm, HOLD_TIME + 0.1)
  for i in range(500):
    cm.update([], 5.0 + i * DT, True)
  assert cm.classic


def test_choice_survives_disengage_and_main_off():
  cm = CruiseModes()
  _hold(cm, HOLD_TIME + 0.1)
  cm.update([], 20.0, False)   # main button off / not available
  assert cm.classic
  changes, used = _hold(cm, HOLD_TIME + 0.5, start=30.0, available=False)
  assert changes == [] and not used and cm.classic   # presses with cruise off do nothing


def test_no_button_no_change():
  cm = CruiseModes()
  change, _ = cm.update([], 5.0, True)
  assert change is None and not cm.classic


def test_double_tap_switches_and_undoes_the_first_distance_step():
  cm = CruiseModes()
  assert _tap(cm, 0.0) == (None, False, False)   # first tap: a normal following-distance press
  assert _tap(cm, 0.4) == (SWITCHED_CLASSIC, True, True)
  assert cm.classic
  cm.update([], 0.6, True)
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


def test_double_tap_needs_cruise_main_on():
  cm = CruiseModes()
  _tap(cm, 0.0, available=False)
  assert _tap(cm, 0.3, available=False) == (None, False, False)
  assert not cm.classic


def test_hold_after_a_tap_switches_once():
  cm = CruiseModes()
  _tap(cm, 0.0)
  changes, used = _hold(cm, HOLD_TIME + 0.2, start=0.3)
  assert changes == [SWITCHED_CLASSIC] and used and not cm.undo_tap
