"""
Camry fork: speed of the car ahead from the car's own radar, in the left column of the driving screen
(param ForkLeadSpeed), below the time gap (or the following distance bars) and above the steering wheel, captioned "lead", in the
screen's own unit (km/h or mph). Display only.

Only a radar-measured lead counts (sunnypilot/fork/radar_gap.py): radard gives the radar track's relative speed plus
ours, a true road speed. It is shown on the dash's scale (sunnypilot/fork/dash_speed.py: the dash's own speed signal
over true speed, else the comma screen's vEgoCluster / vEgo), so a car followed at a steady gap reads like our own dash.
With no radar lead it reads "--", never a camera estimate. With the time gap off, the stock following distance indicator
(car + bars) shows above it, drawn smaller and higher to make room (radar_gap.BARS_COMPACT_*).
"""
import raylib_nb as rl

from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.sunnypilot.fork.dash_speed import display_scale
from openpilot.sunnypilot.fork.radar_gap import LEAD_CAPTION_Y, LEAD_VALUE_Y, format_lead_speed, radar_lead_speed
from openpilot.system.ui.lib.application import gui_app, FontWeight
from openpilot.system.ui.lib.text_measure import measure_text_cached

VALUE_SIZE = 26
CAPTION_SIZE = 15
REFRESH = 0.2       # s between figure updates, so the digits stay readable
VALUE_COLOR = rl.Color(255, 255, 255, 235)
DIM_COLOR = rl.Color(255, 255, 255, 120)


class LeadSpeed:
  def __init__(self):
    self._value_font = gui_app.font(FontWeight.BOLD)
    self._caption_font = gui_app.font(FontWeight.MEDIUM)
    self._text = ""
    self._has_radar = False
    self._last_update = -1e9

  def showing(self) -> bool:
    return bool(ui_state.started and ui_state.fork_lead_speed)

  def update(self) -> None:
    if not self.showing():
      self._text = ""
      return
    now = rl.get_time()
    if now - self._last_update < REFRESH and self._text:
      return
    self._last_update = now
    sm = ui_state.sm
    v = None
    if sm.valid['radarState']:
      car_state_sp = sm['carStateSP'] if sm.valid['carStateSP'] else None
      scale = display_scale(car_state_sp, sm['carState'])
      v = radar_lead_speed(sm['radarState'], scale)
    self._has_radar = v is not None
    self._text = format_lead_speed(v, ui_state.is_metric)

  def render_slot(self, rect: rl.Rectangle) -> None:
    if not self._text:
      return
    # "lead" above the figure; the figure is in the screen's own unit (km/h or mph, as the set speed)
    cx = rect.x + rect.width / 2
    self._draw_centered(self._caption_font, "lead", CAPTION_SIZE, cx, rect.y + LEAD_CAPTION_Y, rect.width, DIM_COLOR)
    self._draw_centered(self._value_font, self._text, VALUE_SIZE, cx, rect.y + LEAD_VALUE_Y, rect.width,
                        VALUE_COLOR if self._has_radar else DIM_COLOR)

  @staticmethod
  def _draw_centered(font, text: str, size: int, cx: float, y: float, width: float, color) -> None:
    m = measure_text_cached(font, text, size)
    if m.x > width - 4:  # never spill out of the column
      size = max(10, int(size * (width - 4) / m.x))
      m = measure_text_cached(font, text, size)
    rl.draw_text_ex(font, text, rl.Vector2(cx - m.x / 2, y), size, 0, color)
