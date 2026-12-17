"""
Camry fork: red glow along the bottom of the driving screen while braking.

Shows when the driver presses the brake pedal, or when openpilot itself is
braking (longitudinal control active and asking for more than BRAKE_ACCEL
of deceleration). Display only; it changes nothing in how the car is driven.
Off unless the ForkBrakeGlow param is on.
"""
import raylib_nb as rl

from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import gui_app

BRAKE_ACCEL = -0.3   # m/s^2, comma braking threshold
GLOW_HEIGHT = 0.18   # fraction of the screen height
GLOW_ALPHA = 200     # strongest opacity at the bottom edge


def is_braking(car_state, car_control) -> bool:
  if car_state.brakePressed:
    return True
  return bool(car_control.longActive and car_control.actuators.accel < BRAKE_ACCEL)


class BrakeGlow:
  def __init__(self):
    self._alpha_filter = FirstOrderFilter(0, 0.15, 1 / gui_app.target_fps)

  def update(self) -> None:
    sm = ui_state.sm
    on = ui_state.fork_brake_glow and is_braking(sm['carState'], sm['carControl'])
    self._alpha_filter.update(1.0 if on else 0.0)

  def render(self, rect: rl.Rectangle) -> None:
    if self._alpha_filter.x < 0.01:
      return
    height = int(rect.height * GLOW_HEIGHT)
    y = int(rect.y + rect.height - height)
    solid = rl.Color(220, 20, 20, int(GLOW_ALPHA * self._alpha_filter.x))
    clear = rl.Color(220, 20, 20, 0)
    rl.draw_rectangle_gradient_v(int(rect.x), y, int(rect.width), height, clear, solid)
