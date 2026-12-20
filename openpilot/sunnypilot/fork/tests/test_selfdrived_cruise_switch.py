"""Runs selfdrived's own cruise mode switch code (SelfdriveD.fork_cruise_mode_events) with a held distance button.

On the car this path crashed selfdrived on the first switch (it called a Params method that no longer exists), so this
drives the real method, with a Params stand-in that only has the real Params methods.
"""
import ast
import re
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from openpilot.sunnypilot.fork.cruise_modes import CruiseModes, HOLD_TIME

OPENPILOT = Path(__file__).resolve().parents[3]
GAP = "gapAdjustCruise"   # capnp is stubbed here, so the button type is a plain stand-in


@pytest.fixture(autouse=True)
def _button_type(monkeypatch):
  import openpilot.selfdrive.selfdrived.selfdrived as sd_mod
  monkeypatch.setattr(sd_mod, "ButtonType", NS(gapAdjustCruise=GAP))


def _real_params_methods() -> set[str]:
  tree = ast.parse((OPENPILOT / "common" / "params.py").read_text())
  cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Params")
  return {n.name for n in cls.body if isinstance(n, ast.FunctionDef)}


class StrictParams:
  """Only the real Params methods, so a call to anything else raises like on the device."""
  REAL = _real_params_methods()

  def __init__(self):
    self.store = {}

  def __getattr__(self, name):
    raise AttributeError(f"Params has no {name}")

  def get_bool(self, key, block=False):
    return bool(self.store.get(key, False))

  def put_bool(self, key, val, block=False):
    self.store[key] = bool(val)

  def put(self, key, val, block=False):
    self.store[key] = val

  def get(self, key, block=False, return_default=False):
    return self.store.get(key)


class Events:
  def __init__(self):
    self.names = []

  def add(self, name):
    self.names.append(name)


def _fake_selfdrived(enabled=True, main_on=True, min_speed_on=False, min_speed=30):
  return NS(fork_params={"ForkCruiseModes": True, "ForkClassicMinSpeedOn": min_speed_on, "ForkClassicMinSpeed": min_speed},
            fork_cruise_modes=CruiseModes(), CP=NS(openpilotLongitudinalControl=True), enabled=enabled,
            sm=NS(frame=0), params=StrictParams(), events_sp=Events(), fork_mode_tap=0, fork_mode_tap_seen=0)


def _cs(pressed=None, v_ego=20., main_on=True):
  events = [] if pressed is None else [NS(pressed=pressed, type=GAP)]
  return NS(buttonEvents=events, vEgo=v_ego, cruiseState=NS(available=main_on))


def _hold(sd, frames_held, **cs_kw):
  from openpilot.selfdrive.selfdrived.selfdrived import SelfdriveD
  used = []
  for i in range(frames_held + 2):
    sd.sm.frame += 1
    pressed = True if i == 0 else (False if i == frames_held + 1 else None)
    used.append(SelfdriveD.fork_cruise_mode_events(sd, _cs(pressed, **cs_kw)))
  return used


def test_stand_in_has_only_real_methods():
  assert {"get_bool", "put_bool", "put"} <= StrictParams.REAL
  assert "put_bool_nonblocking" not in StrictParams.REAL


def test_hold_switches_saves_and_alerts_without_crashing():
  sd = _fake_selfdrived()
  used = _hold(sd, int(HOLD_TIME / 0.01) + 5)
  assert sd.fork_cruise_modes.classic and sd.params.store["ForkCruiseClassic"] is True
  assert used[-1] is True            # the release is not a following-distance press
  assert sd.events_sp.names == []   # no alert banner: the bottom-left label flashes instead
  _hold(sd, int(HOLD_TIME / 0.01) + 5)
  assert not sd.fork_cruise_modes.classic and sd.params.store["ForkCruiseClassic"] is False


def test_hold_while_not_engaged_with_main_on():
  sd = _fake_selfdrived(enabled=False)
  _hold(sd, int(HOLD_TIME / 0.01) + 5, main_on=True)
  assert sd.fork_cruise_modes.classic


def test_hold_with_cruise_main_off_switches():
  sd = _fake_selfdrived(enabled=False)
  used = _hold(sd, int(HOLD_TIME / 0.01) + 5, main_on=False)
  assert sd.fork_cruise_modes.classic and sd.params.store["ForkCruiseClassic"] is True and used[-1] is True


def test_double_tap_is_two_distance_presses():
  from openpilot.selfdrive.selfdrived.selfdrived import SelfdriveD
  sd = _fake_selfdrived()
  for pressed in (True, False, True, False):
    sd.sm.frame += 10
    assert SelfdriveD.fork_cruise_mode_events(sd, _cs(pressed)) is False
  assert not sd.fork_cruise_modes.classic and "ForkCruiseClassic" not in sd.params.store


def test_screen_tap_switches_once_and_saves():
  from openpilot.selfdrive.selfdrived.selfdrived import SelfdriveD
  sd = _fake_selfdrived(enabled=False)
  sd.fork_mode_tap = 1   # params_thread saw the screen bump ForkCruiseModeTap
  SelfdriveD.fork_cruise_mode_events(sd, _cs(main_on=False))
  assert sd.fork_cruise_modes.classic and sd.params.store["ForkCruiseClassic"] is True
  for _ in range(5):     # same value: no more switching
    SelfdriveD.fork_cruise_mode_events(sd, _cs(main_on=False))
  assert sd.fork_cruise_modes.classic
  sd.fork_mode_tap = 2
  SelfdriveD.fork_cruise_mode_events(sd, _cs())
  assert not sd.fork_cruise_modes.classic and sd.params.store["ForkCruiseClassic"] is False


def test_tap_param_read_off_the_control_loop():
  # file reads can stall; the tap param must be read in params_thread, not in the 100 Hz step
  src = (OPENPILOT / "selfdrive" / "selfdrived" / "selfdrived.py").read_text()
  thread = src[src.index("  def params_thread"):src.index("  def run(self)")]
  assert 'self.params.get("ForkCruiseModeTap")' in thread
  events = src[src.index("  def fork_cruise_mode_events"):src.index("  def data_sample")]
  assert "self.params.get(" not in events


def test_min_speed_path_runs():
  sd = _fake_selfdrived(min_speed_on=True, min_speed=40)
  _hold(sd, int(HOLD_TIME / 0.01) + 5, v_ego=60 / 3.6)
  assert sd.fork_cruise_modes.classic
  from openpilot.selfdrive.selfdrived.selfdrived import SelfdriveD
  SelfdriveD.fork_cruise_mode_events(sd, _cs(v_ego=20 / 3.6))
  assert not sd.fork_cruise_modes.classic and sd.fork_cruise_modes.chosen_classic


def test_alert_names_exist_in_schema():
  src = (OPENPILOT / "selfdrive" / "selfdrived" / "selfdrived.py").read_text()
  used = set(re.findall(r"OnroadEventSP\.EventName\.(fork\w+)", src))
  capnp = (OPENPILOT / "cereal" / "custom.capnp").read_text()
  events = (OPENPILOT / "sunnypilot" / "selfdrive" / "selfdrived" / "events.py").read_text()
  for name in used:
    assert re.search(rf"\b{name} @\d+;", capnp), name
    assert f"EventNameSP.{name}:" in events, name
