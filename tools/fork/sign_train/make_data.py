#!/usr/bin/env python3
"""Camry fork: render a set of training pictures (render.py) and save their features. Usage: make_data.py out.npz count seed [test]"""
import os
import random
import sys
from multiprocessing import Pool

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..")))
from render import TEST_FONTS, TRAIN_FONTS, sample
from openpilot.sunnypilot.fork.sign_reader.kuwait.features import features


def chunk(args):
  seed, n, test = args
  rng = random.Random(seed)
  fonts = TEST_FONTS if test else TRAIN_FONTS
  X, y, crops = [], [], []
  for _ in range(n):
    g, label = sample(rng, fonts)
    X.append(features(g))
    y.append(label)
    if len(crops) < 200:
      crops.append(g)
  return np.array(X), np.array(y), crops


if __name__ == "__main__":
  out, count, seed = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
  test = len(sys.argv) > 4
  per = 2000
  jobs = [(seed * 100000 + i, min(per, count - i * per), test) for i in range((count + per - 1) // per)]
  with Pool(os.cpu_count()) as p:
    parts = p.map(chunk, jobs)
  X = np.concatenate([a for a, _, _ in parts])
  y = np.concatenate([b for _, b, _ in parts])
  np.savez_compressed(out, X=X, y=y)
  print(out, X.shape, np.bincount(y))
