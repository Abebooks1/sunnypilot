"""
Camry fork settings page for the comma four screen.

Holds the device heat panel and the fork's own toggles. Every toggle here
is a plain param; turning one off returns that part to stock sunnypilot.
"""
import raylib_nb as rl

from openpilot.selfdrive.ui.mici.widgets.button import BigParamControl
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.sunnypilot.fork.thermal import heat_summary
from openpilot.system.ui.lib.application import FontWeight
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.label import UnifiedLabel
from openpilot.system.ui.widgets.scroller import NavScroller


def _heat_lines() -> tuple[str, str]:
  if not ui_state.sm.valid['deviceState']:
    return "no reading", ""
  s = heat_summary(ui_state.sm['deviceState'])
  return f"{s.max_c:.0f}°C {s.status}", f"cpu {s.cpu_c:.0f}  gpu {s.gpu_c:.0f}  memory {s.memory_c:.0f} °C"


class HeatInfo(Widget):
  """Live device temperatures, read from deviceState every frame."""
  def __init__(self):
    super().__init__()
    self.set_rect(rl.Rectangle(0, 0, 420, 180))
    header_color = rl.Color(255, 255, 255, int(255 * 0.9))
    sub_color = rl.Color(255, 255, 255, int(255 * 0.9 * 0.65))
    max_width = int(self._rect.width - 20)
    self._header = UnifiedLabel("device heat", 48, max_width=max_width, text_color=header_color, font_weight=FontWeight.DISPLAY)
    self._main = UnifiedLabel(lambda: _heat_lines()[0], 40, max_width=max_width, text_color=header_color,
                              font_weight=FontWeight.SEMI_BOLD)
    self._detail = UnifiedLabel(lambda: _heat_lines()[1], 28, max_width=max_width, text_color=sub_color,
                                font_weight=FontWeight.ROMAN)

  def _render(self, _):
    self._header.set_position(self._rect.x + 20, self._rect.y - 10)
    self._header.render()
    self._main.set_position(self._rect.x + 20, self._rect.y + 60)
    self._main.render()
    self._detail.set_position(self._rect.x + 20, self._rect.y + 120)
    self._detail.render()


class ForkLayoutMici(NavScroller):
  def __init__(self):
    super().__init__()
    self._toggles: list[BigParamControl] = [
      BigParamControl("temperature on driving screen", "ForkHeatDisplay",
                      description="Shows the comma's hottest temperature in the bottom-left corner while driving.\n"
                                  "White is normal, amber is warm, orange is hot, red is critical."),
    ]
    self._scroller.add_widgets([HeatInfo(), *self._toggles])

  def show_event(self):
    super().show_event()
    for toggle in self._toggles:
      toggle.refresh()
