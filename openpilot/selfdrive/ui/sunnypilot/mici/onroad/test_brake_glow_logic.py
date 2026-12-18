from types import SimpleNamespace as NS

from openpilot.selfdrive.ui.sunnypilot.mici.onroad.brake_glow import is_braking


def test_pedal_lights_glow():
  assert is_braking(NS(brakePressed=True), NS(forkAccBraking=False))


def test_car_reported_cruise_braking_lights_glow():
  assert is_braking(NS(brakePressed=False), NS(forkAccBraking=True))


def test_no_pedal_and_no_cruise_braking_does_not():
  assert not is_braking(NS(brakePressed=False), NS(forkAccBraking=False))
