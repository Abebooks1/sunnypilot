from types import SimpleNamespace as NS

from openpilot.selfdrive.ui.sunnypilot.mici.onroad.brake_glow import is_braking


def _cs(pedal=False, hold=False):
  return NS(brakePressed=pedal, brakeHoldActive=hold)


def test_pedal_lights_glow():
  assert is_braking(_cs(pedal=True), NS(forkAccBraking=False))


def test_car_reported_cruise_braking_lights_glow():
  assert is_braking(_cs(), NS(forkAccBraking=True))


def test_auto_hold_lights_glow_with_foot_off_the_pedal():
  assert is_braking(_cs(hold=True), NS(forkAccBraking=False))


def test_nothing_braking_does_not():
  assert not is_braking(_cs(), NS(forkAccBraking=False))
