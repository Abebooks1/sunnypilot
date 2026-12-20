#!/usr/bin/env python3
"""Camry fork: accuracy of the Kuwait sign digit reader by sign size, on fresh pictures in a font it never trained on.
Usage: evaluate.py model.npz [per_bucket]"""
import os
import random
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..")))
import render
from openpilot.sunnypilot.fork.sign_reader.kuwait.classifier import DigitReader, NONE

BUCKETS = [(10, 16), (16, 24), (24, 36), (36, 60), (60, 90)]
THRESHOLDS = (0.8, 0.9, 0.95, 0.98)


def main():
  reader = DigitReader(sys.argv[1])
  n = int(sys.argv[2]) if len(sys.argv) > 2 else 600
  rng = random.Random(99)
  print("sign size (px) | read right | read wrong | no read, at each confidence needed:", THRESHOLDS)
  for lo, hi in BUCKETS:
    crops, labels = [], []
    for _ in range(n):
      label = rng.randrange(len(render.SPEEDS))
      img = render.speed_sign(rng, render.SPEEDS[label], render.TEST_FONTS)
      crops.append(render.degrade(img, rng, rng.uniform(lo, hi)))
      labels.append(label)
    p = reader.probs(crops)
    k, conf = p.argmax(1), p.max(1)
    row = []
    for t in THRESHOLDS:
      shown = (conf >= t) & (k != NONE)
      right = (shown & (k == np.array(labels))).mean()
      wrong = (shown & (k != np.array(labels))).mean()
      row.append(f"{right:5.1%} {wrong:5.1%} {1 - right - wrong:5.1%}")
    print(f"{lo:3d}-{hi:<3d}", " | ".join(row))
  # look-alikes that must never be read as a speed
  crops = []
  for _ in range(n * 3):
    img = render.other_round_sign(rng, render.TEST_FONTS) if rng.random() < 0.7 else render.clutter(rng)
    crops.append(render.degrade(img, rng, rng.choice([rng.uniform(10, 24), rng.uniform(24, 90)])))
  p = reader.probs(crops)
  k, conf = p.argmax(1), p.max(1)
  print("look-alikes read as a speed:", " | ".join(f"{t}: {((conf >= t) & (k != NONE)).mean():.2%}" for t in THRESHOLDS))


if __name__ == "__main__":
  main()
