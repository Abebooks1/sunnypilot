"""
Camry fork settings page for the comma four screen.

Holds the device heat panel and the fork's own toggles. Every toggle here
is a plain param; turning one off returns that part to stock sunnypilot.
"""
import raylib_nb as rl

from openpilot.selfdrive.ui.mici.widgets.button import BigParamControl, BigMultiParamToggle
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

    def toggle(text, param, description, offroad_only=False):
      control = BigParamControl(text, param, description=description)
      if offroad_only:
        # driving behaviour: only change while parked, so nothing switches mid-drive
        control.set_enabled(lambda: not ui_state.started)
      return control

    self._toggles: list[BigParamControl] = [
      toggle("staged driver monitoring", "ForkStagedDM",
             "Alerts at about 8, 12 and 15 s of not watching the road, with no hands-on-wheel fallback.\n" +
             "A steering press clears the alert. Applies from the next start.", offroad_only=True),
      toggle("top speed 180 km/h", "ForkHighCruise",
             "Raises the planning cap from 145 to 180 km/h. The model is untested above 145 km/h.", offroad_only=True),
      toggle("smart and classic cruise", "ForkCruiseModes",
             "No Autospeed. Starts in smart cruise, which slows for the car ahead.\n" +
             "Hold the distance button 1 s for classic cruise: steady speed, you handle traffic ahead.", offroad_only=True),
      toggle("red light stops", "ForkRedLightStops",
             "In smart cruise, still stop for red lights and stop signs when no car is ahead.", offroad_only=True),
      toggle("human-like following", "ForkHumanFollowing",
             "Follows a little closer when the car ahead pulls away or traffic is slow.", offroad_only=True),
      toggle("nudge-only lane keeping", "ForkNudgeLaneKeep",
             "With cruise off and MADS on, steer only when drifting close to a lane line, above 30 km/h.", offroad_only=True),
      toggle("speed limit chime", "ForkSpeedLimitChime", "Chime and show the new limit when the speed limit changes."),
      toggle("brake glow", "ForkBrakeGlow", "Red glow along the bottom of the screen while braking."),
      toggle("temperature on driving screen", "ForkHeatDisplay",
             "Shows the comma's hottest temperature in the bottom-left corner while driving.\n" +
             "White is normal, amber is warm, orange is hot, red is critical."),
      toggle("keep cabin video on device", "ForkCabinCamLocalOnly",
             "Driver camera video is never uploaded or sent as a clip, even when recorded."),
    ]
    self._accel_profile = BigMultiParamToggle("acceleration profile", "ForkAccelProfile", ["stock", "eco", "normal", "sport"],
                                              description="Caps how hard the car accelerates. Braking is not changed.")
    self._accel_profile.set_enabled(lambda: not ui_state.started)

    self._scroller.add_widgets([HeatInfo(), *self._toggles[:4], self._accel_profile, *self._toggles[4:]])

  def show_event(self):
    super().show_event()
    for control in self._toggles:
      control.refresh()
    self._accel_profile._load_value()
