"""
Camry fork Kuwait sign reader: one look at a road camera frame (param ForkSignOwnModel). Display only.

Finds red rings (ringfind.py), reads the best few with the digit reader (classifier.py), and returns the most confident
speed limit if the reader is at least SHOW_CONFIDENCE sure (with several sure signs in one frame, as on Saudi boards
that give a limit per vehicle type, the highest one, which is the car limit). The reader process (../reader.py) then still needs the
same number twice, at least 0.3 s apart, before the screen shows it (hold.py), so one odd reading never shows.

Results are also given in the same shape as FrogPilot's model outputs (OUTPUTS), so the per-second debug log and the
saved crops (../debug.py) work unchanged.
"""
import numpy as np

from openpilot.sunnypilot.fork.sign_reader.kuwait.classifier import NONE, SPEEDS, DigitReader
from openpilot.sunnypilot.fork.sign_reader.kuwait.ringfind import RingFinder, crop

SHOW_CONFIDENCE = 0.95
MIN_READ_DIAMETER = 20.  # px: smaller rings are too far away to read reliably (tests: 1 in 10 wrong below 16 px)
MAX_READS = 4            # rings read per frame (best ring scores first)
OUTPUTS = {name: i for i, name in enumerate(
  ("frameId", "mode", "signAgreement", "signSpeedLimit", "speedLimit", "heldSignConfidence",
   "heldSignLeft", "heldSignTop", "heldSignRight", "heldSignBottom"))}


class KuwaitSignEngine:
  def __init__(self, weights: str | None = None):
    self.finder = RingFinder()
    self.reader = DigitReader(weights) if weights else DigitReader()

  def look(self, frame: np.ndarray, width: int, height: int, stride: int, uv_offset: int, frame_id: int = 0):
    """(limit m/s or 0, state array laid out as OUTPUTS)."""
    state = np.zeros(len(OUTPUTS), np.float32)
    state[OUTPUTS["frameId"]] = frame_id
    rings = self.finder.find(frame, width, height, stride, uv_offset)[:MAX_READS]
    state[OUTPUTS["mode"]] = len(rings)   # debug log "mode" column: rings found
    crops, kept = [], []
    for x, y, r, _ in rings:
      if 2 * r < MIN_READ_DIAMETER:
        continue
      c = crop(frame, width, height, stride, x, y, r)
      if c is not None:
        crops.append(c)
        kept.append((x, y, r))
    if not crops:
      return 0., state
    p = self.reader.probs(crops)
    speed_p = p[:, :NONE]
    conf_each = speed_p.max(axis=1)
    sure = np.flatnonzero(conf_each >= SHOW_CONFIDENCE)
    if len(sure):
      # several sure signs at once (e.g. a Saudi board with a limit per vehicle type): the highest is the car limit
      i = int(max(sure, key=lambda j: SPEEDS[int(speed_p[j].argmax())]))
    else:
      i = int(conf_each.argmax())
    k, conf = int(speed_p[i].argmax()), float(speed_p[i].max())
    kph = SPEEDS[k]
    state[OUTPUTS["signAgreement"]] = conf
    state[OUTPUTS["signSpeedLimit"]] = kph / 3.6
    # the box of the ring read best, sure or not: the debug log saves a few of these as small pictures per drive, so
    # real signs the reader isn't sure about can be checked and trained on (no road pictures are kept)
    x, y, r = kept[i]
    state[OUTPUTS["heldSignConfidence"]] = max(conf, 1e-3)
    state[[OUTPUTS["heldSignLeft"], OUTPUTS["heldSignTop"], OUTPUTS["heldSignRight"], OUTPUTS["heldSignBottom"]]] = \
      (x - r, y - r, x + r, y + r)
    if conf < SHOW_CONFIDENCE:
      return 0., state
    return kph / 3.6, state
