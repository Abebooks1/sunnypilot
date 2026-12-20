"""The fork's message-reading code run on strict messages built from the real .capnp files (strict_capnp).

A StrictStruct refuses fields the schema doesn't have and its enums have no int(), like pycapnp on the device, so these
fail where the car would crash. Each test runs a fork process's hot path for a while with leads, lines and buttons set.
"""
import numpy as np

from openpilot.sunnypilot.fork.tests import strict_capnp as sc
from openpilot.sunnypilot.fork.tests.strict_capnp import StrictSubMaster, new, service_message


class FakeForkParams(dict):
  def __getitem__(self, k):
    return dict.get(self, k, 0)


ALL_ON = FakeForkParams(ForkCruiseModes=True, ForkRedLightStops=True, ForkHumanFollowing=True, ForkTrafficCoast=True,
                        ForkAdaptiveFollowing=True, ForkNoLeadCoast=True, ForkAccelProfile=2, ForkDecelProfile=1, ForkCoastLeadTime=6)
PLANNER_SERVICES = ["radarState", "modelV2", "carState", "controlsState", "carControl", "selfdriveStateSP"]


def _lead(present=True, d=40., v_lead=20., v_ego=25., radar=True):
  return {"present": present, "dRel": d, "vLead": v_lead, "vRel": v_lead - v_ego, "aLeadK": 0., "radar": radar}


def _model(v=25.):
  t = np.linspace(0., 10., 33).tolist()
  return {"velocity": {"t": t, "x": [v] * 33}, "position": {"t": t, "x": [v * x for x in t], "y": [0.] * 33}}


class TestPlanner:
  def _sm(self, classic=False, lead=None, v=25.):
    return StrictSubMaster(PLANNER_SERVICES,
                           radarState={"leadOne": lead or _lead(False), "leadTwo": _lead(False)},
                           modelV2=_model(v), carState={"vEgo": v, "standstill": v < 0.1},
                           carControl={"orientationNED": [0., 0.02, 0.]},
                           selfdriveStateSP={"forkClassicCruise": classic})

  def test_candidates_smart_and_classic(self):
    from openpilot.sunnypilot.fork.longitudinal import ForkLongitudinal
    fl = ForkLongitudinal(ALL_ON)
    for classic in (False, True):
      for lead in (None, _lead(), _lead(d=15., v_lead=0.5), _lead(d=60., v_lead=10.)):
        sm = self._sm(classic, lead)
        for _ in range(40):
          assert fl.cruise_min_accel(sm, -0.5) < 0.
          fl.personality(1, 25., True)
          t_follow = fl.t_follow(sm["radarState"], 25., 1.45, True)
          cands = fl.plan_candidates(sm, 25., (-0.5, "lead0", False), (0.2, "cruise", False), (0.1, "e2e", False),
                                     t_follow=t_follow or 1.45, crash_cnt=0, prev_a_target=0., v_cruise=27., long_active=True)
          assert cands and all(np.isfinite(c[0]) for c in cands)
          fl.limit_accel(0.8, 25., 27.)

  def test_stop_light_detector_reads_the_model(self):
    from openpilot.sunnypilot.fork.longitudinal import StopLightDetector
    det = StopLightDetector()
    sm = self._sm(v=15.)
    sm["modelV2"] = service_message("modelV2", **_model(0.5))
    assert any(det.update(sm["modelV2"], sm["radarState"], 15., False) for _ in range(60))


class TestNudge:
  @staticmethod
  def _model(frame, offset):
    x = np.linspace(0., 50., 33).tolist()
    lines = [{"x": x, "y": [y] * 33, "t": x} for y in (-5.4 - offset, -1.8 - offset, 1.8 - offset, 5.4 - offset)]
    edges = [{"x": x, "y": [-7. - offset] * 33}, {"x": x, "y": [7. - offset] * 33}]
    t = np.linspace(0., 2., 33).tolist()
    return service_message("modelV2", frameId=frame, laneLines=lines, laneLineProbs=[0.5, 0.9, 0.9, 0.5],
                           laneLineStds=[0.3, 0.1, 0.1, 0.3], roadEdges=edges, roadEdgeStds=[0.3, 0.3],
                           position={"t": t, "y": [0.] * 33, "x": t})

  def test_should_nudge_on_strict_model_and_car_state(self):
    from openpilot.sunnypilot.fork.nudge_lane_keep import NudgeLaneKeep, nudge_mode
    n = NudgeLaneKeep()
    cs = service_message("carState", vEgo=25.)
    assert nudge_mode(True, True, cs, False)
    cs.cruiseState.available = True
    assert not nudge_mode(True, True, cs, False)
    cs.cruiseState.available = False
    out = []
    for frame in range(1, 120):
      m = self._model(frame, min(frame * 0.01, 0.95))
      for _ in range(5):
        out.append(n.should_nudge(m, cs, 0.))
        n.curvature_offset(25.)
    assert any(out)


class TestScreenLogic:
  def test_cruise_indicator_and_hold_bar(self):
    from openpilot.sunnypilot.fork.cruise_indicator import gap_button_down, indicator_from_sm
    sm = StrictSubMaster(["selfdriveState", "carState", "selfdriveStateSP", "carControl"],
                         carState={"vEgo": 20., "cruiseState": {"available": False}},
                         selfdriveStateSP={"forkClassicCruise": True, "mads": {"active": True}, "buttonsPressed": 1 << 11},
                         carControl={"latActive": True})
    ind = indicator_from_sm(sm, True, True)
    assert ind is not None and ind.value == "CLASSIC" and ind.caption == "nudging" and ind.dim
    assert gap_button_down(sm)
    sm["selfdriveState"] = service_message("selfdriveState", enabled=True)
    assert indicator_from_sm(sm, True, True).caption == "cruise"

  def test_radar_figures(self):
    from openpilot.sunnypilot.fork.radar_gap import radar_gap, radar_lead_speed
    rs = service_message("radarState", leadOne=_lead(d=32.5, v_lead=18.))
    assert radar_gap(rs) == 32.5 and radar_lead_speed(rs) == 18.
    rs = service_message("radarState", leadOne=_lead(radar=False))
    assert radar_gap(rs) is None and radar_lead_speed(rs) is None

  def test_heat_reads_the_enum_without_int(self):
    from openpilot.sunnypilot.fork.thermal import heat_summary
    from openpilot.sunnypilot.fork.sign_reader.reader import overheated
    ds = service_message("deviceState", cpuTempC=[60., 72.], gpuTempC=[65.], memoryTempC=50., maxTempC=72.,
                         thermalStatus="overheated")
    assert heat_summary(ds).level == 2
    assert overheated(ds)
    ds.thermalStatus = "green" if "green" in sc.find("log.DeviceState.ThermalStatus").values else 0
    assert not overheated(ds)


class TestCarAndSelfdrive:
  def test_brake_report_on_strict_car_params(self):
    from openpilot.sunnypilot.fork.brake_report import acc_braking

    class Parser:
      vl = {"PCM_CRUISE": {"ACC_BRAKING": 1.}}
    from opendbc.car import Bus
    cp = new("car.CarParams", brand="toyota")
    assert acc_braking(cp, {Bus.pt: Parser()})
    assert not acc_braking(new("car.CarParams", brand="honda"), {Bus.pt: Parser()})

  def test_cruise_mode_switch_reads_button_events(self):
    from openpilot.sunnypilot.fork.cruise_modes import CruiseModes
    cm = CruiseModes()
    press = service_message("carState", buttonEvents=[{"pressed": True, "type": "gapAdjustCruise"}])
    gap = [be.pressed for be in press.buttonEvents if be.type == "gapAdjustCruise"]
    assert gap == [True]
    cm.update(gap, 0., True)
    change, _ = cm.update([], 1.1, True)
    assert change == "classic"


def test_sign_reader_inputs_exist_in_this_schema():
  """Every model input the reader maps to a real service must read without falling back to 0 on a missing field."""
  from openpilot.sunnypilot.fork.sign_reader import inputs
  fields = ["livePose.orientationNED.z", "livePose.inputsOK", "livePose.sensorsOK", "gpsLocation.hasFix",
            "gpsLocationExternal.hasFix", "frogpilotCarState.vEgo"]
  sm = StrictSubMaster(sorted(set(inputs.needed_services(fields))), carState={"vEgo": 12.})
  for f in fields:
    inputs.read_field(sm, f)   # raises AttributeError on a field the schema doesn't have
  assert inputs.read_number(sm, "frogpilotCarState.vEgo") == 12.
