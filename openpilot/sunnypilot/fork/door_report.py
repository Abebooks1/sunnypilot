#!/usr/bin/env python3
"""
Camry fork: automatic door lock check over a drive, from the logs the comma keeps on its own storage.

Run on the comma (one line):
  ssh comma@IP -i ~/.ssh/id_comma "bash -lc 'cd /data/openpilot && python3 openpilot/sunnypilot/fork/door_report.py'"
That checks the newest drive; add a drive name or a number of drives like steering_report.py.

It lists every lock and unlock command with the speed, whether the panda let it out, what the body computer answered,
and each change of the car's own lock status message, if this Camry sends one. Nothing is changed or uploaded.
"""
import os
import sys
from dataclasses import dataclass

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
sys.path.insert(0, ROOT)
from openpilot.sunnypilot.fork.steering_report import REALDATA, drive_segments, _log_file, _mmss
from openpilot.sunnypilot.fork.door_locks import ADDR, LOCK_CMD, UNLOCK_CMD

COMMANDS = {LOCK_CMD: "lock", UNLOCK_CMD: "unlock"}
REPLY_ADDR = ADDR + 8
BODY = LOCK_CMD[0]             # the body computer's sub-address
DOOR_LOCKS_ADDR = 0x638        # DOOR_LOCKS, LOCK_STATUS 20|1: 0 locked, 1 unlocked
SENT, BLOCKED = 128, 192       # panda echoes a sent frame on bus + 128 and a refused one on bus + 192
ANSWER_TIME = 1.0              # s after a command in which the panda's echo, an answer or a status change belongs to it


@dataclass
class Seen:
  t: float
  kind: str           # command, sent, blocked, reply, status, park
  what: str = ""
  kph: float = 0.


def frame(t: float, addr: int, dat: bytes, src: int, kph: float) -> Seen | None:
  """What one CAN frame says about the doors, or None."""
  if addr == ADDR and dat in COMMANDS and src in (SENT, BLOCKED):
    return Seen(t, "sent" if src == SENT else "blocked", COMMANDS[dat], kph)
  if addr == REPLY_ADDR and src == 0 and len(dat) >= 4 and dat[0] == BODY:
    if dat[2] == 0x70 and dat[3] == LOCK_CMD[3]:
      return Seen(t, "reply", "accepted", kph)
    if dat[2] == 0x7F and dat[3] == LOCK_CMD[2]:
      return Seen(t, "reply", f"refused (code {dat[4]:02X})" if len(dat) > 4 else "refused", kph)
  if addr == DOOR_LOCKS_ADDR and src == 0 and len(dat) >= 3:
    return Seen(t, "status", "unlocked" if dat[2] & 0x10 else "locked", kph)
  return None


def analyse(seen: list[Seen], start: float) -> str:
  lines = ["DOOR COMMANDS"]
  commands = [s for s in seen if s.kind == "command"]
  status = [s for s in seen if s.kind == "status"]
  parks = [s for s in seen if s.kind == "park"]
  for c in commands:
    after = [s for s in seen if c.t <= s.t <= c.t + ANSWER_TIME]
    if any(s.kind == "sent" and s.what == c.what for s in after):
      panda = "sent to the car"
    elif any(s.kind == "blocked" and s.what == c.what for s in after):
      panda = "BLOCKED by the panda"
    else:
      panda = "no echo from the panda"
    reply = next((s.what for s in after if s.kind == "reply"), "no answer seen")
    now = [s.what for s in after if s.kind == "status"]
    lines.append(f"  {_mmss(c.t - start)}, {c.kph:.0f} km/h, {c.what}: {panda}; body computer: {reply}" +
                 (f"; car says {now[-1]}" if now else ""))
  if not commands:
    lines.append("  None. Automatic door locks may be off, or were turned on after this drive started.")
  lines += ["", f"SHIFTS INTO PARK: {len(parks)}" + (" (at " + ", ".join(_mmss(p.t - start) for p in parks[:10]) + ")" if parks else "")]
  lines += ["", "THE CAR'S OWN LOCK STATUS"]
  if status:
    last = None
    for s in status:
      if s.what != last:
        lines.append(f"  {_mmss(s.t - start)}, {s.kph:.0f} km/h: {s.what}")
      last = s.what
  else:
    lines.append("  This Camry doesn't send that message where the comma can read it.")
  return "\n".join(lines)


def read(segments: list[str]) -> tuple[list[Seen], float]:
  from openpilot.cereal import log  # only on the comma
  seen: list[Seen] = []
  start, kph, park = None, 0., None
  for seg in segments:
    fn, qlog = _log_file(seg)
    if fn is None or qlog:     # the qlog leaves most CAN frames out
      continue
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
        t = e.logMonoTime * 1e-9
        start = t if start is None else start
        if w == "can":
          for m in e.can:
            if m.address in (ADDR, REPLY_ADDR, DOOR_LOCKS_ADDR):
              s = frame(t, m.address, bytes(m.dat), m.src, kph)
              if s is not None:
                seen.append(s)
        elif w == "sendcan":
          seen += [Seen(t, "command", COMMANDS[bytes(m.dat)], kph) for m in e.sendcan if m.address == ADDR and bytes(m.dat) in COMMANDS]
        elif w == "carState":
          kph = e.carState.vEgoCluster * 3.6
          now = str(e.carState.gearShifter) == "park"
          if now and park is False:
            seen.append(Seen(t, "park", kph=kph))
          park = now
    except Exception as err:  # a half-written last segment still leaves the rest usable
      print(f"(stopped reading {os.path.basename(seg)} early: {err})", file=sys.stderr)
  return sorted(seen, key=lambda s: s.t), start or 0.


def main() -> int:
  drives = drive_segments(sys.argv[1] if len(sys.argv) > 1 else None)
  if not drives:
    print(f"No drive found in {REALDATA}.")
    return 1
  for d in drives:
    print(f"Reading {len(d)} segment(s) from {os.path.basename(d[0]).rpartition('--')[0]}...")
    print(analyse(*read(d)))
  return 0


if __name__ == "__main__":
  sys.exit(main())
