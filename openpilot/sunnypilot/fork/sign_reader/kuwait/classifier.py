"""
Camry fork Kuwait sign reader: the digit reader. Reads a crop around a red ring (ringfind.py) as one of the Kuwait
speed limits in km/h, or "none" (not a speed limit sign, or can't tell).

A small neural network (two hidden layers) on the crop's features (features.py), run with numpy. Its weights are in
digits.npz next to this file, trained only on synthetic pictures made by tools/fork/sign_train (no downloaded data).
"""
import os

import numpy as np

from openpilot.sunnypilot.fork.sign_reader.kuwait.features import features

SPEEDS = [20, 25, 30, 40, 45, 50, 60, 70, 80, 90, 100, 110, 120, 130, 140]   # same order as the training classes
NONE = len(SPEEDS)
WEIGHTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "digits.npz")


class DigitReader:
  def __init__(self, path: str = WEIGHTS):
    w = np.load(path)
    self.mean, self.std = w["mean"], w["std"]
    self.layers = [(w["W1"], w["b1"]), (w["W2"], w["b2"]), (w["W3"], w["b3"])]

  def probs(self, crops: list[np.ndarray]) -> np.ndarray:
    """Class probabilities, one row per crop (columns: SPEEDS..., none)."""
    if not crops:
      return np.zeros((0, NONE + 1), np.float32)
    x = (np.stack([features(c) for c in crops]) - self.mean) / self.std
    for i, (W, b) in enumerate(self.layers):
      x = x @ W + b
      if i < len(self.layers) - 1:
        x = np.maximum(x, 0)
    x = x - x.max(axis=1, keepdims=True)
    e = np.exp(x)
    return e / e.sum(axis=1, keepdims=True)

  def read(self, crop: np.ndarray) -> tuple[int, float]:
    """(km/h or 0 for none, probability)."""
    p = self.probs([crop])[0]
    k = int(p.argmax())
    return (SPEEDS[k] if k < NONE else 0), float(p[k])
