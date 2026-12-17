from types import SimpleNamespace as NS

from openpilot.selfdrive.ui.sunnypilot.mici.onroad.brake_glow import is_braking


def _cc(long_active, accel):
  return NS(longActive=long_active, actuators=NS(accel=accel))


def test_pedal_lights_glow():
  assert is_braking(NS(brakePressed=True), _cc(False, 0.0))


def test_comma_braking_lights_glow():
  assert is_braking(NS(brakePressed=False), _cc(True, -1.0))


def test_coasting_and_inactive_do_not():
  assert not is_braking(NS(brakePressed=False), _cc(True, -0.1))
  assert not is_braking(NS(brakePressed=False), _cc(False, -2.0))
