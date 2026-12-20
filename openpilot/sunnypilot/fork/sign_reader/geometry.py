"""
Camry fork sign reader: make comma four road frames look like comma 3X frames to FrogPilot's sign model.

FrogPilot's model was built for the comma 3X road camera (1928x1208, focal length 2648 px). It shrinks every frame by a
fixed factor before looking for signs, so on the comma four's much wider road camera (1344x760, focal length 1141.5 px,
os04c10) a sign comes out about 2.3 times smaller than the model expects, and it found none on a whole drive.

to_3x_frame() crops the part of the comma four frame that the 3X camera would see (same field of view, around the
optical centre) and scales it up to 1928x1208 NV12, so signs reach the model at the size it was trained on. Frames that
are already 3X sized pass through unchanged. Nearest-neighbour scaling: cheap (index arrays built once per frame size)
and good enough, since the model downscales again straight after.
"""
import numpy as np

# comma 3X / 3 road camera (common/transformations/camera.py, ar0231 / ox03c10)
TARGET_W, TARGET_H, TARGET_FOCAL = 1928, 1208, 2648.0
# comma four road camera (os04c10)
FOUR_W, FOUR_H, FOUR_FOCAL = 1344, 760, 1522.0 * 3 / 4


class FrameGeometry:
  """Converts frames of one size; rebuilds its index arrays only when the frame size changes."""

  def __init__(self):
    self._key = None
    self._ys = self._xs = self._uv_rows = self._uv_pairs = None
    self._out = None

  @staticmethod
  def needs_conversion(width: int, height: int) -> bool:
    return (width, height) == (FOUR_W, FOUR_H)

  def _build(self, width: int, height: int, focal: float) -> None:
    scale = focal / TARGET_FOCAL              # source pixels per target pixel (about 0.43)
    crop_w, crop_h = TARGET_W * scale, TARGET_H * scale
    x0, y0 = width / 2 - crop_w / 2, height / 2 - crop_h / 2
    tx, ty = np.arange(TARGET_W), np.arange(TARGET_H)
    self._xs = np.clip((x0 + (tx + 0.5) * scale).astype(np.int64), 0, width - 1)
    self._ys = np.clip((y0 + (ty + 0.5) * scale).astype(np.int64), 0, height - 1)
    # NV12 chroma: one interleaved UV pair per 2x2 luma block
    self._uv_pairs = self._xs[0::2] // 2
    self._uv_rows = self._ys[0::2] // 2
    self._out = np.empty(TARGET_W * TARGET_H * 3 // 2, np.uint8)
    self._key = (width, height, focal)

  def to_3x_frame(self, frame: np.ndarray, width: int, height: int, stride: int, uv_offset: int,
                  focal: float = FOUR_FOCAL) -> tuple[np.ndarray, int, int, int, int]:
    """(frame, width, height, stride, uv_offset) to give the model. frame: flat uint8 NV12 buffer."""
    if not self.needs_conversion(width, height):
      return frame, width, height, stride, uv_offset
    if self._key != (width, height, focal):
      self._build(width, height, focal)
    y_plane = frame[:height * stride].reshape(height, stride)
    uv_plane = frame[uv_offset:uv_offset + (height // 2) * stride].reshape(height // 2, stride // 2, 2)
    out = self._out
    out[:TARGET_W * TARGET_H].reshape(TARGET_H, TARGET_W)[:] = y_plane[self._ys[:, None], self._xs[None, :]]
    out[TARGET_W * TARGET_H:].reshape(TARGET_H // 2, TARGET_W // 2, 2)[:] = uv_plane[self._uv_rows[:, None], self._uv_pairs[None, :]]
    return out, TARGET_W, TARGET_H, TARGET_W, TARGET_W * TARGET_H
