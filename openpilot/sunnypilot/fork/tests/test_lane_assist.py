"""Lane keeping with the cruise main button off (OEM-style lane departure assist): card's panda flag, MADS behaviour."""
import ast
from pathlib import Path
from types import SimpleNamespace as NS

from opendbc.car.toyota.values import ToyotaFlags
from opendbc.sunnypilot.car.toyota.values import ToyotaSafetyFlagsSP
from openpilot.sunnypilot.fork import lane_assist as la
from openpilot.sunnypilot.fork.lane_assist import AutoArm, AUTO_ARM_SPEED

OPENPILOT = Path(__file__).resolve().parents[3]
REPO = OPENPILOT.parent


def test_flag_value_matches_panda():
  assert la.LANE_ASSIST_MAIN_OFF == ToyotaSafetyFlagsSP.LANE_ASSIST_MAIN_OFF == 8
  toyota_h = (REPO / "opendbc_repo/opendbc/safety/modes/toyota.h").read_text()
  assert "TOYOTA_PARAM_SP_LANE_ASSIST_MAIN_OFF = 8;" in toyota_h
  mads_h = (REPO / "opendbc_repo/opendbc/safety/sunnypilot/mads.h").read_text()
  assert "lateral_without_acc_main" in mads_h


def test_wants_flag_only_for_toyota_tss2_with_mads_and_toggle():
  tss2 = int(ToyotaFlags.TSS2)
  assert la.wants_lane_assist_main_off("toyota", tss2, True, True)
  assert not la.wants_lane_assist_main_off("toyota", tss2, False, True)   # MADS off
  assert not la.wants_lane_assist_main_off("toyota", tss2, True, False)   # nudge toggle off: stock
  assert not la.wants_lane_assist_main_off("toyota", 0, True, True)       # no lane button on older Toyotas
  assert not la.wants_lane_assist_main_off("honda", tss2, True, True)


def test_main_off_from_safety_param():
  assert la.lane_assist_main_off("toyota", 8)
  assert la.lane_assist_main_off("toyota", 8 | 4)
  assert not la.lane_assist_main_off("toyota", 4)
  assert not la.lane_assist_main_off("hyundai", 8)


def test_set_car_specific_params_sets_flag():
  from openpilot.sunnypilot.mads import helpers

  class P:
    def __init__(self, store): self.store = store
    def get_bool(self, k, block=False): return bool(self.store.get(k, False))
    def get(self, k, block=False, return_default=False): return self.store.get(k, 0)
    def put(self, *a, **k): pass
    def put_bool(self, *a, **k): pass
    def remove(self, *a, **k): pass

  for mads, nudge, want in ((True, True, True), (True, False, False), (False, True, False)):
    CP = NS(brand="toyota", flags=int(ToyotaFlags.TSS2), openpilotLongitudinalControl=True)
    CP_SP = NS(safetyParam=4, flags=0)
    helpers.set_car_specific_params(CP, CP_SP, P({"Mads": mads, "ForkNudgeLaneKeep": nudge}))
    assert bool(CP_SP.safetyParam & 8) == want
    assert CP_SP.safetyParam & 4  # other flags kept


class TestAutoArm:
  def test_arms_when_moving_forward(self):
    a = AutoArm()
    assert not a.update(False, False, True, 0.0, False)  # stopped
    assert not a.update(False, False, False, 5.0, False)  # not in a forward gear
    assert a.update(False, False, True, AUTO_ARM_SPEED + 0.1, False)

  def test_waits_while_blocked(self):
    a = AutoArm()
    assert not a.update(False, False, True, 5.0, True)
    assert a.update(False, False, True, 5.0, False)

  def test_comes_back_after_going_off_by_itself(self):
    a = AutoArm()
    assert a.update(False, False, True, 10.0, False)
    for _ in range(100):
      a.update(True, False, True, 10.0, False)      # on
    assert a.update(False, False, True, 10.0, True) is False   # a fault: off, and blocked while it lasts
    assert a.update(False, False, True, 10.0, False)           # back on the moment nothing blocks it

  def test_lane_button_off_stays_off(self):
    a = AutoArm()
    a.update(True, False, True, 10.0, False)
    assert not a.update(True, True, True, 10.0, False)      # pressed while on: driver turned it off
    assert not any(a.update(False, False, True, 10.0, False) for _ in range(2000))
    assert not a.update(False, True, True, 10.0, False)     # pressed again: MADS turns it on itself
    a.update(True, False, True, 10.0, False)
    assert not a.user_off

  def test_recurring_fault_is_capped(self):
    a = AutoArm()
    n = 0
    for _ in range(int(la.REARM_WINDOW / a.dt)):
      n += a.update(False, False, True, 10.0, False)
    assert n == la.MAX_ARMS

  def test_once_per_drive_without_rearm(self):
    a = AutoArm(rearm=False)
    assert a.update(False, False, True, 10.0, False)
    assert not any(a.update(False, False, True, 10.0, False) for _ in range(2000))


def _mads_source():
  return (OPENPILOT / "sunnypilot/mads/mads.py").read_text()


def test_mads_keeps_lane_keeping_when_main_goes_off():
  src = _mads_source()
  assert "if self.selfdrive.CS_prev.cruiseState.available and not self.fork_main_off:" in src
  assert "self.allow_always = True" in src
  ast.parse(src)


def test_mads_uses_real_names():
  """The names MADS uses for the fork exist in the schemas (capnp is stubbed in these tests)."""
  custom = (OPENPILOT / "cereal/custom.capnp").read_text()
  car = (REPO / "opendbc_repo/opendbc/car/car.capnp").read_text()
  assert "silentLkasEnable @" in custom
  for name in ("lkas @", "park @", "reverse @", "neutral @", "unknown @"):
    assert name in car, name
  assert "safetyParam @" in custom


class FakeParams:
  def __init__(self, store): self.store = store
  def get_bool(self, k, block=False): return bool(self.store.get(k, False))
  def get(self, k, block=False, return_default=False): return self.store.get(k, 0)


def _drive_mads(fork_flag: bool):
  """Runs the real MADS update (events + state machine) through a short drive. capnp is stubbed, so enum members are
  stand-in objects; they are the same object on every use, which is all Events and the state machine need."""
  from unittest import mock
  from openpilot.selfdrive.selfdrived.events import Events, EventName
  from openpilot.sunnypilot.selfdrive.selfdrived.events import EventsSP
  from openpilot.sunnypilot.mads import mads as mads_mod

  sd = mock.MagicMock()
  sd.CP = NS(brand="toyota", passive=False)
  sd.CP_SP = NS(safetyParam=8 if fork_flag else 0)
  sd.params = FakeParams({"Mads": True, "MadsMainCruiseAllowed": True, "MadsUnifiedEngagementMode": True,
                          "MadsSteeringMode": 0})
  sd.events, sd.events_sp = Events(), EventsSP()
  sd.enabled = False
  sd.initialized = True
  sd.state_machine.current_alert_types = []
  sd.state_machine.soft_disable_timer = 0
  sd.sm = {'pandaStates': []}
  with mock.patch.object(mads_mod, "Params", lambda: FakeParams({})), \
       mock.patch.object(mads_mod, "read_steering_mode_param", lambda *a: 0):
    m = mads_mod.ModularAssistiveDrivingSystem(sd)

  G = mads_mod.GearShifter
  lkas = mads_mod.ButtonType.lkas

  def step(gear=G.drive, v=0., main=False, press=False, extra=()):
    sd.events.clear()
    sd.events_sp.clear()
    for e in extra:
      sd.events.add(e)
    CS = NS(cruiseState=NS(available=main), gearShifter=gear, vEgo=v, buttonEvents=[NS(type=lkas, pressed=True)] if press else [],
            brakePressed=False, regenBraking=False, gasPressed=False, standstill=v < 0.1)
    m.update(CS)
    sd.CS_prev = CS
    return m.enabled, m.active

  sd.CS_prev = NS(cruiseState=NS(available=False), gasPressed=False)
  out = {}
  out["park"] = step(gear=G.park, extra=(EventName.wrongGear,))
  out["stopped_in_drive"] = step(v=0.)
  out["moving"] = step(v=5.)
  out["main_on"] = step(v=10., main=True)
  out["main_still_on"] = step(v=10., main=True)
  out["main_off"] = step(v=10., main=False)
  out["button_off"] = step(v=10., press=True)
  out["stays_off"] = step(v=10.)
  out["button_on"] = step(v=10., press=True)
  for _ in range(3):
    step(v=10.)
  out["fault_off"] = step(v=10., extra=(EventName.controlsMismatch,))   # something other than the button ends it
  out["after_fault"] = step(v=10.)
  return out


def test_mads_drive_with_lane_assist_main_off():
  out = _drive_mads(True)
  assert out["park"] == (False, False)
  assert out["stopped_in_drive"] == (False, False)
  assert out["moving"] == (True, True)          # on by default, once moving
  assert out["main_on"] == (True, True)         # main on: full centring
  assert out["main_off"] == (True, True)        # main off: stays on (nudges)
  assert out["button_off"][0] is False          # lane button turns it off with main off
  assert out["stays_off"][0] is False
  assert out["button_on"] == (True, True)       # and back on
  assert out["fault_off"][0] is False
  assert out["after_fault"] == (True, True)     # comes back by itself at once


def test_mads_drive_stock_without_flag():
  out = _drive_mads(False)
  assert out["moving"] == (False, False)        # stock: nothing with main off
  assert out["main_on"] == (True, True)
  assert out["main_off"][0] is False            # stock: main off ends lane keeping
  assert out["button_on"][0] is False           # stock Toyota: lane button needs main on


def test_panda_check(tmp_path, monkeypatch, capsys):
  from openpilot.sunnypilot.fork import panda_check as pc
  fw = tmp_path / "panda_h7.bin.signed"
  fw.write_bytes(b"\x00" * 200 + bytes(range(128)))
  sig = bytes(range(128)).hex()[:16]
  param = tmp_path / "ForkPandaFirmware"
  monkeypatch.setattr(pc, "FW", str(fw))
  monkeypatch.setattr(pc, "PARAM", str(param))
  monkeypatch.setattr(pc, "SAFETY", str(REPO / "opendbc_repo/opendbc/safety/sunnypilot/mads.h"))
  assert pc.main() == 1 and "OLD" in capsys.readouterr().out
  param.write_text(sig)
  assert pc.main() == 0 and "NEW" in capsys.readouterr().out
  param.write_text("0" * 16)
  assert pc.main() == 1 and "OLD" in capsys.readouterr().out
  monkeypatch.setattr(pc, "FW", str(tmp_path / "missing"))
  assert pc.main() == 1 and "not built" in capsys.readouterr().out


def test_pandad_records_firmware():
  src = (OPENPILOT / "selfdrive/pandad/pandad.py").read_text()
  assert 'Params().put("ForkPandaFirmware", panda_signature.hex()[:16])' in src
  keys = (OPENPILOT / "common/params_keys.h").read_text()
  assert '{"ForkPandaFirmware", {CLEAR_ON_MANAGER_START, STRING}}' in keys
