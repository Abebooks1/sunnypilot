"""
Camry fork: the choices of the automatic door locks (params ForkDoor...), used by door_locks.py, camry-settings.txt, and
the camry fork page. Kept apart so that reading them needs nothing of the car.
"""
from dataclasses import dataclass

# choices, stored as the index
LOCK_BY = ("off", "speed", "gear", "either")
LOCK_GEARS = ("any gear", "drive only")
RELOCK = ("never", "after a door", "after a stop")
UNLOCK_DOOR = ("off", "driver", "any")
BY_OFF, BY_SPEED, BY_GEAR, BY_EITHER = range(4)
RELOCK_NEVER, RELOCK_DOOR, RELOCK_STOP = range(3)
DOOR_OFF, DOOR_DRIVER, DOOR_ANY = range(3)
LOCK_SPEED_MIN, LOCK_SPEED_MAX, LOCK_SPEED_STEP, LOCK_SPEED_DEFAULT = 5, 120, 5, 20  # km/h
WAIT_MAX = 30          # s, both waits


@dataclass(frozen=True)
class DoorSettings:
  enabled: bool = True
  lock_by: int = BY_SPEED
  lock_speed: float = LOCK_SPEED_DEFAULT  # km/h
  drive_only: bool = False
  lock_wait: float = 0.                   # s after the shift
  relock: int = RELOCK_DOOR
  unlock_park: bool = True
  unlock_brake: bool = False
  unlock_belt: bool = False
  unlock_stop: bool = False
  unlock_door: int = DOOR_OFF
  unlock_wait: float = 0.                 # s, not for an opened door


def read_settings(params) -> DoorSettings:
  """The door settings from params. A value that can't be read or isn't a choice counts as the default."""
  d = DoorSettings()

  def on(key: str, default: bool) -> bool:
    try:
      return bool(params.get_bool(key))
    except Exception:
      return default

  def number(key: str, default, low: int, high: int) -> int:
    try:
      value = int(params.get(key))
    except Exception:
      return int(default)
    return value if low <= value <= high else int(default)

  return DoorSettings(
    enabled=on("ForkDoorLocks", False),
    lock_by=number("ForkDoorLockBy", d.lock_by, 0, len(LOCK_BY) - 1),
    lock_speed=number("ForkDoorLockSpeed", d.lock_speed, LOCK_SPEED_MIN, LOCK_SPEED_MAX),
    drive_only=number("ForkDoorLockGears", 0, 0, len(LOCK_GEARS) - 1) == 1,
    lock_wait=number("ForkDoorLockWait", 0, 0, WAIT_MAX),
    relock=number("ForkDoorRelock", d.relock, 0, len(RELOCK) - 1),
    unlock_park=on("ForkDoorUnlockPark", d.unlock_park),
    unlock_brake=on("ForkDoorUnlockBrake", d.unlock_brake),
    unlock_belt=on("ForkDoorUnlockBelt", d.unlock_belt),
    unlock_stop=on("ForkDoorUnlockStop", d.unlock_stop),
    unlock_door=number("ForkDoorUnlockDoor", d.unlock_door, 0, len(UNLOCK_DOOR) - 1),
    unlock_wait=number("ForkDoorUnlockWait", 0, 0, WAIT_MAX),
  )
