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


# ---------- the names the app asks for, on this build's real service list ----------

def _webrtcd(monkeypatch):
  """webrtcd with stand-ins for the video and connection libraries, which only the comma has."""
  import importlib
  import sys
  from unittest import mock
  for name in ("libdatachannel", "teleoprtc", "teleoprtc.builder", "teleoprtc.stream", "teleoprtc.tracks", "teleoprtc.info",
               "openpilot.system.webrtc.device.video", "openpilot.system.webrtc.device.bitrate"):
    monkeypatch.setitem(sys.modules, name, mock.MagicMock())
  monkeypatch.delitem(sys.modules, "openpilot.system.webrtc.webrtcd", raising=False)
  return importlib.import_module("openpilot.system.webrtc.webrtcd")


def test_every_allowed_service_exists_or_has_a_new_name():
  from openpilot.cereal.services import SERVICE_LIST
  for name in phone_view.LAN_SERVICES_OUT:
    (service,) = phone_view.service_names([name])
    assert service in SERVICE_LIST
  assert all(old not in SERVICE_LIST and new in SERVICE_LIST for old, new in phone_view.RENAMED_SERVICES.items())


def test_unknown_names_are_left_out_and_new_names_pass():
  assert phone_view.service_names(["carState", "noSuchService"]) == {"carState": "carState"}
  assert phone_view.service_names(["extrinsicsCalibration"]) == {"extrinsicsCalibration": "extrinsicsCalibration"}
  assert phone_view.lan_stream_rejection(_body(bridge_services_out=["extrinsicsCalibration", "narrowRoadCameraState"])) is None


def test_radar_lead_also_carries_the_older_status_name():
  data = {"leadOne": {"present": True, "dRel": 30.}, "leadTwo": {"present": False}}
  kind, out = phone_view.app_message({}, "radarState", data)
  assert kind == "radarState" and out["leadOne"] == {"status": True, "present": True, "dRel": 30.}
  assert out["leadTwo"]["status"] is False and "status" not in data["leadOne"]


def test_opview_stream_request_starts_a_session(monkeypatch):
  """The app's own request through webrtcd's /stream handler and the real SubMaster, which raises KeyError for a service
  this build doesn't have (that failed every request until 24 Dec 2026)."""
  import asyncio
  import json
  from unittest import mock
  w = _webrtcd(monkeypatch)
  params = mock.MagicMock()
  monkeypatch.setattr(w, "Params", lambda: params)
  answer = NS(sdp="answer", type="answer")
  started = []

  async def get_answer(self):
    return answer
  monkeypatch.setattr(w.StreamSession, "get_answer", get_answer)

  def start(self):
    self.run_task = mock.MagicMock()
    started.append(self)
  monkeypatch.setattr(w.StreamSession, "start", start)
  monkeypatch.setattr(w, "_ice_candidates", lambda sdp: [])
  body = json.dumps({"sdp": "v=0", "cameras": ["road"], "bridge_services_in": [], "bridge_services_out": OPVIEW_OUT}).encode()
  status, raw, _ = asyncio.run(w.handle_get_stream(w.ServerState(), body, "application/json", True))
  assert status == 200 and json.loads(raw) == {"sdp": "answer", "type": "answer"}
  params.put_bool.assert_called_with("IsLiveStreaming", True)

  # what goes out carries the names the app knows
  bridge = started[0].outgoing_bridge
  assert set(bridge.sm.services) == {"extrinsicsCalibration", "narrowRoadCameraState", "carState", "selfdriveState", "controlsState",
                                     "modelV2", "radarState", "longitudinalPlan", "deviceState"}

  class SM(dict):
    updated = dict.fromkeys(bridge.services, True)
    logMonoTime = dict.fromkeys(bridge.services, 1)
    valid = dict.fromkeys(bridge.services, True)

    def update(self, timeout):
      pass
  bridge.sm = SM({s: {"leadOne": {"present": True}} if s == "radarState" else {} for s in bridge.services})
  bridge.to_json = lambda msg: msg
  sent = []
  bridge.add_channel(NS(is_open=lambda: True, send=lambda m: sent.append(json.loads(m))))
  bridge.update()
  assert {m["type"] for m in sent} == set(OPVIEW_OUT)
  assert next(m for m in sent if m["type"] == "radarState")["data"]["leadOne"]["status"] is True


def test_comma_connect_stream_is_unchanged(monkeypatch):
  """A request from the device itself keeps this build's names and gets no translation."""
  from openpilot.system.webrtc.device.messaging import CerealOutgoingMessageProxy
  assert CerealOutgoingMessageProxy(["carState"]).translate is None
  from pathlib import Path
  src = (Path(__file__).resolve().parents[3] / "system/webrtc/webrtcd.py").read_text()
  assert src.index("if from_lan:\n    rejection") < src.index("lan_names = phone_view.service_names")
  assert "if from_lan and session.outgoing_bridge is not None:" in src
