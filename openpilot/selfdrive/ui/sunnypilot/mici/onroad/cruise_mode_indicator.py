"""
Camry fork: smart / classic cruise indicator in the bottom-left corner of the driving screen
(param ForkCruiseModeDisplay; replaced the device temperature figure). Display only.
What it shows comes from sunnypilot/fork/cruise_indicator.py.
"""
import raylib_nb as rl

from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.sunnypilot.fork.cruise_indicator import CLASSIC, SMART, CueTracker, gap_button_down, indicator_from_sm
from openpilot.system.ui.lib.application import gui_app, FontWeight
from openpilot.system.ui.lib.text_measure import measure_text_cached

VALUE_SIZE = 34      # was 44; made a little smaller on request (20 Dec 2026)
CAPTION_SIZE = 19    # was 24
MARGIN = 20
COLORS = {
  SMART: rl.Color(255, 255, 255, 235),
  CLASSIC: rl.Color(255, 190, 60, 255),
}
DIM_COLOR = rl.Color(255, 255, 255, 120)
HIGHLIGHT_BG = {
  SMART: rl.Color(255, 255, 255, 70),
  CLASSIC: rl.Color(255, 190, 60, 90),
}
BAR_HEIGHT = 5
BAR_BG = rl.Color(255, 255, 255, 60)
BAR_FILL = rl.Color(255, 255, 255, 220)
PAD = 8


class CruiseModeIndicator:
  def __init__(self):
    self._value_font = gui_app.font(FontWeight.BOLD)
    self._caption_font = gui_app.font(FontWeight.MEDIUM)
    self._indicator = None
    self._cues = CueTracker()
    self._hold_progress: float | None = None
    self._highlight = False

  def update(self) -> None:
    if not ui_state.fork_cruise_mode_display:
      self._indicator = None
      return
    self._indicator = indicator_from_sm(ui_state.sm, ui_state.fork_cruise_modes)
    self._hold_progress, self._highlight = self._cues.update(self._indicator, gap_button_down(ui_state.sm), rl.get_time())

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
    if self._highlight and ind.kind in HIGHLIGHT_BG:
      # the mode just switched: a short highlight behind the indicator
      box_w = max(value.x, caption.x) + 2 * PAD
      box = rl.Rectangle(x - PAD, caption_pos.y - PAD, box_w, caption.y + value.y + 2 * PAD)
      rl.draw_rectangle_rounded(box, 0.3, 10, HIGHLIGHT_BG[ind.kind])
    if self._hold_progress is not None:
      # distance button held: fills over the hold time, so it shows whether the car reports the hold
      bar_w = max(value.x, caption.x)
      bar_y = caption_pos.y - BAR_HEIGHT - 6
      rl.draw_rectangle_rounded(rl.Rectangle(x, bar_y, bar_w, BAR_HEIGHT), 1.0, 6, BAR_BG)
      rl.draw_rectangle_rounded(rl.Rectangle(x, bar_y, bar_w * self._hold_progress, BAR_HEIGHT), 1.0, 6, BAR_FILL)
    rl.draw_text_ex(self._caption_font, ind.caption, caption_pos, CAPTION_SIZE, 0, DIM_COLOR)
    rl.draw_text_ex(self._value_font, ind.value, value_pos, VALUE_SIZE, 0, COLORS.get(ind.kind, DIM_COLOR))
