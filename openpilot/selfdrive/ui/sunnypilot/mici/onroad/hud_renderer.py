"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import raylib_nb as rl

from openpilot.selfdrive.ui.mici.onroad.hud_renderer import HudRenderer
from openpilot.selfdrive.ui.sunnypilot.onroad.blind_spot_indicators import BlindSpotIndicators
from openpilot.selfdrive.ui.sunnypilot.mici.onroad.brake_glow import BrakeGlow
from openpilot.selfdrive.ui.sunnypilot.mici.onroad.cruise_mode_indicator import CruiseModeIndicator
from openpilot.selfdrive.ui.sunnypilot.mici.onroad.cruise_mode_label import CruiseModeLabel
from openpilot.selfdrive.ui.sunnypilot.mici.onroad.radar_distance import RadarDistance
from openpilot.selfdrive.ui.sunnypilot.mici.onroad.sign_display import SignDisplay
from openpilot.selfdrive.ui.ui_state import ui_state, ChestnutState

# states in which the stock HUD draws the chestnut icon bottom-left (see mici HudRenderer._draw_model_source)
CHESTNUT_ICON_STATES = (ChestnutState.LOADING, ChestnutState.UNCOMPILED, ChestnutState.FAILED, ChestnutState.ACTIVE)


class HudRendererSP(HudRenderer):
  def __init__(self):
    super().__init__()
    self.blind_spot_indicators = BlindSpotIndicators()
    self.brake_glow = BrakeGlow()  # Camry fork
    self.cruise_mode_indicator = CruiseModeIndicator()  # Camry fork
    self.cruise_mode_label = CruiseModeLabel()  # Camry fork
    self.radar_distance = RadarDistance()  # Camry fork
    self.sign_display = SignDisplay()  # Camry fork (sign-reader branch)
    self._sp_engaged: bool = False

  def _update_state(self) -> None:
    super()._update_state()
    self.blind_spot_indicators.update()
    self.brake_glow.update()
    self.cruise_mode_indicator.update()
    self.cruise_mode_label.update()
    self.radar_distance.update()
    self.sign_display.update()

    sp_engaged = ui_state.engaged
    if sp_engaged != self._sp_engaged:
      self._chestnut_fade_time = rl.get_time() if sp_engaged else 0
    self._sp_engaged = sp_engaged

  def _render(self, rect: rl.Rectangle) -> None:
    self.brake_glow.render(rect)
    super()._render(rect)
    self.blind_spot_indicators.render(rect)
    self.cruise_mode_indicator.render(rect, self._corner_offset())
    self.cruise_mode_label.render(rect)
    self.radar_distance.render(rect)
    self.sign_display.render(rect)

  def _corner_offset(self) -> float:
    # Camry fork: the model icon (chestnut) also sits in the bottom-left corner while it shows; keep the indicator beside it
    icon = self._chestnut_icon
    if icon is None or self._chestnut_alpha_filter.x < 1e-2 or ui_state.chestnut_state not in CHESTNUT_ICON_STATES:
      return 0.
    return float(icon.width + 14)
