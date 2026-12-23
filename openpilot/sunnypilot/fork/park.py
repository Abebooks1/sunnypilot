"""
Camry fork: "parked in Park" check, shared by the camry fork settings, sunnylink and the footage page.

The user's comma loses power the moment the Camry is switched off, so it is always "onroad" while it runs. Settings and
the footage page that used to wait for the car to be off now also open while the car is on and parked:
gear in Park, stopped, openpilot not engaged (neither cruise nor MADS steering). Anything else, including messages that
are missing or stale, counts as not parked (fail closed), so settings lock again the moment the car leaves Park.
"""
import time

PARK_SERVICES = ("carState", "selfdriveState", "selfdriveStateSP")
PARK_MAX_SPEED = 0.3  # m/s
HOT_THERMAL = ("overheated", "critical")  # log.DeviceState.ThermalStatus

# Fork settings that change how the car drives. On the comma screen and in sunnylink they used to be offroad only;
# now they change while offroad or parked (settings_unlocked). Everything else on the camry fork page always changes.
FORK_DRIVING_KEYS = (
  "ForkStagedDM", "ForkHighCruise", "ForkCruiseModes", "ForkClassicMinSpeedOn", "ForkClassicMinSpeed",
  "ForkRedLightStops", "ForkAccelProfile", "ForkDecelProfile", "ForkHumanFollowing", "ForkAdaptiveFollowing",
  "ForkComfortLevel", "ForkComfortTtc", "ForkComfortLearn", "ForkTrafficCoast", "ForkCoastLeadTime", "ForkNoLeadCoast",
  "ForkNudgeLaneKeep", "ForkNudgePoint", "ForkNudgeStrength",
  "ForkPhoneView", "ForkSeatbeltOptional", "ForkSteerStrength", "ForkCurveCentring", "ForkCurveOffset",
)


def _enum_name(value) -> str:
  """pycapnp enums compare by name and have no int(); str() gives the enumerant's name."""
  name = getattr(value, "name", None)
  return name if isinstance(name, str) else str(value)


def gear_is_park(gear) -> bool:
  return _enum_name(gear) == "park"


def parked_idle(car_state, selfdrive_state, selfdrive_state_sp) -> bool:
  """Gear in Park, stopped, openpilot not engaged (cruise or MADS steering). Reads only real schema fields:
  carState.gearShifter/.vEgo, selfdriveState.enabled/.active, selfdriveStateSP.mads.active."""
  try:
    return (gear_is_park(car_state.gearShifter) and abs(float(car_state.vEgo)) < PARK_MAX_SPEED and
            not bool(selfdrive_state.enabled) and not bool(selfdrive_state.active) and
            not bool(selfdrive_state_sp.mads.active))
  except (AttributeError, TypeError, ValueError):
    return False


def parked_idle_sm(sm) -> bool:
  """parked_idle from a SubMaster that has PARK_SERVICES; False unless every one of them is seen and alive (fresh)."""
  try:
    if not all(sm.seen[s] and sm.alive[s] for s in PARK_SERVICES):
      return False
    return parked_idle(sm["carState"], sm["selfdriveState"], sm["selfdriveStateSP"])
  except (KeyError, AttributeError):
    return False


def settings_unlocked(started: bool, sm) -> bool:
  """Driving settings may change: the car is off (offroad), or it is on and parked_idle."""
  return (not started) or parked_idle_sm(sm)


def is_offroad(params) -> bool:
  try:
    return bool(params.get_bool("IsOffroad"))
  except Exception:
    return False


def read_settings_unlocked(params, timeout: float = 0.4, sm_factory=None) -> bool:
  """For processes without their own subscriptions (sunnylinkd): offroad, or parked right now. Waits up to timeout
  for fresh messages and fails closed."""
  if is_offroad(params):
    return True
  try:
    if sm_factory is None:
      import openpilot.cereal.messaging as messaging
      sm_factory = messaging.SubMaster
    sm = sm_factory(list(PARK_SERVICES))
    end = time.monotonic() + timeout
    while True:
      sm.update(20)
      if all(sm.seen[s] for s in PARK_SERVICES) or time.monotonic() > end:
        break
    return parked_idle_sm(sm)
  except Exception:
    return False


def device_hot(device_state) -> bool:
  try:
    return _enum_name(device_state.thermalStatus) in HOT_THERMAL
  except AttributeError:
    return False
