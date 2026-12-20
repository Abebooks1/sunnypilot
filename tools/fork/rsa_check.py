#!/usr/bin/env python3
"""
Does this Toyota's front camera send Road Sign Assist (RSA) data on CAN?

The camera (FCM) sends RSA1 (0x489 / 1161), RSA2 (0x48A / 1162) and RSA3 (0x48B / 1163)
on the camera bus (bus 2 on the comma) when the car has RSA. sunnypilot already reads
RSA1/RSA2 for its "car" speed limit source, so if they carry signs, no camera model is needed.

Two ways to run it on the comma (SSH), from any folder:
  cd /data/openpilot && PYTHONPATH=/data/openpilot python3 /tmp/rsa_check.py          # scan saved drives (rlogs)
  cd /data/openpilot && PYTHONPATH=/data/openpilot python3 /tmp/rsa_check.py --live   # watch live while onroad

Read only: it changes nothing on the car or the comma.
"""
import argparse
import glob
import os
import sys
import time
from collections import Counter, defaultdict

RSA_ADDRS = {1161: "RSA1", 1162: "RSA2", 1163: "RSA3"}

TSGN_NAMES = {0: "none", 1: "speed limit (km/h)", 36: "speed limit (mph)", 65: "no overtaking", 66: "no overtaking"}


def motorola(dat: bytes, start: int, size: int) -> int:
  """Extract a big-endian (Motorola, @0) DBC signal. start = DBC start bit (MSB)."""
  val = 0
  bit = start
  for _ in range(size):
    byte, pos = divmod(bit, 8)
    val = (val << 1) | ((dat[byte] >> pos) & 1) if byte < len(dat) else val << 1
    # next bit towards LSB: move right inside the byte, wrap to the next byte's MSB
    if pos == 0:
      bit = (byte + 1) * 8 + 7
    else:
      bit -= 1
  return val


def decode(addr: int, dat: bytes) -> dict:
  if addr == 1161:
    return {"TSGN1": motorola(dat, 7, 8), "SPDVAL1": motorola(dat, 23, 8), "SPLSGN1": motorola(dat, 31, 4),
            "SPLSGN2": motorola(dat, 27, 4), "TSGN2": motorola(dat, 39, 8), "SPDVAL2": motorola(dat, 55, 8)}
  if addr == 1162:
    return {"TSGN3": motorola(dat, 7, 8), "TSGN4": motorola(dat, 39, 8), "SGNNUMP": motorola(dat, 53, 3),
            "SGNNUMA": motorola(dat, 50, 3), "SPDUNT": motorola(dat, 63, 2), "TSRWMSG": motorola(dat, 61, 2)}
  if addr == 1163:
    return {"TSREQPD": motorola(dat, 7, 1), "TSRMSW": motorola(dat, 6, 1), "TSRSPU": motorola(dat, 33, 2)}
  return {}


def strip_counter(addr: int, dat: bytes) -> bytes:
  """Blank the 1 Hz SYNCID counter so identical payloads group together."""
  b = bytearray(dat)
  if addr in (1161, 1162) and len(b) == 8:
    b[7] &= 0xF0
  return bytes(b)


class Tally:
  def __init__(self):
    self.count = Counter()            # (src, addr) -> n
    self.payloads = defaultdict(Counter)  # (src, addr) -> payload -> n
    self.signs = Counter()            # (TSGN1, SPDVAL1) seen in RSA1
    self.all_addrs = Counter()        # src -> n frames (to show the logs had CAN at all)

  def add(self, src: int, addr: int, dat: bytes):
    self.all_addrs[src] += 1
    if addr not in RSA_ADDRS:
      return
    self.count[(src, addr)] += 1
    self.payloads[(src, addr)][strip_counter(addr, dat)] += 1
    if addr == 1161:
      d = decode(addr, dat)
      self.signs[(d["TSGN1"], d["SPDVAL1"])] += 1

  def report(self):
    print()
    if not self.all_addrs:
      print("No CAN frames found at all. Nothing to judge (no rlogs, or the comma was not onroad).")
      return
    print("CAN frames read per bus: " + ", ".join(f"bus {s}: {n}" for s, n in sorted(self.all_addrs.items())))
    if not self.count:
      print("\nRESULT: no RSA1/RSA2/RSA3 messages at all.")
      print("The front camera is not sending Road Sign Assist data, so the comma cannot read hidden RSA.")
      print("(A camera-based sign reader is the way to go.)")
      return
    print("\nRSA messages found:")
    for (src, addr), n in sorted(self.count.items()):
      print(f"  bus {src}  {RSA_ADDRS[addr]} (0x{addr:03X})  {n} frames, {len(self.payloads[(src, addr)])} different payloads")
      for p, c in self.payloads[(src, addr)].most_common(8):
        print(f"      {p.hex()}  x{c}  {decode(addr, p)}")
    real = {k: v for k, v in self.signs.items() if k[0] in (1, 36) and 0 < k[1] < 200}
    print()
    if real:
      print("RESULT: the camera IS sending speed limit signs. Seen (sign type, value):")
      for (t, v), c in sorted(real.items(), key=lambda kv: -kv[1]):
        print(f"  {TSGN_NAMES.get(t, t)}: {v}   ({c} frames)")
      print("sunnypilot's 'car' speed limit source should already work with this.")
    else:
      print("RESULT: RSA messages exist but carried no speed limit sign so far.")
      print("Either no sign was passed while logging, or RSA is switched off/coded off in the camera.")
      print("Run again with --live and drive past a few speed limit signs to be sure.")


def scan_logs(root: str, max_segments: int):
  import zstandard as zstd
  from openpilot.cereal import log

  segs = sorted(glob.glob(os.path.join(root, "*", "rlog*")), key=os.path.getmtime, reverse=True)
  if max_segments:
    segs = segs[:max_segments]
  print(f"Scanning {len(segs)} rlog files under {root} (newest first). This can take a few minutes.")
  t = Tally()
  for i, path in enumerate(segs):
    try:
      with open(path, "rb") as f:
        raw = f.read()
      if path.endswith(".zst"):
        raw = zstd.ZstdDecompressor().stream_reader(raw).read()
      elif path.endswith(".bz2"):
        import bz2
        raw = bz2.decompress(raw)
      for evt in log.Event.read_multiple_bytes(raw):
        if evt.which() == "can":
          for c in evt.can:
            t.add(c.src, c.address, bytes(c.dat))
    except Exception as e:  # a segment still being written, or a damaged file
      print(f"  skipped {path}: {e}")
    if (i + 1) % 10 == 0:
      found = sum(t.count.values())
      print(f"  {i + 1}/{len(segs)} files, RSA frames so far: {found}")
  t.report()


def live(seconds: int):
  import openpilot.cereal.messaging as messaging
  sock = messaging.sub_sock("can", conflate=False)
  t = Tally()
  last_sign = None
  start = time.monotonic()
  print("Watching CAN live. Drive past speed limit signs. Ctrl+C to stop.")
  try:
    while seconds == 0 or time.monotonic() - start < seconds:
      for msg in messaging.drain_sock(sock, wait_for_one=True):
        for c in msg.can:
          t.add(c.src, c.address, bytes(c.dat))
          if c.address == 1161:
            d = decode(1161, bytes(c.dat))
            sign = (c.src, d["TSGN1"], d["SPDVAL1"])
            if sign != last_sign:
              last_sign = sign
              print(f"{time.strftime('%H:%M:%S')}  bus {c.src}  RSA1 {bytes(c.dat).hex()}  {d}")
  except KeyboardInterrupt:
    pass
  t.report()


if __name__ == "__main__":
  ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  ap.add_argument("--live", action="store_true", help="watch live CAN while the comma is onroad")
  ap.add_argument("--seconds", type=int, default=0, help="stop live mode after N seconds (0 = until Ctrl+C)")
  ap.add_argument("--root", default="/data/media/0/realdata", help="where the drive logs are")
  ap.add_argument("--max-segments", type=int, default=0, help="only scan the newest N rlogs (0 = all)")
  args = ap.parse_args()
  if args.live:
    live(args.seconds)
  else:
    if not os.path.isdir(args.root):
      sys.exit(f"{args.root} not found")
    scan_logs(args.root, args.max_segments)
