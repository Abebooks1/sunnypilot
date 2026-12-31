"""
Camry fork: locks and unlocks the doors by itself, the way the driver sets it (params ForkDoor...).

The Gulf Camry's body computer has no such setting, so the comma sends the same two diagnostic commands that other
openpilot forks use on Toyotas (0x750 on bus 0, sub-address 0x40; credited there to AlexandreSato). The panda only lets
them through with ToyotaSafetyFlagsSP.DOOR_LOCKS, which card sets at the start of the drive, and nothing else:
  - lock while the wheels turn, or at a full stop between leaving Park and first driving over 5 km/h
  - unlock at a full stop only (opendbc safety/modes/toyota.h)

Defaults: lock once at 20 km/h, unlock in Park. The settings (door_settings.py) work at once, only turning the main switch
on waits for the next start:
  - lock by speed, by the shift out of Park, by whichever comes first, or not at all. It waits while a door is open.
  - lock again in the same trip: never, after a door was opened out of Park, or after every full stop. After the comma
    unlocked the doors itself at a stop it always locks again.
  - unlock on: Park, parking brake, driver's seat belt off, every full stop, a door opened (driver's or any)
Each command goes out once per reason, so the driver's own lock buttons win until the next one: the comma doesn't react
to the lock's own position, as this Camry isn't known to report it. A command that the panda refused goes out again, a
lock then only once the car rolls.
The comma starting in Park does nothing. Started or restarted out of Park it locks once, as it can't know it already did.
"""
from opendbc.car import Bus
from opendbc.car.can_definitions import CanData
from opendbc.car.common.conversions import Conversions as CV
from opendbc.car.toyota.values import ToyotaFlags
from opendbc.sunnypilot.car.toyota.values import ToyotaSafetyFlagsSP
from openpilot.sunnypilot.fork.door_settings import (BY_EITHER, BY_GEAR, BY_SPEED, DOOR_ANY, DOOR_DRIVER, RELOCK_NEVER,
                                                     RELOCK_STOP, DoorSettings)
from openpilot.sunnypilot.fork.park import _enum_name

DOOR_LOCKS = ToyotaSafetyFlagsSP.DOOR_LOCKS
ADDR, BUS = 0x750, 0
LOCK_CMD = b"\x40\x05\x30\x11\x00\x80\x00\x00"
UNLOCK_CMD = b"\x40\x05\x30\x11\x00\x40\x00\x00"

STOPPED_TIME = 0.2     # s of standstill before unlocking, so the panda has seen it too
UNLOCK_WINDOW = 3.0    # s after the reason to unlock in which the car has to come to rest
GEAR_TIME = 0.2        # s out of Park before the shift counts
PARK_TIME = 3.0        # s in Park before a lock at a full stop is tried: the panda has to have seen Park as well
ROLLING_SPEED = 0.5    # m/s, moving off
FRESH_SPEED = 1.0      # m/s, under the panda's 5 km/h: above it the car has left the parking spot
REFUSED = 192          # the panda sends a frame it refused back on bus + 192
ANSWER_TIME = 1.0      # s after a command in which that belongs to it
MAX_TRIES = 3          # more tries per trip or stop for a refused command
NO_GEAR = ("unknown",)
NOT_FORWARD = ("reverse", "neutral")


def wants_door_locks(brand: str, car_flags: int, op_long: bool, toggle_on: bool) -> bool:
  """card: whether to ask the panda to let the two door commands through."""
  return bool(brand == "toyota" and (car_flags & ToyotaFlags.TSS2) and not (car_flags & ToyotaFlags.SECOC) and op_long and toggle_on)


def driver_door_open(can_parsers) -> bool:
  """The front left door, the driver's in a left-hand drive car. carState only says whether any door is open."""
  cp = can_parsers.get(Bus.pt) if can_parsers else None
  # plain dict lookups: opendbc's parser adds a message on a missing [] lookup, which must not happen here
  if cp is None or not dict.__contains__(cp.vl, "BODY_CONTROL_STATE"):
    return False
  return bool(dict.__getitem__(cp.vl, "BODY_CONTROL_STATE").get("DOOR_OPEN_FL", 0.))


class DoorLocks:
  def __init__(self, brand: str, safety_param_sp: int, dt: float = 0.01):
    self.available = brand == "toyota" and bool(int(safety_param_sp) & DOOR_LOCKS)
    self.settings = DoorSettings(enabled=False)   # kept fresh by card's params thread
    self.dt = dt
    # locking
    self.lock_ready = True
    self.fresh = False                  # out of Park and not driven since: the panda also locks at a full stop
    self.gear_for = 0.                  # s the shift has counted, with every door closed
    self.park_for = 0.
    self.driven = False                 # driven off since Park
    # what the car is doing
    self.was_park: bool | None = None   # None until the first gear is known
    self.stopped_for = 0.
    self.stopped: bool | None = None    # at a full stop; None until the car has stood or rolled
    self.was_brake: bool | None = None
    self.was_unbelted: bool | None = None
    self.was_door: bool | None = None
    # unlocking
    self.unlock_left = 0.               # s left to come to rest after a reason to unlock, 0 when there is none
    self.unlock_wait = 0.               # s still to wait at rest
    self.unlocked_here = False          # already unlocked at this stop
    # the last command
    self.sent = b""
    self.sent_ago = 0.
    self.tries = 0
    self.pause = 0.                     # s before a refused lock goes out again

  def update(self, CS, driver_door: bool = False) -> list[CanData]:
    """The door command to send this step, if any. CS: carState."""
    if not self.available:
      return []
    speed = abs(CS.vEgo)
    if speed > FRESH_SPEED or not CS.canValid:
      self.fresh = False   # also while the gear is unknown
    if not CS.canValid:
      return []
    gear = _enum_name(CS.gearShifter)
    if gear in NO_GEAR:
      return []
    s = self.settings

    # what changed since the last step
    park = gear == "park"
    into_park = park and self.was_park is False
    out_of_park = not park and self.was_park is True
    self.was_park = park
    self.sent_ago += self.dt
    self.pause = max(self.pause - self.dt, 0.)
    rolling = not CS.standstill and speed >= ROLLING_SPEED
    self.stopped_for = self.stopped_for + self.dt if CS.standstill else 0.
    came_to_rest = moved_off = False
    if self.stopped_for >= STOPPED_TIME:
      came_to_rest = self.stopped is False
      self.stopped = True
    elif rolling:
      moved_off = self.stopped is True
      self.stopped = False
    brake_on = bool(CS.parkingBrake) and self.was_brake is False
    self.was_brake = bool(CS.parkingBrake)
    belt_off = bool(CS.seatbeltUnlatched) and self.was_unbelted is False
    self.was_unbelted = bool(CS.seatbeltUnlatched)
    door = {DOOR_DRIVER: bool(driver_door), DOOR_ANY: bool(CS.doorOpen)}.get(s.unlock_door)
    door_opened = door is True and self.was_door is False
    self.was_door = door

    if not s.enabled:
      # switched back on, it starts with the next reason: no late command
      self.unlock_left = 0.
    if out_of_park or moved_off:
      self.unlocked_here = False
      self.tries = 0
    if out_of_park or (not park and speed > FRESH_SPEED):
      self.unlock_left = 0.   # driving off

    # unlock
    if s.enabled:
      if ((into_park and s.unlock_park) or (brake_on and s.unlock_brake) or (belt_off and s.unlock_belt) or
          (came_to_rest and s.unlock_stop)) and not self.unlocked_here:
        self.unlock_wait = min(self.unlock_wait, s.unlock_wait) if self.unlock_left > 0. else s.unlock_wait
        self.unlock_left = UNLOCK_WINDOW
      if door_opened:   # no wait, and also after an earlier unlock: the doors may have been locked by hand since
        self.unlock_wait = 0.
        self.unlock_left = UNLOCK_WINDOW
    if self._unlock_now():
      self.unlocked_here = True
      self.lock_ready = True
      self.gear_for = 0.
      return self._send(UNLOCK_CMD)

    # lock
    if park:
      self.park_for += self.dt
      self.lock_ready = True
      self.fresh = self.park_for >= PARK_TIME
      self.driven = False
      self.gear_for = 0.
      return []
    self.park_for = 0.
    after_stop = moved_off and self.driven   # the first drive off after Park isn't a stop
    self.driven = self.driven or rolling
    if (CS.doorOpen and s.relock != RELOCK_NEVER) or (after_stop and s.relock == RELOCK_STOP):
      self.lock_ready = True
    if CS.doorOpen or not self.lock_ready or (s.drive_only and gear in NOT_FORWARD):
      self.gear_for = 0.
      return []
    self.gear_for += self.dt
    if s.enabled and self.pause <= 0. and self._lock_now(abs(CS.vEgoCluster), rolling):
      self.lock_ready = False
      self.fresh = False
      self.gear_for = 0.
      return self._send(LOCK_CMD)
    return []

  def see_refusals(self, can_list) -> None:
    """can_list: what the panda sent up this step, [(time, [(address, data, bus), ...]), ...]."""
    if not self.sent or self.sent_ago > ANSWER_TIME:
      return
    if not any(addr == ADDR and src == BUS + REFUSED and bytes(dat) == self.sent for _, frames in can_list for addr, dat, src in frames):
      return
    sent, self.sent = self.sent, b""
    if self.tries >= MAX_TRIES:
      return
    self.tries += 1
    if sent == LOCK_CMD:
      self.lock_ready = True
      self.pause = ANSWER_TIME
      self.fresh = False        # from here on only while rolling
    elif self.was_park or self.stopped:
      self.unlock_left = UNLOCK_WINDOW
      self.unlock_wait = ANSWER_TIME

  def _send(self, cmd: bytes) -> list[CanData]:
    self.sent = cmd
    self.sent_ago = 0.
    return [CanData(ADDR, cmd, BUS)]

  def _unlock_now(self) -> bool:
    if self.unlock_left <= 0.:
      return False
    if self.stopped_for < STOPPED_TIME:
      self.unlock_left -= self.dt
      return False
    if self.unlock_wait > 0.:
      self.unlock_wait -= self.dt
      return False
    self.unlock_left = 0.
    return True

  def _lock_now(self, cluster: float, rolling: bool) -> bool:
    s = self.settings
    if s.lock_by in (BY_SPEED, BY_EITHER) and cluster >= s.lock_speed * CV.KPH_TO_MS:
      return True
    return s.lock_by in (BY_GEAR, BY_EITHER) and self.gear_for >= max(s.lock_wait, GEAR_TIME) and (self.fresh or rolling)
