#!/usr/bin/env python3
"""Camry fork: train the Kuwait sign digit reader (numpy MLP). Usage: train.py train.npz val.npz out_model.npz [epochs]"""
import sys
import time

import numpy as np


def relu(x):
  return np.maximum(x, 0)


def softmax(z):
  z = z - z.max(axis=1, keepdims=True)
  e = np.exp(z)
  return e / e.sum(axis=1, keepdims=True)


def forward(p, X):
  h1 = relu(X @ p["W1"] + p["b1"])
  h2 = relu(h1 @ p["W2"] + p["b2"])
  return h1, h2, h2 @ p["W3"] + p["b3"]


def main():
  tr, va, out = np.load(sys.argv[1]), np.load(sys.argv[2]), sys.argv[3]
  epochs = int(sys.argv[4]) if len(sys.argv) > 4 else 30
  X, y = tr["X"].astype(np.float32), tr["y"]
  Xv, yv = va["X"].astype(np.float32), va["y"]
  mean, std = X.mean(0), X.std(0) + 1e-3
  X, Xv = (X - mean) / std, (Xv - mean) / std
  k, d = int(y.max()) + 1, X.shape[1]
  rng = np.random.default_rng(0)
  H1, H2 = 512, 160
  p = {"W1": rng.normal(0, np.sqrt(2 / d), (d, H1)).astype(np.float32), "b1": np.zeros(H1, np.float32),
       "W2": rng.normal(0, np.sqrt(2 / H1), (H1, H2)).astype(np.float32), "b2": np.zeros(H2, np.float32),
       "W3": rng.normal(0, np.sqrt(2 / H2), (H2, k)).astype(np.float32), "b3": np.zeros(k, np.float32)}
  m = {n: np.zeros_like(v) for n, v in p.items()}
  v2 = {n: np.zeros_like(v) for n, v in p.items()}
  lr, b1, b2, wd, bs, t = 1e-3, 0.9, 0.999, 1e-4, 256, 0
  smooth = 0.0
  best, best_p = 0, None
  for ep in range(epochs):
    t0 = time.monotonic()
    order = rng.permutation(len(X))
    lr_ep = lr * 0.5 * (1 + np.cos(np.pi * ep / epochs))
    for i in range(0, len(X), bs):
      idx = order[i:i + bs]
      xb, yb = X[idx], y[idx]
      xb = xb * (rng.random(xb.shape, dtype=np.float32) > 0.1) / 0.9  # input dropout
      h1, h2, z = forward(p, xb)
      prob = softmax(z)
      target = np.full_like(prob, smooth / k)
      target[np.arange(len(yb)), yb] += 1 - smooth
      g = (prob - target) / len(yb)
      grads = {"W3": h2.T @ g, "b3": g.sum(0)}
      g2 = (g @ p["W3"].T) * (h2 > 0)
      grads["W2"], grads["b2"] = h1.T @ g2, g2.sum(0)
      g1 = (g2 @ p["W2"].T) * (h1 > 0)
      grads["W1"], grads["b1"] = xb.T @ g1, g1.sum(0)
      t += 1
      for n in p:
        gr = grads[n] + (wd * p[n] if n.startswith("W") else 0)
        m[n] = b1 * m[n] + (1 - b1) * gr
        v2[n] = b2 * v2[n] + (1 - b2) * gr * gr
        p[n] -= lr_ep * (m[n] / (1 - b1 ** t)) / (np.sqrt(v2[n] / (1 - b2 ** t)) + 1e-8)
    acc = (forward(p, Xv)[2].argmax(1) == yv).mean()
    print(f"epoch {ep + 1}: val accuracy {acc:.4f} ({time.monotonic() - t0:.0f} s)", flush=True)
    if acc > best:
      best, best_p = acc, {n: v.copy() for n, v in p.items()}
  np.savez_compressed(out, mean=mean.astype(np.float32), std=std.astype(np.float32), **best_p)
  print("saved", out, "best val accuracy", best)


if __name__ == "__main__":
  main()
