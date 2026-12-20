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
  __slots__ = ("from_map", "has_sign", "seen", "text")

  def __init__(self, text: str, has_sign: bool, seen: float = 0., from_map: bool = False):
    self.text = text
    self.has_sign = has_sign
    self.seen = seen  # time.monotonic() the reader last read this sign (0: unknown); not part of equality
    self.from_map = from_map  # number from the map fallback: drawn with an orange ring, a road sign with a red one

  def __eq__(self, other):
    return isinstance(other, SignView) and (self.text, self.has_sign, self.from_map) == (other.text, other.has_sign, other.from_map)

  def __repr__(self):
    return f"SignView({self.text!r}, {self.has_sign}{', map' if self.from_map else ''})"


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
  return SignView(str(value), True, float(state.get("seen", 0) or 0))


def map_limit_ms(resolver, live_map=None) -> float:
  """The map speed limit (m/s, 0 = none). First longitudinalPlanSP.speedLimit.resolver: the same limit the speed limit
  chime uses, current if valid, else the last valid one. If the resolver has none (it drops map data whose GPS fix is
  a little old), mapd's own current limit from liveMapDataSP."""
  if resolver is not None:
    if getattr(resolver, "speedLimitValid", False) and resolver.speedLimit > 0:
      return float(resolver.speedLimit)
    if getattr(resolver, "speedLimitLastValid", False) and resolver.speedLimitLast > 0:
      return float(resolver.speedLimitLast)
  if live_map is not None and getattr(live_map, "speedLimitValid", False) and live_map.speedLimit > 0:
    return float(live_map.speedLimit)
  return 0.


class SlotChooser:
  """Camera sign or map limit for the slot (param ForkSignMapFallback).

  The camera sign shows once one is read. The map limit shows before the first sign of the drive, and again whenever
  the map limit changes after the camera last read a sign (a new road the camera hasn't read a sign on yet). Whichever
  is newer wins: the camera reading the same sign again counts as new. With the reader off or stale (view None)
  nothing is shown, as before. now: time.monotonic(), the clock the reader's "seen" times use.
  """

  def __init__(self):
    self._sign = ""
    self._map = 0
    self._sign_at = -1.
    self._map_at = -1.

  def pick(self, view: SignView | None, map_value: int, now: float, fallback: bool) -> SignView | None:
    if view is None:
      return None
    if not view.has_sign:
      self._sign, self._sign_at = "", -1.   # new drive or reader restarted: no camera sign yet
    elif view.seen > 0:
      self._sign, self._sign_at = view.text, view.seen
    elif view.text != self._sign:
      self._sign, self._sign_at = view.text, now
    if map_value != self._map:
      self._map = map_value
      self._map_at = now if map_value > 0 else -1.
    if not fallback or self._map <= 0:
      return view
    if not view.has_sign or self._map_at > self._sign_at:
      return SignView(str(self._map), True, from_map=True)
    return view
