"""
Camry fork: driving view on a phone (param ForkPhoneView).

The opview phone app (github.com/eFiniLan/opview, Android) shows the road camera with the openpilot
driving overlay. It finds the comma on the same Wi-Fi or hotspot and asks webrtcd on port 5001 for a
stream. Stock sunnypilot only runs webrtcd offroad and only listens on the device itself.

With the toggle on, webrtcd also runs while driving and listens on the local network, but a request
from anything other than the device itself is held to a read-only view:
  * road cameras only (no driver camera, no microphone),
  * nothing may be sent into the car's messaging (no incoming bridge, no raw mode),
  * outgoing data limited to the services the app draws from,
  * /notify (used by the device's own UI) is refused.
The stream encoder starts only while a phone is connected and stops a few seconds after it leaves.
"""
import ipaddress

from openpilot.cereal.services import SERVICE_LIST

LAN_HOST = "0.0.0.0"
LOCAL_HOST = "127.0.0.1"

LAN_CAMERAS = frozenset({"road", "wideRoad"})
LAN_SERVICES_OUT = frozenset({
  "carState", "selfdriveState", "controlsState", "modelV2", "liveCalibration", "radarState",
  "longitudinalPlan", "deviceState", "roadCameraState", "carControl", "driverMonitoringState",
  "extrinsicsCalibration", "narrowRoadCameraState",
})
# services the app asks for by the name they had before openpilot 1.0 -> their name here
RENAMED_SERVICES = {"liveCalibration": "extrinsicsCalibration", "roadCameraState": "narrowRoadCameraState"}
LAN_PATHS = frozenset({"/stream", "/schema"})


def listen_host(params) -> str:
  try:
    return LAN_HOST if params.get_bool("ForkPhoneView") else LOCAL_HOST
  except Exception:
    return LOCAL_HOST


def is_local_client(address: str) -> bool:
  try:
    return ipaddress.ip_address(address).is_loopback
  except ValueError:
    return False


def lan_path_allowed(path: str) -> bool:
  return path in LAN_PATHS


def with_lan_defaults(payload):
  """The opview app's /stream request has no "enabled" field (it predates webrtcd's prewarm flag), and
  StreamRequestBody requires it. A request from the network is always a real view, so fill it in."""
  if isinstance(payload, dict) and "enabled" not in payload:
    payload = {**payload, "enabled": True}
  return payload


def service_names(requested) -> dict[str, str]:
  """{service in this build: the name the app asked for and expects back}. A name this build doesn't have in any form is
  left out: one unknown service would otherwise fail the whole stream request."""
  names = {}
  for name in requested:
    service = name if name in SERVICE_LIST else RENAMED_SERVICES.get(name)
    if service in SERVICE_LIST:
      names[service] = name
  return names


def app_message(names: dict[str, str], service: str, data):
  """(type, data) as the app expects them: its own service name, and the lead's `present` also as the older `status`."""
  if service == "radarState" and isinstance(data, dict):
    data = dict(data)
    for lead in ("leadOne", "leadTwo"):
      if isinstance(data.get(lead), dict) and "present" in data[lead]:
        data[lead] = {"status": data[lead]["present"], **data[lead]}
  return names.get(service, service), data


def lan_stream_rejection(body) -> str | None:
  """Why a stream request from the network is refused, or None if it is a plain read-only view."""
  if body.bridge_services_in:
    return "sending data into the car is not allowed from the network"
  if body.raw:
    return "raw mode is not allowed from the network"
  if not body.cameras or not set(body.cameras) <= LAN_CAMERAS:
    return "only the road cameras can be viewed from the network"
  if not set(body.bridge_services_out) <= LAN_SERVICES_OUT:
    return "one or more requested data services are not allowed from the network"
  return None
