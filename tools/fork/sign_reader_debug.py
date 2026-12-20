#!/usr/bin/env python3
"""
Camry fork: summary of what the speed sign reader saw on recent drives (read-only). On the comma:
  PYTHONPATH=/data/openpilot python3 tools/fork/sign_reader_debug.py
Reads /data/media/0/fork_sign_reader/debug.csv (one line per second), signs.csv and crops/.
"""
import csv
import os
import sys
from collections import Counter, defaultdict

LOG_DIR = os.environ.get("FORK_SIGN_READER_LOG_DIR", "/data/media/0/fork_sign_reader")


def main(log_dir: str = LOG_DIR) -> None:
  path = os.path.join(log_dir, "debug.csv")
  if not os.path.exists(path):
    print(f"no {path} yet: drive with this update first")
    return
  with open(path) as f:
    rows = list(csv.DictReader(f))
  num = lambda r, k: float(r[k]) if r.get(k) not in (None, "") else 0.  # noqa: E731
  moving = [r for r in rows if num(r, "speed_kph") >= 20]
  runs = [num(r, "runs") for r in rows]
  avg_runs = sum(runs) / max(len(runs), 1)
  print(f"seconds logged: {len(rows)}  (moving >= 20 km/h: {len(moving)}),  model runs per second: avg {avg_runs:.1f}, max {max(runs, default=0):.0f}")
  print(f"seconds with GPS fix: {sum(1 for r in rows if num(r, 'gps_fix'))}")
  cand = defaultdict(float)
  seconds = Counter()
  for r in rows:
    k = int(num(r, "sign_kph"))
    if k > 0:
      seconds[k] += 1
      cand[k] = max(cand[k], num(r, "agreement"))
  if cand:
    print("candidate signs the model considered (km/h: seconds seen, best agreement 0-1):")
    for k in sorted(cand):
      print(f"  {k}: {seconds[k]} s, {cand[k]:.2f}")
  else:
    print("candidate signs: NONE (the model never put up a sign candidate)")
  held = [num(r, "held_conf") for r in rows]
  print(f"held sign confidence: max {max(held, default=0):.3f}, seconds above 0: {sum(1 for h in held if h > 0)}")
  posted = Counter(int(num(r, "posted_kph")) for r in rows if num(r, "posted_kph") > 0)
  print(f"posted limits (model settled): {dict(posted) if posted else 'none'}")
  for d in ("crops", "crops.prev"):
    cdir = os.path.join(log_dir, d)
    files = sorted(os.listdir(cdir)) if os.path.isdir(cdir) else []
    print(f"{d}: {len(files)} images" + (f" (e.g. {', '.join(files[:6])})" if files else ""))
  signs = os.path.join(log_dir, "signs.csv")
  if os.path.exists(signs):
    with open(signs) as f:
      lines = f.read().splitlines()
    print(f"signs shown on screen: {max(len(lines) - 1, 0)}")
    for line in lines[-10:]:
      print("  " + line)
  else:
    print("signs shown on screen: 0")


if __name__ == "__main__":
  sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else LOG_DIR))
