"""
Camry fork: locks the doors once the car reaches 20 km/h and unlocks them when it's put in Park (param ForkDoorLocks).

The Gulf Camry's body computer has no such setting, so the comma sends the same two diagnostic commands that other
openpilot forks use on Toyotas (0x750 on bus 0, sub-address 0x40; credited there to AlexandreSato). The panda only lets
them through with ToyotaSafetyFlagsSP.DOOR_LOCKS, which card sets at the start of the drive: lock only while the wheels
turn, unlock only at standstill, nothing else (opendbc safety/modes/toyota.h).

Each command goes out once, and the driver's own lock buttons always win:
  - lock: once per trip at 20 km/h. Unlocking by hand after that is left alone. It's ready again after Park, or after a
    door was opened with the car out of Park (someone got out at a stop). It waits while any door is open.
  - unlock: once per shift into Park. Locking by hand after that is left alone.
  - comma starts or restarts in Park: nothing. Out of Park: it locks once at 20 km/h, as it can't know it already did.
"""
from opendbc.car.can_definitions import CanData
from opendbc.car.common.conversions import Conversions as CV
from opendbc.car.toyota.values import ToyotaFlags
from opendbc.sunnypilot.car.toyota.values import ToyotaSafetyFlagsSP
from openpilot.sunnypilot.fork.park import _enum_name

DOOR_LOCKS = ToyotaSafetyFlagsSP.DOOR_LOCKS
ADDR, BUS = 0x750, 0
LOCK_CMD = b"\x40\x05\x30\x11\x00\x80\x00\x00"
UNLOCK_CMD = b"\x40\x05\x30\x11\x00\x40\x00\x00"

LOCK_SPEED = 20 * CV.KPH_TO_MS
STOPPED_TIME = 0.2     # s of standstill in Park before unlocking, so the panda has seen it too
UNLOCK_WINDOW = 3.0    # s after the shift into Park in which the car has to come to rest
NO_GEAR = ("unknown",)


def wants_door_locks(brand: str, car_flags: int, op_long: bool, toggle_on: bool) -> bool:
  """card: whether to ask the panda to let the two door commands through."""
  return bool(brand == "toyota" and (car_flags & ToyotaFlags.TSS2) and not (car_flags & ToyotaFlags.SECOC) and op_long and toggle_on)


class DoorLocks:
  def __init__(self, brand: str, safety_param_sp: int, dt: float = 0.01):
    self.available = brand == "toyota" and bool(int(safety_param_sp) & DOOR_LOCKS)
    self.enabled = False       # the toggle, kept fresh by card's params thread
    self.dt = dt
    self.lock_ready = True
    self.was_park: bool | None = None   # None until the first gear is known
    self.unlock_left = 0.      # s left to unlock after a shift into Park
    self.stopped_for = 0.

  def update(self, CS) -> list[CanData]:
    """The door command to send this step, if any. CS: carState."""
    if not self.available or not CS.canValid:
      return []

    self.stopped_for = self.stopped_for + self.dt if CS.standstill else 0.
    self.unlock_left = max(self.unlock_left - self.dt, 0.)

    gear = _enum_name(CS.gearShifter)
    if gear in NO_GEAR:
      return []
    park = gear == "park"
    if park and self.was_park is False:
      self.unlock_left = UNLOCK_WINDOW
    self.was_park = park

    if park:
      self.lock_ready = True
      if self.unlock_left > 0. and self.stopped_for >= STOPPED_TIME:
        self.unlock_left = 0.
        return self._send(UNLOCK_CMD)
      return []

    self.unlock_left = 0.
    if CS.doorOpen:
      self.lock_ready = True
    elif self.lock_ready and self.enabled and CS.vEgoCluster >= LOCK_SPEED:
      self.lock_ready = False
      return self._send(LOCK_CMD)
    return []

  def _send(self, dat: bytes) -> list[CanData]:
    return [CanData(ADDR, dat, BUS)] if self.enabled else []
