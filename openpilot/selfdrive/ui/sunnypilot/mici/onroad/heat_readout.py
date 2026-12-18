"""
Camry fork: small device temperature figure in the bottom-left corner of
the driving screen, coloured by how hot the comma is. Display only.
Off unless the ForkHeatDisplay param is on.
"""
import raylib_nb as rl

from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.sunnypilot.fork.thermal import heat_summary
from openpilot.system.ui.lib.application import gui_app, FontWeight
from openpilot.system.ui.lib.text_measure import measure_text_cached

FONT_SIZE = 36
MARGIN = 20
LEVEL_COLORS = (
  rl.Color(255, 255, 255, 190),  # normal
  rl.Color(255, 190, 60, 230),   # warm
  rl.Color(255, 120, 40, 240),   # hot
  rl.Color(255, 50, 50, 255),    # critical
)


class HeatReadout:
  def __init__(self):
    self._font = gui_app.font(FontWeight.SEMI_BOLD)
    self._text = ""
    self._level = 0

  def update(self) -> None:
    if not ui_state.fork_heat_display or not ui_state.sm.valid['deviceState']:
      self._text = ""
      return
    summary = heat_summary(ui_state.sm['deviceState'])
    self._text = f"{summary.max_c:.0f}°C"
    self._level = summary.level

  def render(self, rect: rl.Rectangle, x_offset: float = 0.) -> None:
    """x_offset moves the figure right, clear of an icon already drawn in the corner."""
    if not self._text:
      return
    size = measure_text_cached(self._font, self._text, FONT_SIZE)
    pos = rl.Vector2(rect.x + MARGIN + x_offset, rect.y + rect.height - MARGIN - size.y)
    rl.draw_text_ex(self._font, self._text, pos, FONT_SIZE, 0, LEVEL_COLORS[self._level])
