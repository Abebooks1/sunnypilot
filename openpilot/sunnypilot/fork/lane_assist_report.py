#!/usr/bin/env python3
"""
Camry fork: lane assist check over a drive (cruise main off: nudges), from the logs the comma keeps on its own storage.

Run on the comma (one line):
  ssh comma@IP -i ~/.ssh/id_comma "bash -lc 'cd /data/openpilot && python3 openpilot/sunnypilot/fork/lane_assist_report.py'"
That checks the newest drive; add a drive name or a number of drives like steering_report.py.

What it tells you, for the time with the cruise main button off above 20 km/h:
  - how much of it lane keeping was on, and each time it went off: the lane button, an event, or the panda
  - whether the panda allowed steering whenever lane keeping was on, and any steering faults
  - the nudges: how many, how long, which side
  - every time a tyre reached the nudge start point: whether a nudge came, and if not, why (lane keeping off, your
    steering, blinker, too slow, lines too faint)
Nothing is changed or uploaded. It only reads the drive's rlog (qlog when the rlog is gone, which is coarser).
"""
import itertools
import math
import os
import sys
from dataclasses import dataclass, field

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
sys.path.insert(0, ROOT)
from openpilot.sunnypilot.fork.steering_report import REALDATA, drive_segments, _log_file, _mmss
from openpilot.sunnypilot.fork.nudge_lane_keep import (TRIGGER_POINTS, NUDGE_POINT_DEFAULT, MIN_SPEED,
                                                       MIN_LINE_QUALITY, CAMERA_OFFSET, line_quality, option)

PARAMS = "/data/params/d"
GAP = 2.0                       # s between two separate line approaches
NUDGE_WINDOW = 0.6              # s after an approach starts in which a nudge counts as its answer


@dataclass
class Tick:
  t: float
  v: float
  main: bool
  mads_on: bool
  mads_active: bool
  lat: bool
  panda_lat: bool
  pressed: bool
  blinker: bool
  fault: bool
  lkas: bool = False                       # lane button press this tick
  d_left: float = math.nan                  # m from the car's centre to the left line (nan: no good line)
  d_right: float = math.nan
  events: tuple = ()                        # event names active now
  dt: float = 0.01


@dataclass
class Report:
  lines: list = field(default_factory=list)

  def say(self, s: str = "") -> None:
    self.lines.append(s)


def _runs(ticks, pred):
  """(start index, end index) of each run of ticks where pred holds."""
  runs, start = [], None
  for i, k in enumerate(ticks):
    if pred(k) and start is None:
      start = i
    elif not pred(k) and start is not None:
      runs.append((start, i - 1))
      start = None
  if start is not None:
    runs.append((start, len(ticks) - 1))
  return runs


def _dur(ticks, a, b) -> float:
  return sum(k.dt for k in ticks[a:b + 1])


def why_off(ticks, i) -> str:
  """Why lane keeping went off at tick i: the lane button just before, an event, or nothing seen."""
  t0 = ticks[i].t
  for k in reversed(ticks[max(0, i - 100):i + 1]):
    if k.lkas and t0 - k.t <= 1.0:
      return "lane button"
  names = [n for n in ticks[i].events + (ticks[i - 1].events if i else ()) if n not in ("silentLkasEnable", "lkasEnable")]
  if names:
    return "event: " + ", ".join(sorted(set(names))[:4])
  return "no button press or event seen"


def analyse(ticks: list[Tick], trigger: float, qlog: bool = False) -> str:
  r = Report()
  for a, b in itertools.pairwise(ticks):
    a.dt = min(max(b.t - a.t, 0.), 0.2)
  base = ticks[0].t if ticks else 0.
  scope = [k for k in ticks if not k.main and k.v >= MIN_SPEED]
  r.say(f"Read from {'qlog (coarse)' if qlog else 'rlog'}. Nudge start point: {trigger:.2f} m from the car's centre to the line.")
  r.say(f"Cruise main off above 20 km/h: {sum(k.dt for k in scope) / 60:.1f} min.")
  if not scope:
    r.say("Nothing to check: no driving with cruise main off above 20 km/h in this drive.")
    return "\n".join(r.lines)

  on = sum(k.dt for k in scope if k.mads_on)
  r.say("")
  r.say("LANE KEEPING (main off)")
  r.say(f"  On for {on / sum(k.dt for k in scope) * 100:.0f} % of that time.")
  offs = _runs(ticks, lambda k: not k.mads_on)
  listed = 0
  for a, b in offs:
    if a == 0 or ticks[a].main or ticks[a].v < MIN_SPEED:
      continue
    if listed < 10:
      r.say(f"  Off at {_mmss(ticks[a].t - base)} for {_dur(ticks, a, b):.0f} s: {why_off(ticks, a)}")
    listed += 1
  if listed > 10:
    r.say(f"  ... and {listed - 10} more times.")
  presses = [k for k in ticks if k.lkas]
  r.say(f"  Lane button presses seen: {len(presses)}" +
        (" (at " + ", ".join(_mmss(k.t - base) for k in presses[:8]) + ")" if presses else "."))

  r.say("")
  r.say("PANDA AND STEERING")
  refused = sum(k.dt for k in scope if k.mads_active and not k.panda_lat)
  r.say(f"  Lane keeping on but the panda not allowing steering: {refused:.1f} s" +
        (" (the panda firmware may be the old one)." if refused > 5 else "."))
  faults = _runs(scope, lambda k: k.fault)
  r.say(f"  Steering faults with main off: {len(faults)}" +
        (", first at " + _mmss(scope[faults[0][0]].t - base) if faults else "."))

  nudges = _runs(ticks, lambda k: k.lat and not k.main and k.mads_on)
  r.say("")
  r.say("NUDGES")
  if nudges:
    lens = [_dur(ticks, a, b) for a, b in nudges]
    r.say(f"  {len(nudges)} nudges, {sum(lens) / len(lens):.1f} s long on average, longest {max(lens):.1f} s.")
  else:
    r.say("  None.")

  # line approaches
  def near(k):
    return (math.isfinite(k.d_left) and k.d_left < trigger) or (math.isfinite(k.d_right) and k.d_right < trigger)
  approaches = []
  for a, b in _runs(ticks, lambda k: near(k) and not k.main):
    if approaches and ticks[a].t - ticks[approaches[-1][1]].t < GAP:
      approaches[-1] = (approaches[-1][0], b)
    else:
      approaches.append((a, b))
  r.say("")
  r.say("TYRE AT THE NUDGE START POINT (main off)")
  if not approaches:
    r.say("  Never, with lines good enough to measure.")
    return "\n".join(r.lines)
  reasons: dict[str, int] = {}
  answered = 0
  missed = []
  for a, b in approaches:
    window = [k for k in ticks[a:b + 1] if k.t - ticks[a].t <= max(NUDGE_WINDOW, ticks[b].t - ticks[a].t)]
    if any(k.lat for k in window):
      answered += 1
      continue
    k = ticks[a]
    if not k.mads_on:
      why = "lane keeping was off"
    elif k.v < MIN_SPEED:
      why = "below 20 km/h"
    elif k.blinker or any(x.blinker for x in ticks[max(0, a - 300):a]):
      why = "blinker on or just used"
    elif any(x.pressed for x in ticks[max(0, a - 150):a + 1]):
      why = "you were steering (the nudge waits 1.5 s after you steer)"
    elif not k.mads_active:
      why = "lane keeping paused"
    elif k.fault:
      why = "steering fault"
    else:
      why = "no reason found (send this to Claude)"
    reasons[why] = reasons.get(why, 0) + 1
    missed.append((k.t - base, why))
  r.say(f"  {len(approaches)} times; a nudge came {answered} times.")
  for why, n in sorted(reasons.items(), key=lambda x: -x[1]):
    r.say(f"  No nudge, {why}: {n}")
  for t, why in missed[:8]:
    r.say(f"    at {_mmss(t)}: {why}")
  return "\n".join(r.lines)


# ---- reading the logs (needs the comma's python with openpilot's cereal) ----

def _line_dists(model) -> tuple[float, float]:
  lines, probs, stds = list(model.laneLines), list(model.laneLineProbs), list(model.laneLineStds)
  out = [math.nan, math.nan]
  if len(lines) >= 3 and len(probs) >= 3:
    for i, side in ((0, 1), (1, 2)):
      std = float(stds[side]) if len(stds) > side else None
      y = lines[side].y[0] if len(lines[side].y) else math.nan
      if math.isfinite(y) and line_quality(float(probs[side]), std) >= MIN_LINE_QUALITY:
        out[i] = (-y - CAMERA_OFFSET) if side == 1 else (y + CAMERA_OFFSET)
  return out[0], out[1]


def read_ticks(segments: list[str]) -> tuple[list[Tick], bool]:
  from openpilot.cereal import log  # only on the comma
  st = {"mads_on": False, "mads_active": False, "lat": False, "panda_lat": False, "d": (math.nan, math.nan),
        "ev_sp": (), "ev": ()}
  ticks: list[Tick] = []
  qlogs = []
  for seg in segments:
    fn, q = _log_file(seg)
    if fn is None:
      continue
    qlogs.append(q)
    with open(fn, "rb") as f:
      dat = f.read()
    if fn.endswith(".zst"):
      import zstandard
      with zstandard.ZstdDecompressor().stream_reader(dat) as rd:
        dat = rd.read()
    elif fn.endswith(".bz2"):
      import bz2
      dat = bz2.decompress(dat)
    try:
      for e in log.Event.read_multiple_bytes(dat):
        w = e.which()
        if w == "selfdriveStateSP":
          m = e.selfdriveStateSP.mads
          st["mads_on"], st["mads_active"] = m.enabled, m.active
        elif w == "carControl":
          st["lat"] = e.carControl.latActive
        elif w == "pandaStates":
          if len(e.pandaStates):
            st["panda_lat"] = e.pandaStates[0].controlsAllowedLateral
        elif w == "modelV2":
          st["d"] = _line_dists(e.modelV2)
        elif w == "onroadEventsSP":
          st["ev_sp"] = tuple(str(x.name) for x in e.onroadEventsSP.events)
        elif w == "onroadEvents":
          st["ev"] = tuple(str(x.name) for x in e.onroadEvents)
        elif w == "carState":
          cs = e.carState
          lkas = any(str(be.type) == "lkas" and be.pressed for be in cs.buttonEvents)
          ticks.append(Tick(t=e.logMonoTime * 1e-9, v=cs.vEgo, main=cs.cruiseState.available, mads_on=st["mads_on"],
                            mads_active=st["mads_active"], lat=st["lat"], panda_lat=st["panda_lat"],
                            pressed=cs.steeringPressed, blinker=cs.leftBlinker or cs.rightBlinker,
                            fault=cs.steerFaultTemporary or cs.steerFaultPermanent, lkas=lkas,
                            d_left=st["d"][0], d_right=st["d"][1], events=st["ev_sp"] + st["ev"]))
    except Exception as err:  # a half-written last segment still leaves the rest usable
      print(f"(stopped reading {os.path.basename(seg)} early: {err})", file=sys.stderr)
  return ticks, bool(qlogs) and all(qlogs)


def nudge_trigger() -> float:
  try:
    with open(os.path.join(PARAMS, "ForkNudgePoint")) as f:
      return option(TRIGGER_POINTS, f.read().strip(), NUDGE_POINT_DEFAULT)
  except OSError:
    return TRIGGER_POINTS[NUDGE_POINT_DEFAULT]


def main() -> int:
  arg = sys.argv[1] if len(sys.argv) > 1 else None
  drives = drive_segments(arg)
  if not drives:
    print(f"No drive found in {REALDATA}.")
    return 1
  segments = [s for d in drives for s in d]
  print(f"Reading {len(segments)} segment(s) from {os.path.basename(drives[0][0]).rpartition('--')[0]}...")
  ticks, qlog = read_ticks(segments)
  if not ticks:
    print("No car data in those logs.")
    return 1
  print(analyse(ticks, nudge_trigger(), qlog))
  return 0


if __name__ == "__main__":
  sys.exit(main())
