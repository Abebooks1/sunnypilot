"""
Camry fork: amber "CLASSIC CRUISE" label at the top of the driving screen
while classic (steady-speed) cruise is on, so it is always clear that the
car will not slow for traffic ahead. Display only; nothing shows in smart
cruise. The mode itself lives in selfdrived (see sunnypilot/fork/cruise_modes.py).
"""
import raylib_nb as rl

from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import gui_app, FontWeight
from openpilot.system.ui.lib.text_measure import measure_text_cached

TEXT = "CLASSIC CRUISE"
FONT_SIZE = 36
TOP = 16
PAD_X, PAD_Y = 18, 6
TEXT_COLOR = rl.Color(255, 190, 60, 255)
BG_COLOR = rl.Color(0, 0, 0, 150)


def classic_cruise_on(sm) -> bool:
  try:
    return bool(sm.valid['selfdriveStateSP'] and sm['selfdriveStateSP'].forkClassicCruise)
  except (KeyError, AttributeError):
    return False


class CruiseModeLabel:
  def __init__(self):
    self._font = gui_app.font(FontWeight.BOLD)
    self._visible = False

  def update(self) -> None:
    self._visible = classic_cruise_on(ui_state.sm)

  def render(self, rect: rl.Rectangle) -> None:
    if not self._visible:
      return
    size = measure_text_cached(self._font, TEXT, FONT_SIZE)
    box = rl.Rectangle(rect.x + (rect.width - size.x) / 2 - PAD_X, rect.y + TOP, size.x + 2 * PAD_X, size.y + 2 * PAD_Y)
    rl.draw_rectangle_rounded(box, 0.5, 10, BG_COLOR)
    rl.draw_text_ex(self._font, TEXT, rl.Vector2(box.x + PAD_X, box.y + PAD_Y), FONT_SIZE, 0, TEXT_COLOR)
