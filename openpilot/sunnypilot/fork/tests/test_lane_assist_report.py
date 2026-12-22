"""lane_assist_report.analyse on made-up drives (reading real logs needs the comma's cereal)."""
import math

from openpilot.sunnypilot.fork.lane_assist_report import Tick, analyse

TRIG = 0.99


def ticks(seconds, **kw):
  base = {"v": 25., "main": False, "mads_on": True, "mads_active": True, "lat": False, "panda_lat": True,
          "pressed": False, "blinker": False, "fault": False, "d_left": 1.8, "d_right": 1.8}
  base.update(kw)
  return [dict(base) for _ in range(int(seconds * 100))]


def build(*parts):
  out, t = [], 0.
  for part in parts:
    for d in part:
      out.append(Tick(t=t, **d))
      t += 0.01
  return out


def test_counts_nudges_and_misses():
  drive = build(ticks(5), ticks(1, d_right=0.9, lat=True), ticks(5),
                ticks(1, d_right=0.9, pressed=True), ticks(5),
                ticks(3, mads_on=False, mads_active=False), ticks(1, mads_on=False, mads_active=False, d_left=0.9), ticks(3))
  out = analyse(drive, TRIG)
  assert "3 times; a nudge came 1 times." in out
  assert "you were steering" in out
  assert "lane keeping was off" in out
  assert "1 nudges" in out


def test_off_reasons():
  drive = build(ticks(2), ticks(1, lkas=True), ticks(3, mads_on=False, mads_active=False), ticks(2),
                ticks(3, mads_on=False, mads_active=False, events=("controlsMismatchLateral",)), ticks(2))
  drive[200].lkas = True
  out = analyse(drive, TRIG)
  assert "lane button" in out
  assert "event: controlsMismatchLateral" in out


def test_panda_refusal_and_main_on_ignored():
  drive = build(ticks(10, panda_lat=False), ticks(10, main=True, mads_on=False))
  out = analyse(drive, TRIG)
  assert "panda not allowing steering: 10.0 s" in out and "old one" in out
  assert "On for 100 %" in out


def test_no_lines():
  out = analyse(build(ticks(5, d_left=math.nan, d_right=math.nan)), TRIG)
  assert "Never, with lines good enough" in out


def test_fields_read_exist_in_schema():
  from openpilot.sunnypilot.fork.tests import strict_capnp as sc
  reads = {
    "log.Event": ("selfdriveStateSP", "carControl", "pandaStates", "modelV2", "onroadEventsSP", "onroadEvents",
                  "carState", "logMonoTime"),
    "custom.SelfdriveStateSP": ("mads",),
    "custom.ModularAssistiveDrivingSystem": ("enabled", "active"),
    "car.CarControl": ("latActive",),
    "log.PandaState": ("controlsAllowedLateral",),
    "log.ModelDataV2": ("laneLines", "laneLineProbs", "laneLineStds"),
    "log.XYZTData": ("y",),
    "car.CarState": ("vEgo", "cruiseState", "steeringPressed", "leftBlinker", "rightBlinker", "steerFaultTemporary",
                     "steerFaultPermanent", "buttonEvents"),
    "car.CarState.CruiseState": ("available",),
    "car.CarState.ButtonEvent": ("type", "pressed"),
    "log.OnroadEvent": ("name",),
    "custom.OnroadEventSP": ("events",),
    "custom.OnroadEventSP.Event": ("name",),
  }
  for type_name, fields in reads.items():
    schema = sc.find(type_name, type_name.split(".")[0])
    for f in fields:
      assert f in schema.fields, f"{type_name}.{f}"
