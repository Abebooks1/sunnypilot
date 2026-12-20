"""
Camry fork: smart / classic cruise indicator in the bottom-left corner of the driving screen
(param ForkCruiseModeDisplay; replaced the device temperature figure). Display only.
What it shows comes from sunnypilot/fork/cruise_indicator.py.
"""
import raylib_nb as rl

from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.sunnypilot.fork.cruise_indicator import CLASSIC, SMART, indicator_from_sm
from openpilot.system.ui.lib.application import gui_app, FontWeight
from openpilot.system.ui.lib.text_measure import measure_text_cached

VALUE_SIZE = 44
CAPTION_SIZE = 24
MARGIN = 20
COLORS = {
  SMART: rl.Color(255, 255, 255, 235),
  CLASSIC: rl.Color(255, 190, 60, 255),
}
DIM_COLOR = rl.Color(255, 255, 255, 120)


class CruiseModeIndicator:
  def __init__(self):
    self._value_font = gui_app.font(FontWeight.BOLD)
    self._caption_font = gui_app.font(FontWeight.MEDIUM)
    self._indicator = None

  def update(self) -> None:
    if not ui_state.fork_cruise_mode_display:
      self._indicator = None
      return
    self._indicator = indicator_from_sm(ui_state.sm, ui_state.fork_cruise_modes)

  def render(self, rect: rl.Rectangle, x_offset: float = 0.) -> None:
    """x_offset moves the indicator right, clear of an icon already drawn in the corner."""
    ind = self._indicator
    if ind is None:
      return
    value = measure_text_cached(self._value_font, ind.value, VALUE_SIZE)
    caption = measure_text_cached(self._caption_font, ind.caption, CAPTION_SIZE)
    x = rect.x + MARGIN + x_offset
    value_pos = rl.Vector2(x, rect.y + rect.height - MARGIN - value.y)
    caption_pos = rl.Vector2(x, value_pos.y - caption.y)
    rl.draw_text_ex(self._caption_font, ind.caption, caption_pos, CAPTION_SIZE, 0, DIM_COLOR)
    rl.draw_text_ex(self._value_font, ind.value, value_pos, VALUE_SIZE, 0, COLORS.get(ind.kind, DIM_COLOR))
