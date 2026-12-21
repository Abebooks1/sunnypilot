#!/usr/bin/env python3
"""
Camry fork: steering check over a drive, from the logs the comma keeps on its own storage.

Run on the comma (one line):
  ssh comma@IP -i ~/.ssh/id_comma "bash -lc 'cd /data/openpilot && python3 openpilot/sunnypilot/fork/steering_report.py'"
That checks the newest drive. To check another, add its name (ls /data/media/0/realdata shows them, the part before the
last --), or a number to check the newest few drives together, e.g. steering_report.py 3.

What it tells you, for the time steering was on above 30 km/h:
  - torque: how often the steering command sat at the 1500 cap the panda allows, the curves where the car turned less
    than openpilot wanted while at that cap, how often the 100 deg/s guard cut torque, and the peak motor torque.
    If torque never ran out, a weaker feel in curves is the line openpilot picked, not strength.
  - the tune it ran: the learned torque factor against the stock one, and the learned steering delay.
  - lane position: where the car sat on straight road and how far toward the inside of curves (from the lane lines).
  - the stock lane tracing: the Camry's camera still sends its own steering angle requests (0x191) while the comma
    holds them back; when it does, its wanted wheel angle is compared with what openpilot actually steered.
Nothing is changed or uploaded. It only reads the drive's rlog (qlog when the rlog is gone, which is coarser).
"""
import glob
import itertools
import math
import os
import sys
from dataclasses import dataclass, field

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
REALDATA = "/data/media/0/realdata"

STEER_MAX = 1500                 # panda torque cap (opendbc toyota.h), carOutput torque is a share of this
STOCK_LAT_ACCEL_FACTOR = 2.3548  # opendbc torque_data params.toml, TOYOTA_CAMRY_TSS2
MIN_SPEED = 30 / 3.6             # m/s
AT_LIMIT = 0.98                  # share of the torque cap
CURVE = 1.0                      # m/s^2 of wanted lateral acceleration that counts as a curve
STRAIGHT = 0.3                   # m/s^2
SHORT = 0.3                      # m/s^2 the car fell short of what openpilot wanted, at the cap, to list the curve
RATE_GUARD = 100.                # deg/s, car controller cuts torque above this (EPS fault prevention)
CAM_LTA = 0x191                  # STEERING_LTA from the camera (bus 2)


@dataclass
class Row:
  t: float
  v: float
  active: bool
  pressed: bool
  desired: float          # m/s^2 lateral accel openpilot wanted (torque state, right-positive like openpilot's curvature)
  actual: float
  cmd: float              # torque asked for, share of the cap (carControl)
  out: float              # torque sent after the panda-matching limits (carOutput)
  eps: float              # EPS motor torque reading
  rate: float             # deg/s steering wheel speed
  angle: float            # deg
  lane_pos: float = math.nan   # m, car right of the lane centre
  cam_req: bool = False
  cam_angle: float = math.nan
  dt: float = 0.01        # s this row stands for (set by analyse)


@dataclass
class Meta:
  segments: int = 0
  files: list = field(default_factory=list)
  qlog_only: bool = False
  laf: float = math.nan
  friction: float = math.nan
  learned: bool = False
  delay: float = math.nan
  cam_frames: int = 0


def _mmss(t: float) -> str:
  return f"{int(t // 60)}:{int(t % 60):02d}"


def _sign(x: float) -> float:
  return 1. if x >= 0 else -1.


def decode_cam_lta(dat: bytes) -> tuple[bool, float]:
  """STEERING_LTA: STEER_REQUEST bit 0, STEER_ANGLE_CMD 15|16@0- (0.0573 deg)."""
  if len(dat) < 3:
    return False, math.nan
  raw = (dat[1] << 8) | dat[2]
  if raw & 0x8000:
    raw -= 0x10000
  return bool(dat[0] & 0x01), raw * 0.0573


def curve_events(rows: list[Row], gap: float = 3.0) -> list[dict]:
  """Moments at the torque cap where the car turned less than wanted, merged when closer than gap seconds."""
  events: list[dict] = []
  for r in rows:
    if not (r.active and not r.pressed and r.v >= MIN_SPEED and abs(r.desired) >= CURVE and abs(r.out) >= AT_LIMIT):
      continue
    short = (r.desired - r.actual) * _sign(r.desired)
    if short < SHORT:
      continue
    if events and r.t - events[-1]["end"] < gap:
      e = events[-1]
      e["end"] = r.t
      if short > e["short"]:
        e.update(short=short, desired=r.desired, actual=r.actual, v=r.v, t=r.t)
    else:
      events.append({"start": r.t, "end": r.t, "t": r.t, "short": short, "desired": r.desired, "actual": r.actual, "v": r.v})
  return events


def _set_durations(rows: list[Row]) -> None:
  for a, b in itertools.pairwise(rows):
    a.dt = min(max(b.t - a.t, 0.), 0.2)
  if rows:
    rows[-1].dt = rows[-2].dt if len(rows) > 1 else 0.01


def _time(rows) -> float:
  return sum(r.dt for r in rows)


def analyse(rows: list[Row], meta: Meta) -> str:
  out: list[str] = []
  say = out.append
  _set_durations(rows)
  steer = [r for r in rows if r.active and not r.pressed and r.v >= MIN_SPEED]
  t_total = (rows[-1].t - rows[0].t) if rows else 0.
  src = "qlog (coarse, every 0.1 s)" if meta.qlog_only else "rlog"
  say(f"Drive: {meta.segments} segment(s), {t_total / 60:.1f} min, read from {src}.")
  say(f"Steering on above 30 km/h: {_time(steer) / 60:.1f} min.")
  if not steer:
    say("Nothing to check: steering wasn't on above 30 km/h in this drive.")
    return "\n".join(out)

  # torque
  curves = [r for r in steer if abs(r.desired) >= CURVE]
  at_cap = [r for r in steer if abs(r.out) >= AT_LIMIT]
  at_cap_curves = [r for r in curves if abs(r.out) >= AT_LIMIT]
  limited = [r for r in steer if abs(r.cmd - r.out) > 0.05 and abs(r.cmd) > abs(r.out)]
  guard = [r for r in steer if abs(r.rate) >= RATE_GUARD and abs(r.cmd) > 0.05 and abs(r.out) < 1e-3]
  peak_eps = max(abs(r.eps) for r in steer)
  peak_out = max(abs(r.out) for r in steer)
  events = curve_events(rows)
  say("")
  say("TORQUE")
  say(f"  Highest torque sent: {peak_out * 100:.0f} % of the 1500 cap. Highest EPS motor reading: {peak_eps:.0f}.")
  say(f"  At the cap: {_time(at_cap):.1f} s in all, {_time(at_cap_curves):.1f} s of {_time(curves):.0f} s in curves " +
      f"(wanted {CURVE:.1f} m/s^2 or more).")
  say(f"  Torque held back while building up (1 s to full, or more than 350 ahead of the motor): {_time(limited):.1f} s.")
  say(f"  Torque cut by the 100 deg/s wheel speed guard: {_time(guard):.1f} s.")
  if events:
    say(f"  Curves where torque ran out and the car turned less than wanted ({len(events)}):")
    for e in sorted(events, key=lambda e: -e["short"])[:8]:
      say(f"    at {_mmss(e['t'] - rows[0].t)}, {e['v'] * 3.6:.0f} km/h: wanted {abs(e['desired']):.1f} m/s^2, " +
          f"got {abs(e['actual']):.1f}, for {e['end'] - e['start'] + rows[0].dt:.1f} s")
    say("  Verdict: torque ran out in those curves. openpilot was at its 1500 cap there; the stock lane tracing steers by")
    say("  angle and the EPS picks its own torque, so it could turn tighter in the same spot.")
  else:
    say("  Verdict: torque never ran out in a curve. Where the car felt weak, openpilot had torque to spare;")
    say("  the difference is the line and timing it picked, not strength.")

  # tune
  say("")
  say("TUNE")
  if math.isfinite(meta.laf):
    rel = STOCK_LAT_ACCEL_FACTOR / meta.laf * 100.
    used = "in use" if meta.learned else "not in use yet (stock values used)"
    say(f"  Learned torque factor {meta.laf:.2f} (stock {STOCK_LAT_ACCEL_FACTOR:.2f}), friction {meta.friction:.3f}: {used}.")
    if meta.learned:
      say(f"  With it, openpilot asks for {rel:.0f} % of the stock torque for the same curve.")
  else:
    say("  No learned torque values in this drive.")
  if math.isfinite(meta.delay):
    say(f"  Steering delay used: {meta.delay:.2f} s (stock 0.12 s plus software delay). Longer delays turn in earlier.")

  # lane position
  say("")
  say("LANE POSITION (from the lane lines; + right of centre)")
  straight_pos = [r.lane_pos for r in steer if abs(r.desired) < STRAIGHT and math.isfinite(r.lane_pos)]
  centre = sum(straight_pos) / len(straight_pos) if straight_pos else math.nan
  if straight_pos:
    say(f"  Straight road: {centre * 100:+.0f} cm on average (this is taken as the lane centre below).")
    for name, side in (("right-hand", 1.), ("left-hand", -1.)):
      side_rows = [r for r in curves if _sign(r.desired) == side and math.isfinite(r.lane_pos)]
      inward = [(r.lane_pos - centre) * side for r in side_rows]
      if _time(side_rows) < 2.:
        say(f"  {name} curves: too little time with good lines to say.")
        continue
      mean = sum(inward) / len(inward)
      far = sum(1 for x in inward if x > 0.3) / len(inward) * 100.
      say(f"  {name} curves: {mean * 100:+.0f} cm toward the inside on average (+ = inside), " +
          f"more than 30 cm inside {far:.0f} % of the time.")
  else:
    say("  No straight road with good lines in this drive.")

  # stock lane tracing
  say("")
  say("STOCK LANE TRACING (camera's own requests, held back by the comma)")
  cam = [r for r in steer if r.cam_req and math.isfinite(r.cam_angle)]
  if meta.qlog_only:
    say("  Not in qlogs (CAN isn't kept there).")
  elif not meta.cam_frames:
    say("  The camera sent no steering requests in this drive, so there is nothing to compare.")
  elif _time(cam) < 2.:
    say(f"  Requests seen, but only {_time(cam):.1f} s while openpilot steered above 30 km/h: too little to compare.")
  else:
    cam_curves = [r for r in cam if abs(r.desired) >= CURVE]
    say(f"  Camera requested steering for {_time(cam):.0f} s while openpilot steered ({_time(cam_curves):.0f} s in curves).")
    if _time(cam_curves) >= 2.:
      more = [(abs(r.cam_angle) - abs(r.angle)) for r in cam_curves if _sign(r.cam_angle) == _sign(r.angle)]
      if more:
        m = sum(more) / len(more)
        word = "more" if m > 0 else "less"
        say(f"  In curves the stock system wanted {abs(m):.1f} deg {word} wheel angle than openpilot steered, on average.")
  return "\n".join(out)


# ---- reading the logs (needs the comma's python with openpilot's cereal) ----

def drive_segments(arg: str | None) -> list[list[str]]:
  segs = [d for d in glob.glob(os.path.join(REALDATA, "*--*")) if os.path.isdir(d)]
  routes: dict[str, list[str]] = {}
  for d in segs:
    name, _, num = os.path.basename(d).rpartition("--")
    if num.isdigit():
      routes.setdefault(name, []).append(d)
  for k in routes:
    routes[k].sort(key=lambda d: int(d.rpartition("--")[2]))
  order = sorted(routes, key=lambda k: max(os.path.getmtime(d) for d in routes[k]))
  if arg and not arg.isdigit():
    return [routes[arg]] if arg in routes else []
  n = int(arg) if arg else 1
  return [routes[k] for k in order[-n:]]


def _log_file(seg: str) -> tuple[str | None, bool]:
  for name, q in (("rlog.zst", False), ("rlog", False), ("rlog.bz2", False), ("qlog.zst", True), ("qlog", True),
                  ("qlog.bz2", True)):
    p = os.path.join(seg, name)
    if os.path.exists(p):
      return p, q
  return None, False


def read_rows(segments: list[str]) -> tuple[list[Row], Meta]:
  sys.path.insert(0, ROOT)
  from openpilot.cereal import log  # only on the comma

  meta = Meta(segments=len(segments))
  rows: list[Row] = []
  st: dict = {"v": 0., "pressed": False, "eps": 0., "rate": 0., "angle": 0., "active": False, "cmd": 0., "out": 0.,
              "lane_pos": math.nan, "cam_req": False, "cam_angle": math.nan}
  qlogs = []
  for seg in segments:
    fn, q = _log_file(seg)
    if fn is None:
      continue
    qlogs.append(q)
    meta.files.append(fn)
    with open(fn, "rb") as f:
      dat = f.read()
    if fn.endswith(".zst"):
      import zstandard
      with zstandard.ZstdDecompressor().stream_reader(dat) as r:
        dat = r.read()
    elif fn.endswith(".bz2"):
      import bz2
      dat = bz2.decompress(dat)
    try:
      events = log.Event.read_multiple_bytes(dat)
      for e in events:
        w = e.which()
        if w == "carState":
          cs = e.carState
          st.update(v=cs.vEgo, pressed=cs.steeringPressed, eps=cs.steeringTorqueEps, rate=cs.steeringRateDeg,
                    angle=cs.steeringAngleDeg)
        elif w == "carControl":
          st.update(active=e.carControl.latActive, cmd=e.carControl.actuators.torque)
        elif w == "carOutput":
          st["out"] = e.carOutput.actuatorsOutput.torque
        elif w == "modelV2":
          lines = e.modelV2.laneLines
          probs = e.modelV2.laneLineProbs
          if len(lines) >= 3 and len(probs) >= 3 and probs[1] > 0.5 and probs[2] > 0.5:
            yl, yr = lines[1].y[0], lines[2].y[0]
            st["lane_pos"] = -(yl + yr) / 2. if 2.6 <= yr - yl <= 4.8 else math.nan
          else:
            st["lane_pos"] = math.nan
        elif w == "lateralDelay":
          meta.delay = e.lateralDelay.lateralDelay
        elif w == "lateralTorqueParameters":
          p = e.lateralTorqueParameters
          meta.laf, meta.friction, meta.learned = p.latAccelFactorFiltered, p.frictionCoefficientFiltered, p.useParams
        elif w == "can":
          for c in e.can:
            if c.address == CAM_LTA and c.src == 2:
              meta.cam_frames += 1
              st["cam_req"], st["cam_angle"] = decode_cam_lta(bytes(c.dat))
        elif w == "controlsState":
          cs = e.controlsState
          if cs.lateralControlState.which() != "torqueState":
            continue
          ts = cs.lateralControlState.torqueState
          rows.append(Row(t=e.logMonoTime * 1e-9, v=st["v"], active=st["active"], pressed=st["pressed"],
                          desired=ts.desiredLateralAccel, actual=ts.actualLateralAccel, cmd=st["cmd"], out=st["out"],
                          eps=st["eps"], rate=st["rate"], angle=st["angle"], lane_pos=st["lane_pos"],
                          cam_req=st["cam_req"], cam_angle=st["cam_angle"]))
    except Exception as err:  # a half-written last segment still leaves the rest usable
      print(f"(stopped reading {os.path.basename(seg)} early: {err})", file=sys.stderr)
  meta.qlog_only = bool(qlogs) and all(qlogs)
  return rows, meta


def main() -> int:
  arg = sys.argv[1] if len(sys.argv) > 1 else None
  drives = drive_segments(arg)
  if not drives:
    print(f"No drive found{' named ' + arg if arg and not arg.isdigit() else ''} in {REALDATA}.")
    return 1
  segments = [s for d in drives for s in d]
  print(f"Reading {len(segments)} segment(s) from {os.path.basename(drives[0][0]).rpartition('--')[0]}" +
        f"{' and newer' if len(drives) > 1 else ''}...")
  rows, meta = read_rows(segments)
  if not rows:
    print("No steering data in those logs.")
    return 1
  print(analyse(rows, meta))
  return 0


if __name__ == "__main__":
  sys.exit(main())
