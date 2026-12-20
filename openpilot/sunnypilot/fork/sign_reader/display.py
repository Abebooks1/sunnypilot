"""
Camry fork sign reader: what the driving screen should show, from the reader's state file (reader.py).

Kept apart from the drawing code so it can be tested without a screen.
"""
import json

from openpilot.sunnypilot.fork.sign_reader.reader_paths import STATE_PATH

STALE_TIME = 10.0  # s with no heartbeat from the reader before the sign is hidden

# left column slot on the comma four driving screen (see selfdrive/ui/sunnypilot/mici/onroad/sign_display.py)
CENTER_Y = 122     # the stock following distance indicator's centre
MAX_DIAMETER = 64
SIDE_MARGIN = 4
# with the car-ahead speed below it (sunnypilot/fork/radar_gap.py, ForkLeadSpeed) the sign moves up and shrinks a little
COMPACT_CENTER_Y = 100
COMPACT_MAX_DIAMETER = 56


def slot_geometry(rect_x: float, rect_y: float, rect_w: float, compact: bool = False) -> tuple[float, float, float]:
  """(centre x, centre y, diameter) of the sign inside the left column rect. compact: the car-ahead speed sits below."""
  diameter = min(COMPACT_MAX_DIAMETER if compact else MAX_DIAMETER, rect_w - 2 * SIDE_MARGIN)
  return rect_x + rect_w / 2, rect_y + (COMPACT_CENTER_Y if compact else CENTER_Y), diameter


class SignView:
  __slots__ = ("has_sign", "text")

  def __init__(self, text: str, has_sign: bool):
    self.text = text
    self.has_sign = has_sign

  def __eq__(self, other):
    return isinstance(other, SignView) and (self.text, self.has_sign) == (other.text, other.has_sign)

  def __repr__(self):
    return f"SignView({self.text!r}, {self.has_sign})"


def load_state(path: str = STATE_PATH) -> dict | None:
  try:
    with open(path) as f:
      return json.load(f)
  except (OSError, ValueError):
    return None


def sign_view(state: dict | None, now: float, metric: bool) -> SignView | None:
  """None: draw nothing (reader off). has_sign False: no sign read yet this drive ("--"), or "!" when the reader is
  stuck on an error (see /data/media/0/fork_sign_reader/status.txt)."""
  if not state:
    return None
  if now - float(state.get("updated", 0)) > STALE_TIME:
    return None
  if not state.get("running"):
    # reader is up but stopped on an error: "!" so it's plain it isn't working (details in status.txt)
    return SignView("!", False) if state.get("error") else None
  value = int(state.get("kph" if metric else "mph") or 0)
  if value <= 0:
    return SignView("--", False)
  return SignView(str(value), True)
