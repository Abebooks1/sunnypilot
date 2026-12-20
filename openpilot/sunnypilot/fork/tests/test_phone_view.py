from types import SimpleNamespace as NS

from openpilot.sunnypilot.fork import phone_view
from openpilot.system.webrtc.helpers import StreamRequestBody

OPVIEW_OUT = ['carState', 'selfdriveState', 'controlsState', 'modelV2', 'liveCalibration', 'radarState',
              'longitudinalPlan', 'deviceState', 'roadCameraState']


def _body(**kw):
  base = {"sdp": "v=0", "cameras": ["road"], "enabled": True, "bridge_services_in": [], "bridge_services_out": OPVIEW_OUT}
  base.update(kw)
  return StreamRequestBody(**base)


def test_opview_request_allowed():
  assert phone_view.lan_stream_rejection(_body()) is None
  assert phone_view.lan_stream_rejection(_body(cameras=["wideRoad"])) is None


def test_network_cannot_send_into_car():
  assert phone_view.lan_stream_rejection(_body(bridge_services_in=["testJoystick"]))
  assert phone_view.lan_stream_rejection(_body(raw=True))


def test_network_cannot_see_cabin_or_other_data():
  assert phone_view.lan_stream_rejection(_body(cameras=["driver"]))
  assert phone_view.lan_stream_rejection(_body(cameras=[]))
  assert phone_view.lan_stream_rejection(_body(bridge_services_out=OPVIEW_OUT + ["gpsLocation"]))


def test_local_clients_and_paths():
  assert phone_view.is_local_client("127.0.0.1")
  assert not phone_view.is_local_client("192.168.43.20")
  assert not phone_view.is_local_client("garbage")
  assert phone_view.lan_path_allowed("/stream")
  assert not phone_view.lan_path_allowed("/notify")


def test_listen_host_follows_toggle():
  assert phone_view.listen_host(NS(get_bool=lambda k: True)) == "0.0.0.0"
  assert phone_view.listen_host(NS(get_bool=lambda k: False)) == "127.0.0.1"


def test_opview_request_without_enabled_builds():
  # what the opview app sends (lib/system/webrtc/webrtcd_api.dart): no "enabled" key
  sent = {"sdp": "v=0", "cameras": ["road"], "bridge_services_in": [], "bridge_services_out": OPVIEW_OUT}
  body = StreamRequestBody(**phone_view.with_lan_defaults(sent))
  assert body.enabled and phone_view.lan_stream_rejection(body) is None
  assert "enabled" not in sent   # the caller's dict is left alone


def test_explicit_enabled_is_kept():
  assert phone_view.with_lan_defaults({"enabled": False})["enabled"] is False


def test_webrtcd_stopping_never_ends_engagement():
  """webrtcd runs while driving for the phone view; if it crashes or restarts, selfdrived must not raise
  "Process Not Running" (a soft disable) for a process that takes no part in driving."""
  import re
  from pathlib import Path
  op = Path(__file__).resolve().parents[3]
  src = (op / "selfdrive" / "selfdrived" / "selfdrived.py").read_text()
  m = re.search(r"self\.ignored_processes = \{([^}]*)\}", src)
  assert m and "'webrtcd'" in m.group(1)
