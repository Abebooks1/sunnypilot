"""
Camry fork: latest speed limit sign read by the road camera (param ForkSignReader). Display only.

Shown in the left column of the comma four driving screen, between the driver icon (top) and the steering wheel
(bottom), in place of the stock following distance indicator (car + three bars). The driver asked for that slot; the
following distance is on the car's own instrument cluster. With the reader off, or offroad, the stock indicator shows.

Drawn as a round sign (white, red ring, black number) like the signs in Kuwait, shown engaged or not. "--" in a dim
ring means the reader is running but hasn't read a sign yet this drive. Reads the reader's state file
(sunnypilot/fork/sign_reader) twice a second.

With ForkSignMapFallback on, the slot shows the map speed limit (the speed limit chime's source) until the camera reads
a sign, and again whenever the map limit changes after the last sign (display.SlotChooser). The ring is red when the
number was read from a road sign and orange when it comes from the map (the driver asked for that difference).

Slot (mici, 240 px tall): driver icon 60 px centred at y 36 (ends y 66), wheel 52 px ending 10 px above the bottom
(starts y 178). The sign is centred at y 122, the stock indicator's own centre, and at most 64 px across, so it fits the
72 px side panel and the 92 px column used when navigation is shown.
"""
import time

import raylib_nb as rl

from openpilot.common.constants import CV

from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.sunnypilot.fork.sign_reader.display import SlotChooser, load_state, map_limit_ms, sign_view, slot_geometry
from openpilot.system.ui.lib.application import gui_app, FontWeight
from openpilot.system.ui.lib.text_measure import measure_text_cached

RING_FRACTION = 0.11   # ring width / diameter
FONT_FRACTION = 0.47   # two digits
FONT_FRACTION_SMALL = 0.38   # three digits
REFRESH = 0.5          # s between state file reads
WHITE = rl.Color(255, 255, 255, 240)
RED = rl.Color(220, 30, 30, 255)      # number read from a road sign
ORANGE = rl.Color(255, 140, 0, 255)   # number from the map (fallback)
BLACK = rl.Color(0, 0, 0, 255)
DIM_RING = rl.Color(255, 255, 255, 110)
DIM_TEXT = rl.Color(255, 255, 255, 150)


class SignDisplay:
  def __init__(self):
    self._font = gui_app.font(FontWeight.BOLD)
    self._view = None
    self._last_read = -1e9
    self._chooser = SlotChooser()

  def update(self) -> None:
    if not (ui_state.fork_sign_reader and ui_state.started):
      self._view = None
      return
    now = rl.get_time()
    if now - self._last_read < REFRESH:
      return
    self._last_read = now
    mono = time.monotonic()  # CLOCK_MONOTONIC is shared by all processes
    view = sign_view(load_state(), mono, ui_state.is_metric)
    self._view = self._chooser.pick(view, self._map_value(), mono, ui_state.fork_sign_map_fallback)

  @staticmethod
  def _map_value() -> int:
    try:
      resolver = ui_state.sm["longitudinalPlanSP"].speedLimit.resolver
    except Exception:
      resolver = None
    try:
      live_map = ui_state.sm["liveMapDataSP"]
    except Exception:
      live_map = None
    limit = map_limit_ms(resolver, live_map)
    return int(round(limit * (CV.MS_TO_KPH if ui_state.is_metric else CV.MS_TO_MPH))) if limit > 0 else 0

  def showing(self) -> bool:
    """True while the sign takes the following distance indicator's place."""
    return self._view is not None and ui_state.started and ui_state.fork_sign_reader

  def render_slot(self, rect: rl.Rectangle, compact: bool = False) -> None:
    view = self._view
    if view is None:
      return
    cx, cy, diameter = slot_geometry(rect.x, rect.y, rect.width, compact)
    r = diameter / 2
    ring = diameter * RING_FRACTION
    center = rl.Vector2(cx, cy)
    if view.has_sign:
      rl.draw_circle_v(center, r, WHITE)
      rl.draw_ring(center, r - ring, r, 0, 360, 48, ORANGE if view.from_map else RED)
      text_color = BLACK
    else:
      rl.draw_ring(center, r - ring / 2, r, 0, 360, 48, DIM_RING)
      text_color = DIM_TEXT
    size_px = round(diameter * (FONT_FRACTION_SMALL if len(view.text) >= 3 else FONT_FRACTION))
    size = measure_text_cached(self._font, view.text, size_px)
    rl.draw_text_ex(self._font, view.text, rl.Vector2(cx - size.x / 2, cy - size.y / 2), size_px, 0, text_color)
