"""Parked in Park: the check behind the camry fork settings, sunnylink and the footage page, on strict messages.

The comma loses power at switch-off on this Camry, so it is always onroad while it runs. Driving settings and the footage
page open while in Park, stopped and not engaged, and lock again the moment any of that stops being true.
"""
import json
import os
import re
import socket
import threading
import time
from pathlib import Path

import pytest

from openpilot.sunnypilot.fork import park
from openpilot.sunnypilot.fork.footage import auth
from openpilot.sunnypilot.fork.footage.park_gate import ParkGate
from openpilot.sunnypilot.fork.tests.strict_capnp import StrictSubMaster
from openpilot.sunnypilot.fork.tests import footage_fixtures as fx

TESTS = Path(__file__).resolve().parent
OPENPILOT = TESTS.parents[2]
SERVICES = list(park.PARK_SERVICES) + ["deviceState"]


def sm_for(gear="park", v=0., enabled=False, active=False, mads_active=False, mads_enabled=False, thermal="ok"):
  return StrictSubMaster(SERVICES, carState={"gearShifter": gear, "vEgo": v, "standstill": v < 0.1},
                         selfdriveState={"enabled": enabled, "active": active},
                         selfdriveStateSP={"mads": {"active": mads_active, "enabled": mads_enabled}},
                         deviceState={"thermalStatus": thermal})


class FakeParams:
  def __init__(self, **values):
    self.values = dict(values)

  def get(self, k, block=False, return_default=False):
    return self.values.get(k)

  def get_bool(self, k, block=False):
    return bool(self.values.get(k, False))

  def put(self, k, v, block=False):
    self.values[k] = v

  def put_bool(self, k, v, block=False):
    self.values[k] = bool(v)


class TestParkedIdle:
  def test_parked_and_idle(self):
    assert park.parked_idle_sm(sm_for())
    # MADS armed but paused in Park (cruise main on) still counts as parked: nothing is steering
    assert park.parked_idle_sm(sm_for(mads_enabled=True))

  @pytest.mark.parametrize("kwargs", [
    {"gear": "drive"}, {"gear": "reverse"}, {"gear": "neutral"}, {"gear": "unknown"},
    {"v": 1.0}, {"v": -0.5}, {"enabled": True}, {"active": True}, {"mads_active": True},
  ])
  def test_not_parked(self, kwargs):
    assert not park.parked_idle_sm(sm_for(**kwargs))

  def test_stale_or_missing_messages_fail_closed(self):
    for s in park.PARK_SERVICES:
      sm = sm_for()
      sm.alive[s] = False
      assert not park.parked_idle_sm(sm)
      sm = sm_for()
      sm.seen[s] = False
      assert not park.parked_idle_sm(sm)
    assert not park.parked_idle_sm(object())

  def test_settings_unlocked(self):
    assert park.settings_unlocked(False, sm_for(gear="drive", v=20.))  # car off (or always-offroad mode)
    assert park.settings_unlocked(True, sm_for())
    assert not park.settings_unlocked(True, sm_for(gear="drive"))

  def test_hot(self):
    assert park.device_hot(sm_for(thermal="overheated")["deviceState"])
    assert park.device_hot(sm_for(thermal="critical")["deviceState"])
    assert not park.device_hot(sm_for()["deviceState"])

  def test_read_settings_unlocked(self):
    assert park.read_settings_unlocked(FakeParams(IsOffroad=True), sm_factory=lambda s: 1 / 0)

    def factory(state):
      def make(services):
        assert set(services) == set(park.PARK_SERVICES)
        sm = sm_for(**state)
        sm.update = lambda timeout=0: None
        return sm
      return make
    onroad = FakeParams(IsOffroad=False)
    assert park.read_settings_unlocked(onroad, sm_factory=factory({}))
    assert not park.read_settings_unlocked(onroad, sm_factory=factory({"gear": "drive"}))
    assert not park.read_settings_unlocked(onroad, sm_factory=lambda s: 1 / 0)  # no messages: locked


class TestSettingsLists:
  def test_screen_driving_settings_match(self):
    src = (OPENPILOT / "selfdrive" / "ui" / "sunnypilot" / "mici" / "layouts" / "fork.py").read_text()
    assert "not ui_state.started" not in src
    page = src[src.index("class ForkLayoutMici"):]
    for key in park.FORK_DRIVING_KEYS:
      i = page.index(f'"{key}"')
      nxt = page.find('toggle("', i)
      window = page[i:nxt if nxt != -1 else len(page)]
      locks = [window.find(t) for t in ("offroad_only=True", "set_enabled(_unlocked)", "set_enabled(lambda: _unlocked()")]
      assert any(x != -1 for x in locks), key

  def test_sunnylink_driving_settings_use_fork_parked(self):
    data = json.loads((OPENPILOT / "sunnypilot" / "sunnylink" / "settings_ui.json").read_text())
    found = {}

    def walk(o):
      if isinstance(o, dict):
        if str(o.get("key", "")).startswith("Fork") and "widget" in o:
          found[o["key"]] = json.dumps(o.get("enablement", []))
        for v in o.values():
          walk(v)
      elif isinstance(o, list):
        for v in o:
          walk(v)
    walk(data)
    for key in park.FORK_DRIVING_KEYS:
      rules = found[key]
      assert '"fork_parked"' in rules and '"offroad_only"' in rules, key
    # nothing in the fork is offroad-only any more (offroad_only now only appears inside the "any" with fork_parked)
    for key, rules in found.items():
      if '"offroad_only"' in rules:
        assert '"fork_parked"' in rules, key
    assert "fork_parked" in data.get("capability_fields", ["fork_parked"])

  def test_capability_declared(self):
    from openpilot.sunnypilot.sunnylink import capabilities
    assert "fork_parked" in capabilities.CAPABILITY_FIELDS
    assert "fork_parked" in capabilities.CAPABILITY_LABELS
    assert "fork_parked" not in capabilities.CAR_CAPABILITY_FIELDS

  def test_sunnylink_save_refuses_driving_settings_out_of_park(self):
    src = (OPENPILOT / "sunnypilot" / "sunnylink" / "athena" / "sunnylinkd.py").read_text()
    body = src.split("def saveParams", 1)[1].split("\ndef ", 1)[0]
    assert "fork_park.FORK_DRIVING_KEYS" in body and "fork_park.read_settings_unlocked(params)" in body
    assert body.index("FORK_DRIVING_KEYS") < body.index("save_param_from_base64_encoded_string")
    assert "generate_capabilities(fork_parked=fork_park.read_settings_unlocked(params))" in src

  def test_driving_keys_are_real_params(self):
    keys_h = (OPENPILOT / "common" / "params_keys.h").read_text()
    for key in park.FORK_DRIVING_KEYS:
      assert f'"{key}"' in keys_h, key


class TestLiveSettings:
  def test_staged_monitoring_switches_when_no_countdown(self):
    from openpilot.selfdrive.monitoring.policy import DriverMonitoring
    dm = DriverMonitoring()
    stock_1 = dm.threshold_alert_1
    assert dm.set_fork_staged(True) and dm.fork_staged
    from openpilot.selfdrive.monitoring.policy import FORK_VISION_ALERT_TIMEOUTS
    assert dm.settings._VISION_POLICY_ALERT_3_TIMEOUT == FORK_VISION_ALERT_TIMEOUTS[2] and dm.threshold_alert_1 != stock_1
    dm.awareness = 0.5  # a countdown is running: wait
    assert not dm.set_fork_staged(False) and dm.fork_staged
    dm.awareness = 1.
    assert dm.set_fork_staged(False) and not dm.fork_staged
    assert dm.settings._VISION_POLICY_ALERT_3_TIMEOUT == 13. and dm.threshold_alert_1 == pytest.approx(stock_1)

  def test_dmonitoringd_reads_it_live(self):
    src = (OPENPILOT / "selfdrive" / "monitoring" / "dmonitoringd.py").read_text()
    loop = src.split("while True:", 1)[1]
    assert 'DM.set_fork_staged(params.get_bool("ForkStagedDM"))' in loop


class TestFootageProcess:
  def test_runs_with_the_car_on(self):
    src = (OPENPILOT / "system" / "manager" / "process_config.py").read_text()
    fn = src.split("def fork_footage_page", 1)[1].split("\ndef ", 1)[0]
    assert 'return params.get_bool("ForkFootagePage")' in fn and "not started" not in fn

  def test_never_ends_engagement(self):
    src = (OPENPILOT / "selfdrive" / "selfdrived" / "selfdrived.py").read_text()
    m = re.search(r"self\.ignored_processes = \{([^}]*)\}", src)
    assert m and "'fork_footage'" in m.group(1)


class TestParkGate:
  def gate(self, sm, offroad=False, closed=None):
    params = FakeParams(IsOffroad=offroad)
    sm.update = lambda timeout=0: None
    g = ParkGate(params, sm_factory=lambda services: sm, on_close=closed)
    return g, params

  def test_offroad_open(self):
    g, _ = self.gate(sm_for(gear="drive"), offroad=True)
    assert g.step() and g.reason == "car off" and not g.onroad

  def test_park_opens_drive_closes_once(self):
    calls = []
    sm = sm_for()
    g, _ = self.gate(sm, closed=lambda: calls.append(1))
    assert g.step() and g.onroad
    sm["carState"] = {"gearShifter": "drive", "vEgo": 0.}
    assert not g.step() and g.reason == "not in Park"
    assert not g.step()
    assert calls == [1]
    sm["carState"] = {"gearShifter": "park", "vEgo": 0.}
    assert g.step()
    sm["selfdriveStateSP"] = {"mads": {"active": True}}
    assert not g.step() and calls == [1, 1]

  def test_hot_closes(self):
    g, _ = self.gate(sm_for(thermal="overheated"))
    assert not g.step() and g.reason == "comma too hot"

  def test_no_messages_closed(self):
    params = FakeParams(IsOffroad=False)
    g = ParkGate(params, sm_factory=lambda services: 1 / 0)
    assert not g.step() and g.reason == "no car data"

  def test_ignition_seen_within_a_second(self):
    sm = sm_for(gear="drive")
    g, params = self.gate(sm, offroad=True)
    assert g.step(now=100.)
    params.values["IsOffroad"] = False
    assert not g.step(now=101.)


ROUTE = "0000002a--abcdef1234"


class OpenOnroadGate:
  allowed = True
  onroad = True
  reason = "parked"


@pytest.fixture
def site(tmp_path):
  from openpilot.sunnypilot.fork.footage import server
  for n in range(3):
    fx.make_segment(str(tmp_path), f"{ROUTE}--{n}", frames=40, seed=n)
  params = FakeParams(ForkFootagePin="482913", ForkCabinCamLocalOnly=True, IsOffroad=False)
  gate = OpenOnroadGate()
  srv = server.serve(log_root=str(tmp_path), host="127.0.0.1", port=0, params=params, gate=gate)
  t = threading.Thread(target=srv.serve_forever, daemon=True)
  t.start()
  yield srv, tmp_path
  srv.shutdown()
  srv.server_close()


def call(srv, method, path, body=None, headers=None):
  import http.client
  c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
  h = {"Host": "192.168.1.20:5050", **(headers or {})}
  data = None
  if body is not None:
    data = json.dumps(body).encode()
    h.setdefault("X-Footage", "1")
    h["Content-Type"] = "application/json"
  c.request(method, path, body=data, headers=h)
  r = c.getresponse()
  raw = r.read()
  c.close()
  return r.status, raw


def token():
  return auth.token_for("482913")


def make_live(root, n):
  """Minute n is being recorded: it has a lock file and was just written."""
  (root / f"{ROUTE}--{n}" / "rlog.lock").write_bytes(b"")
  now = time.time()  # noqa: TID251 (file times are wall clock)
  for f in (root / f"{ROUTE}--{n}").iterdir():
    os.utime(f, (now, now))


def make_stale(root, n):
  """Lock left behind when the Camry cut the power at switch-off: old files."""
  (root / f"{ROUTE}--{n}" / "rlog.lock").write_bytes(b"")
  old = time.time() - 3600  # noqa: TID251 (file times are wall clock)
  for f in (root / f"{ROUTE}--{n}").iterdir():
    os.utime(f, (old, old))
  os.utime(root / f"{ROUTE}--{n}", (old, old))


class TestFootageInPark:
  def test_recording_minute_left_out(self, site):
    srv, root = site
    make_live(root, 2)
    status, raw = call(srv, "GET", f"/hls/{ROUTE}.m3u8?k={token()}")
    assert status == 200 and raw.count(b"/ts/") == 2 and f"{ROUTE}--2".encode() not in raw
    assert call(srv, "GET", f"/ts/{ROUTE}--2.ts?k={token()}")[0] == 404
    assert call(srv, "GET", f"/video/{ROUTE}/2-2/road.mp4?k={token()}")[0] == 404
    assert call(srv, "GET", f"/video/{ROUTE}/0-2/road.mp4?k={token()}")[0] == 200
    status, raw = call(srv, "GET", f"/api/drives/{ROUTE}?k={token()}")
    segs = json.loads(raw)["segments"]
    assert [s["recording"] for s in segs] == [False, False, True]
    status, raw = call(srv, "POST", "/api/delete", {"route": ROUTE, "from": 2, "to": 2},
                       {"Cookie": f"{auth.COOKIE}={token()}"})
    assert json.loads(raw) == {"ok": True, "removed": 0, "skipped": 1}

  def test_stale_lock_from_power_cut_counts_as_finished(self, site):
    srv, root = site
    make_stale(root, 2)
    status, raw = call(srv, "GET", f"/hls/{ROUTE}.m3u8?k={token()}")
    assert status == 200 and raw.count(b"/ts/") == 3
    status, raw = call(srv, "GET", f"/api/drives/{ROUTE}?k={token()}")
    assert not any(s["recording"] for s in json.loads(raw)["segments"])
    status, raw = call(srv, "POST", "/api/delete", {"route": ROUTE, "from": 2, "to": 2},
                       {"Cookie": f"{auth.COOKIE}={token()}"})
    assert json.loads(raw) == {"ok": True, "removed": 1, "skipped": 0}

  def test_leaving_park_cuts_an_open_video(self, site, monkeypatch):
    from openpilot.sunnypilot.fork.footage import server
    srv, _ = site
    monkeypatch.setattr(server, "ONROAD_BYTES_PER_SECOND", 64 << 10)  # slow, so the video is still sending
    s = socket.create_connection(("127.0.0.1", srv.server_address[1]), timeout=5)
    s.sendall(f"GET /video/{ROUTE}/0-2/road.mp4?k={token()} HTTP/1.1\r\nHost: 192.168.1.20:5050\r\n\r\n".encode())
    first = s.recv(65536)
    assert b"200 OK" in first
    srv.app.gate.allowed = False
    srv.app.cut_streams()
    got, t0 = 0, time.monotonic()
    while time.monotonic() - t0 < 5:
      try:
        chunk = s.recv(65536)
      except (ConnectionResetError, TimeoutError):
        break
      if not chunk:
        break
      got += len(chunk)
    assert time.monotonic() - t0 < 5  # the connection ended
    s.close()
    srv.app.gate.allowed = True

  def test_onroad_stream_limit(self, site):
    srv, _ = site
    assert srv.app.onroad_streams.acquire(timeout=1) and srv.app.onroad_streams.acquire(timeout=1)
    assert not srv.app.onroad_streams.acquire(timeout=0.1)  # a third waits
    srv.app.onroad_streams.release()
    srv.app.onroad_streams.release()


def test_comma_page_driving_settings_open_in_every_gear():
  """User (23 Dec): the camry fork page changes settings in all gears, not only in Park. sunnylink keeps fork_parked."""
  src = (OPENPILOT / "selfdrive" / "ui" / "sunnypilot" / "mici" / "layouts" / "fork.py").read_text()
  body = src[src.index("def _unlocked() -> bool:"):src.index("\n\n", src.index("def _unlocked() -> bool:"))]
  assert body.rstrip().endswith("return True"), body
  assert "settings_unlocked" not in src
