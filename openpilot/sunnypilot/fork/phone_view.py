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

LAN_HOST = "0.0.0.0"
LOCAL_HOST = "127.0.0.1"

LAN_CAMERAS = frozenset({"road", "wideRoad"})
LAN_SERVICES_OUT = frozenset({
  "carState", "selfdriveState", "controlsState", "modelV2", "liveCalibration", "radarState",
  "longitudinalPlan", "deviceState", "roadCameraState", "carControl", "driverMonitoringState",
})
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
