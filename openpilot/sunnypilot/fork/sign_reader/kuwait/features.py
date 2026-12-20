"""
Camry fork Kuwait sign reader: turn a square crop around a found red ring into the numbers the digit reader uses.

Shared by the reader on the comma and by the training tools (tools/fork/sign_train), so both see exactly the same
features. numpy only (the comma has no scipy or OpenCV in this build).

A crop is a grey (luma) square around the ring, any size. It is resized to SIZE x SIZE, contrast-normalised, and
described by HOG (edge directions in 4x4 cells) plus a coarse copy of the pixels.
"""
import numpy as np

SIZE = 32
CELL = 4
BINS = 9
COARSE = 16


def resize(img: np.ndarray, size: int = SIZE) -> np.ndarray:
  """Area-ish resize of a 2-D float array to size x size (bilinear sampling at pixel centres)."""
  h, w = img.shape
  ys = (np.arange(size) + 0.5) * h / size - 0.5
  xs = (np.arange(size) + 0.5) * w / size - 0.5
  y0 = np.clip(np.floor(ys).astype(int), 0, h - 1)
  x0 = np.clip(np.floor(xs).astype(int), 0, w - 1)
  y1, x1 = np.clip(y0 + 1, 0, h - 1), np.clip(x0 + 1, 0, w - 1)
  wy, wx = np.clip(ys - y0, 0, 1)[:, None], np.clip(xs - x0, 0, 1)[None, :]
  a, b = img[y0][:, x0], img[y0][:, x1]
  c, d = img[y1][:, x0], img[y1][:, x1]
  return (a * (1 - wx) + b * wx) * (1 - wy) + (c * (1 - wx) + d * wx) * wy


def normalise(crop: np.ndarray) -> np.ndarray:
  """SIZE x SIZE float crop with mean 0 and unit contrast inside the sign's middle."""
  img = resize(crop.astype(np.float32), SIZE)
  if crop.shape[0] > 2 * SIZE:  # big crops: soften first so the resize doesn't alias
    img = resize(_box_down(crop.astype(np.float32), crop.shape[0] // SIZE), SIZE)
  centre = img[SIZE // 4:3 * SIZE // 4, SIZE // 4:3 * SIZE // 4]
  return (img - centre.mean()) / (centre.std() + 8.0)


def _box_down(img: np.ndarray, f: int) -> np.ndarray:
  h, w = (img.shape[0] // f) * f, (img.shape[1] // f) * f
  return img[:h, :w].reshape(h // f, f, w // f, f).mean(axis=(1, 3))


def hog(img: np.ndarray) -> np.ndarray:
  gy, gx = np.zeros_like(img), np.zeros_like(img)
  gy[1:-1] = img[2:] - img[:-2]
  gx[:, 1:-1] = img[:, 2:] - img[:, :-2]
  mag = np.hypot(gx, gy)
  ang = np.mod(np.arctan2(gy, gx), np.pi) / np.pi * BINS
  b0 = np.floor(ang).astype(int) % BINS
  frac = ang - np.floor(ang)
  n = SIZE // CELL
  cells = np.zeros((n, n, BINS), np.float32)
  cy, cx = np.indices(img.shape) // CELL
  np.add.at(cells, (cy, cx, b0), mag * (1 - frac))
  np.add.at(cells, (cy, cx, (b0 + 1) % BINS), mag * frac)
  blocks = np.concatenate([cells[:-1, :-1], cells[1:, :-1], cells[:-1, 1:], cells[1:, 1:]], axis=2)
  blocks = blocks / np.sqrt((blocks ** 2).sum(axis=2, keepdims=True) + 1e-3)
  return np.minimum(blocks, 0.2).ravel()


def features(crop: np.ndarray) -> np.ndarray:
  img = normalise(crop)
  coarse = img.reshape(COARSE, SIZE // COARSE, COARSE, SIZE // COARSE).mean(axis=(1, 3)).ravel() * 0.25
  return np.concatenate([hog(img), coarse]).astype(np.float32)


FEATURE_LEN = ((SIZE // CELL) - 1) ** 2 * 4 * BINS + COARSE * COARSE
