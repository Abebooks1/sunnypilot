"""
Camry fork: distance to the car ahead as the car's own radar measures it, in the bottom-right corner
of the driving screen (param ForkRadarDistance). Display only.

The figure comes from sunnypilot/fork/radar_gap.py, which only takes radarState.leadOne while it is a radar
track. A camera-only lead is never shown; the corner then reads "--" so it's clear there is no radar figure.
"""
import raylib_nb as rl

from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.sunnypilot.fork.radar_gap import format_gap, radar_gap
from openpilot.system.ui.lib.application import gui_app, FontWeight
from openpilot.system.ui.lib.text_measure import measure_text_cached

VALUE_SIZE = 44
CAPTION_SIZE = 24
CAPTION = "radar gap"
RIGHT_MARGIN = 60     # clear of the confidence ball on the right edge
BOTTOM_MARGIN = 20
REFRESH = 0.2         # s between figure updates, so the last digit stays readable
VALUE_COLOR = rl.Color(255, 255, 255, 230)
DIM_COLOR = rl.Color(255, 255, 255, 120)


class RadarDistance:
  def __init__(self):
    self._value_font = gui_app.font(FontWeight.SEMI_BOLD)
    self._caption_font = gui_app.font(FontWeight.MEDIUM)
    self._text = ""
    self._has_radar = False
    self._last_update = -1e9

  def update(self) -> None:
    if not ui_state.fork_radar_distance:
      self._text = ""
      return
    now = rl.get_time()
    if now - self._last_update < REFRESH and self._text:
      return
    self._last_update = now
    d = radar_gap(ui_state.sm['radarState']) if ui_state.sm.valid['radarState'] else None
    self._has_radar = d is not None
    self._text = format_gap(d)

  def render(self, rect: rl.Rectangle) -> None:
    if not self._text:
      return
    right = rect.x + rect.width - RIGHT_MARGIN
    value = measure_text_cached(self._value_font, self._text, VALUE_SIZE)
    caption = measure_text_cached(self._caption_font, CAPTION, CAPTION_SIZE)
    value_pos = rl.Vector2(right - value.x, rect.y + rect.height - BOTTOM_MARGIN - value.y)
    caption_pos = rl.Vector2(right - caption.x, value_pos.y - caption.y)
    rl.draw_text_ex(self._caption_font, CAPTION, caption_pos, CAPTION_SIZE, 0, DIM_COLOR)
    rl.draw_text_ex(self._value_font, self._text, value_pos, VALUE_SIZE, 0, VALUE_COLOR if self._has_radar else DIM_COLOR)
