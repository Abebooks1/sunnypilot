"""
Camry fork: OEM-style lane departure assist with the cruise main button off (param ForkNudgeLaneKeep).

Stock sunnypilot on a Toyota only lets MADS lane keeping run while the cruise main button is on: MADS turns off
when main goes off, and the panda (opendbc safety/sunnypilot/mads.h) ends lateral control on the main falling edge
and only starts it on a main rising edge. So the nudge-only lane keeping (nudge_lane_keep.py) could never steer.

With ForkNudgeLaneKeep on (and MADS on, Toyota TSS2), card sets ToyotaSafetyFlagsSP.LANE_ASSIST_MAIN_OFF in
CarParamsSP.safetyParam. Then:
  - the panda keeps lateral control when main goes off and also starts it when openpilot turns MADS on
    (heartbeat rising edge). Its torque and rate limits are the same as before.
  - MADS stays on when main goes off (main off = nudges, main on = full centring), the steering wheel's lane
    assist button turns it on or off with main off too, and it comes on by itself, silently, once per drive the
    first time the car moves forward with nothing blocking it (unless the lane button was pressed before that).
"""
from opendbc.car.toyota.values import ToyotaFlags
from opendbc.sunnypilot.car.toyota.values import ToyotaSafetyFlagsSP

LANE_ASSIST_MAIN_OFF = ToyotaSafetyFlagsSP.LANE_ASSIST_MAIN_OFF
AUTO_ARM_SPEED = 1.0  # m/s, moving forward


def wants_lane_assist_main_off(brand: str, car_flags: int, mads_on: bool, nudge_on: bool) -> bool:
  """card: whether to ask the panda for lane keeping with the cruise main button off."""
  return bool(brand == "toyota" and (car_flags & ToyotaFlags.TSS2) and mads_on and nudge_on)


def lane_assist_main_off(brand: str, safety_param_sp: int) -> bool:
  """MADS: the panda was told to allow lane keeping with the cruise main button off."""
  return bool(brand == "toyota" and (int(safety_param_sp) & LANE_ASSIST_MAIN_OFF))


class AutoArm:
  """Turns lane keeping on once per drive, like the car's own lane departure assist that is on by default."""
  def __init__(self):
    self.done = False

  def update(self, mads_enabled: bool, lkas_pressed: bool, forward_gear: bool, v_ego: float, blocked: bool) -> bool:
    if self.done:
      return False
    if mads_enabled or lkas_pressed:
      self.done = True  # already on, or the driver chose with the lane button: leave it to them
      return False
    if forward_gear and v_ego > AUTO_ARM_SPEED and not blocked:
      self.done = True
      return True
    return False
