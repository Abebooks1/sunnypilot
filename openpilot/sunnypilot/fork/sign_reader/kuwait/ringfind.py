"""
Camry fork Kuwait sign reader: find round red rings (speed limit signs) in a comma four road camera frame.

numpy only. Works on the frame's colour (chroma) plane, which NV12 already stores at half size (672x380 for the comma
four's 1344x760 road camera): marks red pixels, then scores every place and size for "a red ring with no red inside"
with FFT convolution, one ring size at a time. Returns a few best candidates as (x, y, radius) in full-size pixels,
for the digit reader (classifier.py) to look at. The finder is meant to over-find: the digit reader decides.
"""
import numpy as np

RADII = (3, 4, 5, 6, 8, 10, 13, 16, 20, 25)   # half-size pixels: sign diameters 12-100 px on the full frame
TOP_FRACTION = 0.8                             # signs are above the bottom fifth of the frame (bonnet, road)
MIN_SCORE = 0.42
MAX_CANDIDATES = 6
RING_IN, RING_OUT, HOLE = 0.68, 1.05, 0.55     # ring band and the inside that must not be red, as fractions of r


def red_mask(u: np.ndarray, v: np.ndarray) -> np.ndarray:
  """Red in NV12 chroma (BT.601): Cr well above neutral and above Cb's excess."""
  cr, cb = v.astype(np.int16) - 128, u.astype(np.int16) - 128
  # loose on purpose: sun-faded signs turn pink and dusk makes them dark; the digit reader rejects what isn't a sign
  return ((cr > 11) & (cr > 1.5 * cb + 6)).astype(np.float32)


def _kernel(r: int, pad: int) -> np.ndarray:
  size = 2 * pad + 1
  yy, xx = np.indices((size, size)) - pad
  d = np.hypot(yy, xx)
  ring = ((d >= RING_IN * r) & (d <= RING_OUT * r)).astype(np.float32)
  hole = (d <= HOLE * r).astype(np.float32)
  return ring / ring.sum() - 0.8 * hole / hole.sum()


class RingFinder:
  def __init__(self):
    self._shape = None
    self._kernels = None

  def _prepare(self, h: int, w: int) -> None:
    pad = int(np.ceil(RADII[-1] * RING_OUT)) + 1
    self._pad = pad
    self._fshape = (h + 2 * pad, w + 2 * pad)
    ks = []
    for r in RADII:
      k = np.zeros(self._fshape, np.float32)
      kk = _kernel(r, pad)
      k[:kk.shape[0], :kk.shape[1]] = kk
      k = np.roll(k, (-pad, -pad), axis=(0, 1))   # centre the kernel at (0, 0)
      ks.append(np.conj(np.fft.rfft2(k)))         # correlation
    self._kernels = ks
    self._shape = (h, w)

  def find(self, frame: np.ndarray, width: int, height: int, stride: int, uv_offset: int) -> list[tuple[float, float, float, float]]:
    """[(x, y, radius, score)] in full-size pixels, best first."""
    rows = int(height // 2 * TOP_FRACTION)
    uv = frame[uv_offset:uv_offset + (height // 2) * stride].reshape(height // 2, stride // 2, 2)[:rows, :width // 2]
    mask = red_mask(uv[..., 0], uv[..., 1])
    if mask.sum() < 4:
      return []
    h, w = mask.shape
    if self._shape != (h, w):
      self._prepare(h, w)
    big = np.zeros(self._fshape, np.float32)
    big[:h, :w] = mask
    fm = np.fft.rfft2(big)
    best = np.full((h, w), -1.0, np.float32)
    best_r = np.zeros((h, w), np.int16)
    for r, k in zip(RADII, self._kernels, strict=True):
      s = np.fft.irfft2(fm * k, s=self._fshape)[:h, :w]
      better = s > best
      best[better], best_r[better] = s[better], r
    cands = []
    flat = np.argsort(best, axis=None)[::-1]
    for idx in flat[:400]:
      y, x = divmod(int(idx), w)
      score = float(best[y, x])
      if score < MIN_SCORE:
        break
      r = int(best_r[y, x])
      if any((x - cx) ** 2 + (y - cy) ** 2 < (max(r, cr) * 1.2) ** 2 for cx, cy, cr, _ in cands):
        continue
      cands.append((x, y, r, score))
      if len(cands) >= MAX_CANDIDATES:
        break
    return [(2 * x + 1.0, 2 * y + 1.0, 2.0 * r, s) for x, y, r, s in cands]


def crop(frame: np.ndarray, width: int, height: int, stride: int, x: float, y: float, radius: float) -> np.ndarray | None:
  """Grey square around a ring, as the digit reader was trained on (side 2.2 x radius). None if off the frame."""
  half = radius * 1.1
  x0, y0, x1, y1 = int(round(x - half)), int(round(y - half)), int(round(x + half)), int(round(y + half))
  if x0 < 0 or y0 < 0 or x1 > width or y1 > height or x1 - x0 < 6:
    return None
  return frame[:height * stride].reshape(height, stride)[y0:y1, x0:x1]
