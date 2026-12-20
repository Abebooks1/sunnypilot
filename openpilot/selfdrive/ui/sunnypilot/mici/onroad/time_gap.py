"""
Camry fork: time gap to the car ahead from the car's own radar, in the left column of the driving screen
(param ForkTimeGap), in place of the stock following distance bars (the Camry's cluster already shows those), above the
car-ahead speed, captioned "time gap", e.g. "1.8 s". Display only.

Seconds = radar distance / own speed (sunnypilot/fork/radar_gap.py radar_time_gap). Only a radar-measured lead counts;
with no radar lead, or below about 4 km/h, it reads "--", never a camera estimate.
"""
import raylib_nb as rl

from openpilot.selfdrive.ui.sunnypilot.mici.onroad.lead_speed import CAPTION_SIZE, DIM_COLOR, REFRESH, VALUE_COLOR, VALUE_SIZE, LeadSpeed
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.sunnypilot.fork.radar_gap import TIME_GAP_CAPTION_Y, TIME_GAP_VALUE_Y, format_time_gap, radar_time_gap
from openpilot.system.ui.lib.application import gui_app, FontWeight


class TimeGap:
  def __init__(self):
    self._value_font = gui_app.font(FontWeight.BOLD)
    self._caption_font = gui_app.font(FontWeight.MEDIUM)
    self._text = ""
    self._has_gap = False
    self._last_update = -1e9

  def showing(self) -> bool:
    return bool(ui_state.started and ui_state.fork_time_gap)

  def update(self) -> None:
    if not self.showing():
      self._text = ""
      return
    now = rl.get_time()
    if now - self._last_update < REFRESH and self._text:
      return
    self._last_update = now
    sm = ui_state.sm
    t = radar_time_gap(sm['radarState'], float(sm['carState'].vEgo)) if sm.valid['radarState'] else None
    self._has_gap = t is not None
    self._text = format_time_gap(t)

  def render_slot(self, rect: rl.Rectangle) -> None:
    if not self._text:
      return
    cx = rect.x + rect.width / 2
    LeadSpeed._draw_centered(self._caption_font, "time gap", CAPTION_SIZE, cx, rect.y + TIME_GAP_CAPTION_Y, rect.width, DIM_COLOR)
    LeadSpeed._draw_centered(self._value_font, self._text, VALUE_SIZE, cx, rect.y + TIME_GAP_VALUE_Y, rect.width,
                             VALUE_COLOR if self._has_gap else DIM_COLOR)
