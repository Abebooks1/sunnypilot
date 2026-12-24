"""
Camry fork: red glow along the bottom of the driving screen while braking.

Shows when the driver presses the brake pedal, when the car itself reports
that cruise is applying the brakes (Toyota ACC_BRAKING / BRAKE_LIGHTS_ACC, read
in card into carStateSP.forkAccBraking, see sunnypilot/fork/brake_report.py), or
while the car's own auto hold keeps it stopped (Toyota BRAKE_HOLD_ACTIVE; auto hold
merely switched on is a separate bit, BRAKE_HOLD_ENABLED, and doesn't count).
Rolling with no brakes applied shouldn't light it. Display only; it changes nothing in
how the car is driven. Off unless the ForkBrakeGlow param is on.
"""
import raylib_nb as rl

from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import gui_app

GLOW_HEIGHT = 0.18   # fraction of the screen height
GLOW_ALPHA = 200     # strongest opacity at the bottom edge


def is_braking(car_state, car_state_sp) -> bool:
  return bool(car_state.brakePressed or car_state.brakeHoldActive or car_state_sp.forkAccBraking)


class BrakeGlow:
  def __init__(self):
    self._alpha_filter = FirstOrderFilter(0, 0.15, 1 / gui_app.target_fps)

  def update(self) -> None:
    sm = ui_state.sm
    on = ui_state.fork_brake_glow and is_braking(sm['carState'], sm['carStateSP'])
    self._alpha_filter.update(1.0 if on else 0.0)

  def render(self, rect: rl.Rectangle) -> None:
    if self._alpha_filter.x < 0.01:
      return
    height = int(rect.height * GLOW_HEIGHT)
    y = int(rect.y + rect.height - height)
    solid = rl.Color(220, 20, 20, int(GLOW_ALPHA * self._alpha_filter.x))
    clear = rl.Color(220, 20, 20, 0)
    rl.draw_rectangle_gradient_v(int(rect.x), y, int(rect.width), height, clear, solid)
