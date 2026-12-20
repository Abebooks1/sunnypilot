"""
Camry fork sign reader: what the model sees, for finding out why signs aren't read.

- debug.csv: one line per second while the reader runs: car speed, model runs, the strongest candidate sign of that
  second (signSpeedLimit, km/h) with its agreement, the held sign confidence, and the posted limit (speedLimit).
- crops/: small grayscale PNGs of what the model boxed as a sign (heldSign box), at most MAX_CROPS per drive and one
  every CROP_GAP seconds, so a drive shows whether it finds Kuwait's signs at all and how they look to it.
Both stay on the comma (in /data/media/0/fork_sign_reader); nothing is uploaded. debug.csv restarts past MAX_LOG_BYTES.
"""
import os
import struct
import time
import zlib

import numpy as np

MS_TO_KPH = 3.6
MAX_CROPS = 40
CROP_GAP = 2.0          # s between saved crops
CROP_MARGIN = 0.5       # share of the box added on each side
MAX_LOG_BYTES = 5_000_000
FIELDS = ["time", "speed_kph", "runs", "sign_kph", "sign_as_mph", "agreement", "held_conf", "posted_kph", "mode", "gps_fix"]


def png_gray(img: np.ndarray) -> bytes:
  """Minimal 8-bit grayscale PNG writer (no Pillow on the comma)."""
  img = np.ascontiguousarray(img, dtype=np.uint8)
  h, w = img.shape
  raw = b"".join(b"\x00" + img[y].tobytes() for y in range(h))

  def chunk(tag: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xffffffff)

  return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0)) +
          chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def crop_box(width: int, height: int, box: tuple[float, float, float, float]) -> tuple[int, int, int, int] | None:
  left, top, right, bottom = box
  if not (right > left and bottom > top):
    return None
  mx, my = (right - left) * CROP_MARGIN, (bottom - top) * CROP_MARGIN
  l, t = max(int(left - mx), 0), max(int(top - my), 0)
  r, b = min(int(right + mx + 1), width), min(int(bottom + my + 1), height)
  return (l, t, r, b) if r - l >= 4 and b - t >= 4 else None


class SignDebug:
  def __init__(self, log_dir: str):
    self.log_dir = log_dir
    self.crop_dir = os.path.join(log_dir, "crops")
    self.second_start = None
    self.crops_saved = 0
    self.last_crop = -1e9
    self._reset()

  def _reset(self):
    self.runs = 0
    self.best_agreement = -1.
    self.best_sign = 0.
    self.held_conf = 0.
    self.posted = 0.
    self.mode = 0

  def add(self, now: float, outputs: dict, state, speed_ms: float, gps_fix: bool) -> dict | None:
    """Feed one model run. Returns the finished line for the previous second (and writes it), else None."""
    line = None
    if self.second_start is None:
      self.second_start = now
    elif now - self.second_start >= 1.0:
      line = self._flush(speed_ms, gps_fix)
      self.second_start = now
    self.runs += 1
    get = lambda name: float(state[outputs[name]]) if name in outputs else 0.  # noqa: E731
    agreement, sign = get("signAgreement"), get("signSpeedLimit")
    if sign > 0 and agreement > self.best_agreement:
      self.best_agreement, self.best_sign = agreement, sign
    self.held_conf = max(self.held_conf, get("heldSignConfidence"))
    self.posted = max(self.posted, get("speedLimit"))
    self.mode = int(get("mode"))
    return line

  def _flush(self, speed_ms: float, gps_fix: bool) -> dict:
    line = {
      "time": time.strftime("%Y-%m-%d %H:%M:%S"),
      "speed_kph": round(speed_ms * MS_TO_KPH),
      "runs": self.runs,
      "sign_kph": round(self.best_sign * MS_TO_KPH) if self.best_sign > 0 else 0,
      "sign_as_mph": round(self.best_sign * 2.2369363) if self.best_sign > 0 else 0,  # if the model read it as a US sign
      "agreement": round(self.best_agreement, 3) if self.best_agreement >= 0 else "",
      "held_conf": round(self.held_conf, 3),
      "posted_kph": round(self.posted * MS_TO_KPH) if self.posted > 0 else 0,
      "mode": self.mode,
      "gps_fix": int(gps_fix),
    }
    self._write(line)
    self._reset()
    return line

  def _write(self, line: dict) -> None:
    try:
      os.makedirs(self.log_dir, exist_ok=True)
      path = os.path.join(self.log_dir, "debug.csv")
      if os.path.exists(path) and os.path.getsize(path) > MAX_LOG_BYTES:
        os.replace(path, path + ".old")
      new = not os.path.exists(path)
      with open(path, "a") as f:
        if new:
          f.write(",".join(FIELDS) + "\n")
        f.write(",".join(str(line[k]) for k in FIELDS) + "\n")
    except OSError:
      pass

  def maybe_crop(self, now: float, outputs: dict, state, frame: np.ndarray, width: int, height: int, stride: int) -> str | None:
    """Save the boxed sign as a PNG when the model holds one (rate and count limited). Returns the file name."""
    names = ("heldSignConfidence", "heldSignLeft", "heldSignTop", "heldSignRight", "heldSignBottom")
    if self.crops_saved >= MAX_CROPS or now - self.last_crop < CROP_GAP or not all(n in outputs for n in names):
      return None
    if float(state[outputs["heldSignConfidence"]]) <= 0:
      return None
    box = crop_box(width, height, tuple(float(state[outputs[n]]) for n in names[1:]))
    if box is None or frame.size < stride * height:
      return None
    l, t, r, b = box
    y = frame[:stride * height].reshape(height, stride)[t:b, l:r]
    try:
      os.makedirs(self.crop_dir, exist_ok=True)
      sign = float(state[outputs["signSpeedLimit"]]) * MS_TO_KPH if "signSpeedLimit" in outputs else 0
      conf = round(100 * float(state[outputs["heldSignConfidence"]]))
      name = f"{time.strftime('%H%M%S')}_{self.crops_saved:02d}_{round(sign)}kph_{conf}pct.png"
      with open(os.path.join(self.crop_dir, name), "wb") as f:
        f.write(png_gray(y))
    except OSError:
      return None
    self.crops_saved += 1
    self.last_crop = now
    return name
