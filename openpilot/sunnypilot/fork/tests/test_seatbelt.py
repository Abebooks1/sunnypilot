"""Optional seatbelt check (ForkSeatbeltOptional, default on) and no seatbelt message at all.

With it on, an unlatched driver's belt must not block engaging or disengage (no stock seatbeltNotLatched event, which has
NO_ENTRY and SOFT_DISABLE). With it off the event still blocks, but nothing about the belt is ever shown or sounded.
The real CarEvents.create_common_events runs here, with plain-string event names in place of the stubbed capnp enum.
"""
import ast
import re
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from opendbc.car.toyota.values import CAR

from openpilot.common.params import Params
from openpilot.sunnypilot.fork.park import FORK_DRIVING_KEYS
from openpilot.sunnypilot.fork.seatbelt import seatbelt_blocks

OPENPILOT = Path(__file__).resolve().parents[3]


class _Names:
  def __getattr__(self, name):
    return name


class _Events:
  def __init__(self):
    self.names = []

  def add(self, name):
    self.names.append(name)

  def has(self, name):
    return name in self.names


@pytest.fixture
def car_events(monkeypatch):
  import openpilot.selfdrive.car.car_events as ce_mod
  monkeypatch.setattr(ce_mod, "EventName", _Names())
  monkeypatch.setattr(ce_mod, "Events", _Events)
  monkeypatch.setattr(ce_mod, "MAX_CTRL_SPEED", 40.)   # stubbed import under the test stand-ins
  return ce_mod


def _cs(car_events, unlatched: bool, door_open: bool = False):
  # plain stand-in (opendbc structs are stubbed here): every field create_common_events reads, all quiet
  flags = ["accFaulted", "blockPcmEnable", "brakeHoldActive", "brakePressed", "buttonEnable", "carNotReady", "espActive",
           "espDisabled", "gasPressed", "invalidLkasSetting", "lowSpeedAlert", "parkingBrake", "standstill",
           "steerFaultPermanent", "steerFaultTemporary", "steeringDisengage", "steeringPressed", "stockAeb", "stockFcw",
           "stockLkas", "vehicleSensorsInvalid"]
  return NS(**dict.fromkeys(flags, False), seatbeltUnlatched=unlatched, doorOpen=door_open, vEgo=10., buttonEvents=[],
            gearShifter=car_events.GearShifter.drive, cruiseState=NS(available=True, enabled=False, nonAdaptive=False))


def _common_events(car_events, optional: bool, **cs_kw):
  Params().put_bool("ForkSeatbeltOptional", optional)
  CP = NS(brand="toyota", carFingerprint=CAR.TOYOTA_CAMRY_TSS2, pcmCruise=True, openpilotLongitudinalControl=True,
          minSteerSpeed=0., minEnableSpeed=-1., notCar=False)
  ce = car_events.CarEvents(CP)
  CS = _cs(car_events, **cs_kw)
  return ce.create_common_events(CS, CS)


def test_truth_table():
  assert not seatbelt_blocks(False, True)
  assert not seatbelt_blocks(False, False)
  assert not seatbelt_blocks(True, True)
  assert seatbelt_blocks(True, False)


def test_unbuckled_does_not_block_when_on(car_events):
  ev = _common_events(car_events, True, unlatched=True)
  assert not ev.has("seatbeltNotLatched")


def test_unbuckled_blocks_when_off(car_events):
  ev = _common_events(car_events, False, unlatched=True)
  assert ev.has("seatbeltNotLatched")


def test_other_checks_untouched(car_events):
  ev = _common_events(car_events, True, unlatched=True, door_open=True)
  assert ev.has("doorOpen")
  src = (OPENPILOT / "selfdrive" / "car" / "car_events.py").read_text()
  for check in ("EventName.doorOpen", "EventName.wrongGear", "EventName.reverseGear", "EventName.parkBrake"):
    assert check in src


def _alert_dicts(path: Path, attr: str):
  tree = ast.parse(path.read_text())
  for node in ast.walk(tree):
    if isinstance(node, ast.Dict):
      for k, v in zip(node.keys, node.values, strict=True):
        if isinstance(k, ast.Attribute) and k.attr == attr:
          yield v


def test_no_seatbelt_message_anywhere():
  """Every seatbelt alert (stock and sunnypilot) is blank and silent; the event types (blocking) are kept."""
  stock = OPENPILOT / "selfdrive" / "selfdrived" / "events.py"
  sp = OPENPILOT / "sunnypilot" / "selfdrive" / "selfdrived" / "events.py"
  checked = 0
  for path, attr, kinds in ((stock, "seatbeltNotLatched", ["SOFT_DISABLE", "NO_ENTRY"]),
                            (sp, "silentSeatbeltNotLatched", ["WARNING", "NO_ENTRY"])):
    (alerts,) = list(_alert_dicts(path, attr))
    assert [k.attr for k in alerts.keys] == kinds
    for v in alerts.values:
      text = ast.unparse(v)
      assert text.startswith("Alert(") and "AlertSize.none" in text and "AudibleAlert.none" in text, text
      assert all(not (isinstance(a, ast.Constant) and a.value) for a in v.args[:2]), text
      checked += 1
  assert checked == 4
  assert not list(_alert_dicts(sp, "forkSeatbeltReminder"))
  for path in (stock, sp):
    src = path.read_text()
    assert "Seatbelt Unlatched" not in src and "Fasten Seatbelt" not in src
  assert "forkSeatbeltReminder" not in sp.read_text()
  assert "seatbelt" not in (OPENPILOT / "selfdrive" / "selfdrived" / "selfdrived.py").read_text().lower()


def test_schema_and_param():
  capnp = (OPENPILOT / "cereal" / "custom.capnp").read_text()
  assert re.search(r"^\s*forkSeatbeltReminder @32;", capnp, re.M)
  assert re.search(r"^\s*seatbeltNotLatched @4;", (OPENPILOT / "cereal" / "log.capnp").read_text(), re.M)
  keys = (OPENPILOT / "common" / "params_keys.h").read_text()
  assert '{"ForkSeatbeltOptional", {PERSISTENT | BACKUP, BOOL, "1"}}' in keys
  assert "ForkSeatbeltOptional" in FORK_DRIVING_KEYS


def test_panda_safety_never_checks_seatbelt():
  safety = OPENPILOT.parent / "opendbc_repo" / "opendbc" / "safety"
  if not safety.exists():
    pytest.skip("opendbc submodule not checked out")
  for f in safety.rglob("*.h"):
    assert "seatbelt" not in f.read_text().lower(), f
