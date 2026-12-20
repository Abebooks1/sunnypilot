"""The whole longitudinal planner (stock + fork) on strict messages, frame by frame, like plannerd on the car.

The plannerd crash of 20 Dec 2026 (leadOne.status) happened on the very first frame, parked. This runs
LongitudinalPlanner.update() and publish() through parked, driving, engaged, lead, cut-in, classic, standstill and
forced-slowdown frames with every message a strict_capnp StrictStruct (unknown fields raise, enums have no int()) and
Params that know only params_keys.h keys and refuse a value of the wrong type, as the device's do.
The MPC solver and sunnypilot's own map/vision helpers (unchanged stock code that needs GPS and map messages) are stood in.
"""
import json
import re
from types import SimpleNamespace as NS

import numpy as np
import pytest

from openpilot.sunnypilot.fork.tests import strict_capnp as sc
from openpilot.sunnypilot.fork.tests.strict_capnp import StrictSubMaster

PARAMS_H = sc.OPENPILOT / "common" / "params_keys.h"
CASTS = {"BOOL": lambda d: d == "1", "INT": int, "FLOAT": float, "STRING": str, "JSON": json.loads}
PY_TYPES = {"BOOL": bool, "INT": int, "FLOAT": float, "STRING": str}


@pytest.fixture
def device_params(monkeypatch):
  from openpilot.common import params as params_mod
  types, store = {}, {}
  for m in re.finditer(r'\{"(\w+)",\s*\{([^,}]+),\s*(\w+)(?:,\s*"([^"]*)")?\}\}', PARAMS_H.read_text()):
    key, _, typ, default = m.groups()
    types[key] = typ
    if default is not None:
      store[key] = CASTS.get(typ, str)(default)

  def check(k):
    if k not in types:
      raise params_mod.UnknownKeyName(k)

  def get(self, k, block=False, return_default=False):
    check(k)
    return store.get(k)

  def get_bool(self, k, block=False):
    check(k)
    return bool(store.get(k, False))

  def put(self, k, v, block=False):
    check(k)
    want = PY_TYPES.get(types[k])
    if want is not None and type(v) is not want:
      raise TypeError(f"Type mismatch while writing param {k}: {type(v)} for {types[k]}")
    store[k] = v

  def put_bool(self, k, v, block=False):
    check(k)
    store[k] = bool(v)

  for name, fn in (("get", get), ("get_bool", get_bool), ("put", put), ("put_bool", put_bool)):
    monkeypatch.setattr(params_mod.Params, name, fn, raising=False)

  # pycapnp schema enum constants are plain ints (the stubs make them mocks); a strict message's enum compares with them
  from openpilot.cereal import log
  from openpilot.selfdrive.controls.lib import longitudinal_planner
  monkeypatch.setattr(log, "LongitudinalPersonality", NS(aggressive=0, standard=1, relaxed=2), raising=False)
  monkeypatch.setattr(longitudinal_planner, "LongCtrlState", NS(off=0, pid=1, stopping=2, starting=3))
  # defaults bound to the stub's mock when long_mpc was first imported
  from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib import long_mpc
  for fn in (long_mpc.get_jerk_factor, long_mpc.get_T_FOLLOW):
    monkeypatch.setattr(fn, "__defaults__", (1,))
  monkeypatch.setattr(long_mpc.LongitudinalMpc.set_weights, "__defaults__", (True, 1))
  monkeypatch.setattr(long_mpc.LongitudinalMpc.update, "__defaults__", (1, None))
  return store


SERVICES = ["carState", "selfdriveState", "controlsState", "radarState", "modelV2", "carControl", "vehicleParameters",
            "selfdriveStateSP", "carStateSP", "liveMapDataSP", "longitudinalPlanSP"]


def _lead(present=False, d=0., v_lead=0., v_ego=0.):
  return {"present": present, "dRel": d, "vLead": v_lead, "vRel": v_lead - v_ego, "aLeadK": 0., "modelProb": 0.95 if present else 0.,
          "radar": present, "vLeadK": v_lead, "aLeadTau": 1.5}


def _model(v):
  from openpilot.selfdrive.modeld.constants import ModelConstants
  t = list(ModelConstants.T_IDXS)
  def xyzt(xs):
    return {"x": list(xs), "y": [0.] * len(t), "z": [0.] * len(t), "t": t}
  leads = [{"prob": 0., "t": [0., 2., 4., 6., 8., 10.], "x": [0.] * 6, "xStd": [1.] * 6, "v": [0.] * 6, "vStd": [1.] * 6,
            "a": [0.] * 6, "aStd": [1.] * 6} for _ in range(3)]
  return {"velocity": xyzt([v] * len(t)), "position": xyzt([v * x for x in t]), "acceleration": xyzt([0.] * len(t)),
          "orientation": xyzt([0.] * len(t)), "orientationRate": xyzt([0.] * len(t)), "leadsV3": leads,
          "action": {"desiredAcceleration": 0., "shouldStop": False}}


def _sm(v_ego, enabled, v_cruise_kph, lead1, standstill=False, classic=False, force_decel=False):
  return StrictSubMaster(SERVICES,
    carState={"vEgo": v_ego, "aEgo": 0., "vCruise": v_cruise_kph, "vCruiseCluster": v_cruise_kph, "standstill": standstill,
              "cruiseState": {"enabled": enabled, "available": True, "speed": v_cruise_kph / 3.6}},
    selfdriveState={"personality": "standard", "enabled": enabled, "active": enabled},
    controlsState={"forceDecel": force_decel, "longControlState": "pid" if enabled else "off"},
    radarState={"leadOne": lead1, "leadTwo": _lead()},
    modelV2=_model(v_ego),
    carControl={"enabled": enabled, "longActive": enabled, "orientationNED": [0., 0.02, 0.]},
    selfdriveStateSP={"forkClassicCruise": classic})


def _planner():
  from openpilot.selfdrive.controls.lib.longitudinal_planner import LongitudinalPlanner
  cp = NS(openpilotLongitudinalControl=True, longitudinalActuatorDelay=0.15, brand="toyota", pcmCruise=True,
          carFingerprint="TOYOTA_CAMRY_TSS2", vEgoStopping=0.25, vEgoStarting=0.25, stopAccel=-2.0, radarUnavailable=False)
  cp_sp = NS(flags=0, pcmCruiseSpeed=True, intelligentCruiseButtonManagementAvailable=False)
  lp = LongitudinalPlanner(cp, cp_sp)

  class Solver:
    def __getattr__(self, n):
      return lambda *a, **k: 0

    def get(self, i, what):
      return np.zeros(3) if what == "x" else np.zeros(1)

    def get_stats(self, *a):
      return [0.001]
  lp.mpc.solver = Solver()

  def ctl():
    return NS(output_v_target=255., output_a_target=0., state=0, current_lat_acc=0., max_pred_lat_acc=0., is_enabled=False,
              is_active=False, enabled=False)
  lp.scc = NS(update=lambda *a, **k: None, vision=ctl(), map=ctl())
  lp.resolver = NS(update=lambda *a, **k: None, speed_limit=0., speed_limit_valid=False, speed_limit_last_valid=False,
                   speed_limit_final_last=0., distance=0., speed_limit_last=0., speed_limit_final=0., speed_limit_offset=0., source=0)
  lp.sla = NS(update=lambda *a, **k: None, update_buttons=lambda *a: None, output_v_target=255., output_a_target=0., state=0,
              is_enabled=False, is_active=False)
  lp.e2e_alerts_helper = NS(update=lambda *a, **k: None, green_light_alert=False, lead_depart_alert=False)
  return lp


SCENARIOS = (
  [{"v_ego": 0., "enabled": False, "v_cruise_kph": 255, "lead1": _lead()}] * 100 +                      # parked, cruise unset
  [{"v_ego": 15., "enabled": False, "v_cruise_kph": 255, "lead1": _lead()}] * 100 +                     # driving, not engaged
  [{"v_ego": 15., "enabled": True, "v_cruise_kph": 60, "lead1": _lead()}] * 100 +                       # engaged, clear road
  [{"v_ego": 15., "enabled": True, "v_cruise_kph": 60, "lead1": _lead(True, 40., 10., 15.)}] * 150 +    # slower car ahead
  [{"v_ego": 20., "enabled": True, "v_cruise_kph": 90, "lead1": _lead(True, 12., 20., 20.)}] * 100 +    # cut-in at same speed
  [{"v_ego": 25., "enabled": True, "v_cruise_kph": 90, "lead1": _lead(), "classic": True}] * 100 +         # classic, clear road
  [{"v_ego": 25., "enabled": True, "v_cruise_kph": 90, "lead1": _lead(True, 50., 0., 25.), "classic": True}] * 60 +   # classic, stopped car
  [{"v_ego": 0., "enabled": True, "v_cruise_kph": 40, "lead1": _lead(True, 6., 0., 0.), "standstill": True}] * 100 +  # stopped behind a car
  [{"v_ego": 20., "enabled": True, "v_cruise_kph": 90, "lead1": _lead(), "force_decel": True}] * 40
)


def test_planner_runs_on_strict_messages(device_params):
  lp = _planner()
  pm = NS(send=lambda *a, **k: None)
  for n, s in enumerate(SCENARIOS):
    sm = _sm(**s)
    try:
      lp.update(sm)
      lp.publish(sm, pm)
    except Exception as e:
      raise AssertionError(f"frame {n} {s}: {type(e).__name__}: {e}") from e
    assert np.isfinite(lp.output_a_target)


def test_classic_stopped_car_brings_the_follower_back(device_params):
  lp = _planner()
  for _ in range(20):
    lp.update(_sm(25., True, 90, _lead(True, 50., 0., 25.), classic=True))
  assert lp.fork_long.classic_guard.active
