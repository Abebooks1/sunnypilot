"""
Camry fork: latest speed limit sign read by the road camera, top-right of the driving screen (param ForkSignReader).
Display only. Shown engaged or not, while the car is on.

Layout (comma four driving screen): set speed top-left, cruise mode bottom-left, radar gap bottom-right, brake glow along
the bottom, confidence ball on the right edge (this sign stays 60 px in from it), blind spot icon right side from y 100.
Drawn as a round sign (white, red ring, black number) like the signs in Kuwait. "--" in a dim ring means the reader is
running but hasn't read a sign yet this drive. Reads the reader's state file (sunnypilot/fork/sign_reader) twice a second.
"""
import time

import raylib_nb as rl

from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.sunnypilot.fork.sign_reader.display import load_state, sign_view
from openpilot.system.ui.lib.application import gui_app, FontWeight
from openpilot.system.ui.lib.text_measure import measure_text_cached

DIAMETER = 84         # same size as FrogPilot's round sign on the comma four
RING = 10
RIGHT_MARGIN = 60       # clear of the confidence ball on the right edge
TOP = 12               # sign ends at y 96, above the blind spot icon (y 100) on the right
FONT_SIZE = 40
FONT_SIZE_SMALL = 34   # three digits
REFRESH = 0.5          # s between state file reads
WHITE = rl.Color(255, 255, 255, 240)
RED = rl.Color(220, 30, 30, 255)
BLACK = rl.Color(0, 0, 0, 255)
DIM_RING = rl.Color(255, 255, 255, 110)
DIM_FILL = rl.Color(0, 0, 0, 110)
DIM_TEXT = rl.Color(255, 255, 255, 150)


class SignDisplay:
  def __init__(self):
    self._font = gui_app.font(FontWeight.BOLD)
    self._view = None
    self._last_read = -1e9

  def update(self) -> None:
    if not (ui_state.fork_sign_reader and ui_state.started):
      self._view = None
      return
    now = rl.get_time()
    if now - self._last_read < REFRESH:
      return
    self._last_read = now
    self._view = sign_view(load_state(), time.monotonic(), ui_state.is_metric)  # CLOCK_MONOTONIC is shared by all processes

  def render(self, rect: rl.Rectangle) -> None:
    view = self._view
    if view is None:
      return
    r = DIAMETER / 2
    cx = rect.x + rect.width - RIGHT_MARGIN - r
    cy = rect.y + TOP + r
    center = rl.Vector2(cx, cy)
    if view.has_sign:
      rl.draw_circle_v(center, r, WHITE)
      rl.draw_ring(center, r - RING, r, 0, 360, 48, RED)
      text_color = BLACK
    else:
      rl.draw_circle_v(center, r, DIM_FILL)
      rl.draw_ring(center, r - RING / 2, r, 0, 360, 48, DIM_RING)
      text_color = DIM_TEXT
    size_px = FONT_SIZE_SMALL if len(view.text) >= 3 else FONT_SIZE
    size = measure_text_cached(self._font, view.text, size_px)
    rl.draw_text_ex(self._font, view.text, rl.Vector2(cx - size.x / 2, cy - size.y / 2), size_px, 0, text_color)
