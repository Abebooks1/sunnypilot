#!/usr/bin/env python3
"""Camry fork: says whether the panda runs the firmware built from this checkout (no openpilot imports, plain python3).
Run on the comma: python3 /data/openpilot/openpilot/sunnypilot/fork/panda_check.py"""
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
FW = os.path.join(ROOT, "panda", "board", "obj", "panda_h7.bin.signed")
PARAM = "/data/params/d/ForkPandaFirmware"
SAFETY = os.path.join(ROOT, "opendbc_repo", "opendbc", "safety", "sunnypilot", "mads.h")


def main() -> int:
  try:
    with open(FW, "rb") as f:
      f.seek(-128, 2)
      built = f.read(128).hex()[:16]
  except OSError:
    print("panda firmware: not built yet (let the comma finish its update and start once)")
    return 1
  try:
    with open(PARAM) as f:
      running = f.read().strip()
  except OSError:
    running = ""
  try:
    with open(SAFETY) as f:
      has_change = "lateral_without_acc_main" in f.read()
  except OSError:
    has_change = False
  if not has_change:
    print("panda firmware: this checkout doesn't have the lane assist panda change yet (update first)")
    return 1
  if running and running == built:
    print(f"panda firmware: NEW, lane assist with cruise main off is in the panda ({running})")
    return 0
  print(f"panda firmware: OLD or unknown (running {running or 'unknown'}, built {built}). Start the car once with the comma on and check again.")
  return 1


if __name__ == "__main__":
  sys.exit(main())
