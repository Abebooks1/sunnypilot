from types import SimpleNamespace as NS

from opendbc.car import Bus
from openpilot.sunnypilot.fork.brake_report import acc_braking


class _AddingVL(dict):
  """Like opendbc's VLDict: a missing [] lookup would add the message."""
  def __getitem__(self, key):
    raise AssertionError(f"must not add {key} to the parser")


def _parsers(**msgs):
  vl = _AddingVL()
  for name, sigs in msgs.items():
    dict.__setitem__(vl, name, sigs)
  return {Bus.pt: NS(vl=vl)}


TOYOTA = NS(brand="toyota")


def test_acc_braking_bit():
  assert acc_braking(TOYOTA, _parsers(PCM_CRUISE={"ACC_BRAKING": 1.}, ESP_CONTROL={"BRAKE_LIGHTS_ACC": 0.}))


def test_brake_lights_acc_bit():
  assert acc_braking(TOYOTA, _parsers(PCM_CRUISE={"ACC_BRAKING": 0.}, ESP_CONTROL={"BRAKE_LIGHTS_ACC": 1.}))


def test_neither_bit():
  assert not acc_braking(TOYOTA, _parsers(PCM_CRUISE={"ACC_BRAKING": 0.}, ESP_CONTROL={"BRAKE_LIGHTS_ACC": 0.}))


def test_missing_messages_are_not_added():
  assert not acc_braking(TOYOTA, _parsers())


def test_other_makes_never():
  assert not acc_braking(NS(brand="honda"), _parsers(PCM_CRUISE={"ACC_BRAKING": 1.}))
  assert not acc_braking(TOYOTA, {})
