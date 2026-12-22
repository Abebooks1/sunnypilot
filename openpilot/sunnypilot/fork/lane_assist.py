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
    assist button turns it on or off with main off too, and it is on by default: it comes on by itself, silently,
    when the car moves forward with nothing blocking it, and again at once after anything other than the lane
    button turned it off (see AutoArm).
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


REARM_DELAY = 0.0             # s after lane keeping went off by itself before it comes back on: at once (user, 22 Dec)
REARM_WINDOW, MAX_ARMS = 60.0, 3   # at most this many automatic turn-ons per window (a fault that keeps recurring)


class AutoArm:
  """Keeps lane keeping on by default, like the car's own lane departure assist.

  It turns on by itself (silently) when the car moves forward with nothing blocking it, and again as soon as nothing
  blocks it after anything other than the driver turned it off (a fault, a hiccup). Only the lane assist button decides off: pressed
  while on, it stays off until pressed again (or cruise main is switched on, which turns MADS on as stock)."""
  def __init__(self, dt: float = 0.01, rearm: bool = True):
    self.dt = dt
    self.rearm = rearm      # False: only the first turn-on of the drive (MADS set to disengage on the brake)
    self.user_off = False
    self.t = 0.
    self.off_time = 0.
    self.arms: list[float] = []

  @property
  def done(self) -> bool:
    return bool(self.arms) and not self.rearm

  def update(self, mads_enabled: bool, lkas_pressed: bool, forward_gear: bool, v_ego: float, blocked: bool) -> bool:
    self.t += self.dt
    if lkas_pressed:
      self.user_off = mads_enabled   # pressed while on: the driver turned it off; while off: MADS turns it on
      self.off_time = 0.
      return False
    if mads_enabled:
      self.user_off = False
      self.off_time = 0.
      return False
    self.off_time += self.dt
    if self.user_off or self.done:
      return False
    if self.arms and self.off_time < REARM_DELAY:
      return False
    self.arms = [a for a in self.arms if self.t - a < REARM_WINDOW]
    if len(self.arms) >= MAX_ARMS:
      return False
    if forward_gear and v_ego > AUTO_ARM_SPEED and not blocked:
      self.arms.append(self.t)
      self.off_time = 0.
      return True
    return False
