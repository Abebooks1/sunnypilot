"""
Camry fork sign reader: feed FrogPilot's sign model from this openpilot's services.

The model names the values it wants in its own metadata (bizCode), in FrogPilot's service names. This maps each
name to what this openpilot (1.0, sunnypilot) publishes. Checked against openpilot/cereal/log.capnp:
  livePose          -> deviceMotion (renamed upstream; same orientationNED.z, inputsOK, sensorsOK)
  gpsLocation*      -> same services and fields (hasFix)
  frogpilotCarState -> carState (vEgo)
  mapdOut           -> FrogPilot's own map matcher, which sunnypilot doesn't have: reported as not running
Any name not listed reads as 0 (numbers) or "" (text), so a model with other inputs still runs.
"""
import time

SERVICE_MAP = {
  "livePose": "deviceMotion",
  "gpsLocation": "gpsLocation",
  "gpsLocationExternal": "gpsLocationExternal",
  "frogpilotCarState": "carState",
}
MISSING_SERVICES = {"mapdOut"}  # values read as 0 / False / ""


def split_field(field: str) -> tuple[str, str]:
  service, path = field.split(".", 1)
  return service, path


def needed_services(fields) -> list[str]:
  out = set()
  for field in fields:
    service, _ = split_field(field)
    if service in SERVICE_MAP:
      out.add(SERVICE_MAP[service])
  return sorted(out)


def read_field(sm, field: str, now: float | None = None):
  """One model input. sm is a cereal SubMaster (or anything with alive, recv_time and item access)."""
  service, path = split_field(field)
  mapped = SERVICE_MAP.get(service)
  if mapped is None:
    return 0.
  if path == "alive":
    return bool(sm.alive[mapped])
  if path == "age":
    now = time.monotonic() if now is None else now
    return now - sm.recv_time[mapped]
  obj = sm[mapped]
  for part in path.split("."):
    obj = getattr(obj, part)
  return obj


def read_number(sm, field: str, now: float | None = None) -> float:
  try:
    return float(read_field(sm, field, now))
  except (AttributeError, KeyError, TypeError, ValueError):
    return 0.


def read_text(sm, field: str) -> str:
  service, _ = split_field(field)
  if service not in SERVICE_MAP:
    return ""
  try:
    return str(read_field(sm, field))
  except (AttributeError, KeyError, TypeError, ValueError):
    return ""
