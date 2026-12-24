"""Parked in Park, on strict messages: the check the fork update install waits for, and the footage page, which works in
every gear and only works more gently while driving.

The comma loses power at switch-off on this Camry, so it is always onroad while it runs.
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
from openpilot.sunnypilot.fork.footage.gate import CarGate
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

  def test_sunnylink_saves_driving_settings_in_every_gear(self):
    """User (23 Dec): sunnylink changes driving settings in any gear; the capability is always true, saves aren't refused."""
    src = (OPENPILOT / "sunnypilot" / "sunnylink" / "athena" / "sunnylinkd.py").read_text()
    body = src.split("def saveParams", 1)[1].split("\ndef ", 1)[0]
    assert "read_settings_unlocked" not in src and "fork_locked" not in body
    assert "generate_capabilities(fork_parked=True)" in src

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


class TestCarGate:
  def gate(self, sm, offroad=False, closed=None):
    params = FakeParams(IsOffroad=offroad)
    sm.update = lambda timeout=0: None
    g = CarGate(params, sm_factory=lambda services: sm, on_close=closed)
    return g, params

  def test_offroad(self):
    g, _ = self.gate(sm_for(gear="drive"), offroad=True)
    assert g.step() and g.reason == "car off" and not g.onroad and not g.driving

  @pytest.mark.parametrize("kwargs", [
    {"gear": "drive", "v": 33., "enabled": True, "active": True, "mads_active": True}, {"gear": "drive"}, {"gear": "reverse"},
    {"gear": "neutral"}, {"gear": "unknown"}, {"gear": "drive", "v": 20.}, {"mads_active": True},
  ])
  def test_open_in_every_gear_and_engaged(self, kwargs):
    """User (24 Dec): the dashcam viewer works in all gears instead of just in Park."""
    g, _ = self.gate(sm_for(**kwargs), closed=lambda: pytest.fail("closed"))
    assert g.step() and g.onroad and g.driving

  def test_parked_is_not_driving(self):
    sm = sm_for()
    g, _ = self.gate(sm, closed=lambda: pytest.fail("closed"))
    assert g.step() and g.onroad and not g.driving
    sm["carState"] = {"gearShifter": "drive", "vEgo": 0.}
    assert g.step() and g.driving
    sm["carState"] = {"gearShifter": "park", "vEgo": 0.}
    assert g.step() and not g.driving

  def test_hot_closes_once_and_opens_again(self):
    calls = []
    sm = sm_for(gear="drive", v=20., thermal="overheated")
    g, _ = self.gate(sm, closed=lambda: calls.append(1))
    assert not g.step() and not g.step() and g.reason == "comma too hot" and calls == [1]
    sm["deviceState"] = {"thermalStatus": "ok"}
    assert g.step() and g.driving

  def test_no_messages_stays_open_and_gentle(self):
    params = FakeParams(IsOffroad=False)
    g = CarGate(params, sm_factory=lambda services: 1 / 0)
    assert g.allowed and g.driving  # before the first check too
    assert g.step() and g.driving and g.reason == "no car data"
    sm = sm_for()
    sm.alive["carState"] = False
    g, _ = self.gate(sm)
    assert g.step() and g.driving

  def test_ignition_seen_within_a_second(self):
    sm = sm_for(gear="drive")
    g, params = self.gate(sm, offroad=True)
    assert g.step(now=100.) and not g.driving
    params.values["IsOffroad"] = False
    assert g.step(now=101.) and g.onroad and g.driving


ROUTE = "0000002a--abcdef1234"


class DrivingGate:
  allowed = True
  onroad = True
  driving = True
  reason = "driving"


@pytest.fixture
def site(tmp_path):
  from openpilot.sunnypilot.fork.footage import server
  for n in range(3):
    fx.make_segment(str(tmp_path), f"{ROUTE}--{n}", frames=40, seed=n)
  params = FakeParams(ForkFootagePin="482913", ForkCabinCamLocalOnly=True, IsOffroad=False)
  gate = DrivingGate()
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


class TestFootageWhileDriving:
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

  def test_every_part_of_the_page_answers_while_driving(self, site):
    srv, _ = site
    cookie = {"Cookie": f"{auth.COOKIE}={token()}"}
    for path in ("/", "/api/session", "/api/drives", f"/api/drives/{ROUTE}", f"/hls/{ROUTE}.m3u8?n=3", f"/ts/{ROUTE}--0.ts",
                 f"/video/{ROUTE}/0-2/road.mp4", f"/video/{ROUTE}/0-0/preview.mp4"):
      assert call(srv, "GET", path, headers=cookie)[0] == 200, path
    assert call(srv, "POST", "/api/keep", {"route": ROUTE, "from": 0, "to": 0}, cookie)[0] == 200
    assert call(srv, "GET", "/api/drives")[0] == 401  # the PIN is still asked for

  def test_page_text_has_no_park_limit(self):
    from openpilot.sunnypilot.fork.footage import server
    assert not re.search(r"\bPark\b", server.PAGE.read_text()) and "Park" not in server.CLOSED_MESSAGE

  def test_too_hot_answers_plainly_and_cuts_an_open_video(self, site, monkeypatch):
    from openpilot.sunnypilot.fork.footage import server
    srv, _ = site
    monkeypatch.setattr(server, "DRIVING_BYTES_PER_SECOND", 64 << 10)  # slow, so the video is still sending
    s = socket.create_connection(("127.0.0.1", srv.server_address[1]), timeout=5)
    s.sendall(f"GET /video/{ROUTE}/0-2/road.mp4?k={token()} HTTP/1.1\r\nHost: 192.168.1.20:5050\r\n\r\n".encode())
    first = s.recv(65536)
    assert b"200 OK" in first
    srv.app.gate.allowed = False
    srv.app.cut_streams()
    t0 = time.monotonic()
    while time.monotonic() - t0 < 5:
      try:
        if not s.recv(65536):
          break
      except (ConnectionResetError, TimeoutError):
        break
    assert time.monotonic() - t0 < 5  # the connection ended
    s.close()
    status, raw = call(srv, "GET", f"/api/drives?k={token()}")
    assert status == 409 and "too hot" in json.loads(raw)["error"]
    assert call(srv, "GET", "/")[0] == 200
    srv.app.gate.allowed = True
    assert call(srv, "GET", f"/api/drives?k={token()}")[0] == 200

  def test_caps_follow_the_car(self, site):
    from openpilot.sunnypilot.fork.footage import server
    app = site[0].app
    assert (app.max_minutes(), app.stream_rate()) == (30, 4 << 20)
    app.gate.driving = False  # shifted to Park
    assert (app.max_minutes(), app.stream_rate()) == (90, 8 << 20)
    app.gate.onroad = False
    assert (app.max_minutes(), app.stream_rate()) == (server.MAX_JOIN_MINUTES, None)

  def test_long_join_waits_for_park(self, site, monkeypatch):
    from openpilot.sunnypilot.fork.footage import server
    srv, _ = site
    monkeypatch.setattr(server, "DRIVING_JOIN_MINUTES", 2)
    path = f"/video/{ROUTE}/0-2/road.mp4?k={token()}"
    status, raw = call(srv, "GET", path)
    assert status == 400 and "at most 2 minutes" in json.loads(raw)["error"]
    assert json.loads(call(srv, "GET", f"/api/drives/{ROUTE}?k={token()}")[1])["max_minutes"] == 2
    srv.app.gate.driving = False
    assert call(srv, "GET", path)[0] == 200

  def test_speed_cap_is_applied_and_follows_park(self, site, monkeypatch):
    from openpilot.sunnypilot.fork.footage import server
    srv, root = site
    (root / f"{ROUTE}--0" / "qcamera.ts").write_bytes(b"\x47" * (3 << 20))
    monkeypatch.setattr(server, "DRIVING_BYTES_PER_SECOND", 2 << 20)
    path = f"/ts/{ROUTE}--0.ts?k={token()}"
    t0 = time.monotonic()
    status, raw = call(srv, "GET", path)
    assert status == 200 and len(raw) == 3 << 20 and 1.0 < time.monotonic() - t0 < 4.
    threading.Timer(0.3, lambda: setattr(srv.app.gate, "driving", False)).start()
    monkeypatch.setattr(server, "ONROAD_BYTES_PER_SECOND", 1 << 30)
    monkeypatch.setattr(server, "DRIVING_BYTES_PER_SECOND", 1 << 18)  # 12 s at this speed
    t0 = time.monotonic()
    assert len(call(srv, "GET", path)[1]) == 3 << 20 and time.monotonic() - t0 < 3.

  def test_preparing_rests_as_long_as_it_works_only_while_driving(self, site, monkeypatch):
    from openpilot.sunnypilot.fork.footage import server
    app = site[0].app
    slept = []
    clock = iter([0., 0.25, 10., 10.25, 20., 25.])
    monkeypatch.setattr(server.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(server.time, "sleep", slept.append)
    with app.heavy_step():
      assert not app.onroad_heavy.acquire(blocking=False)  # one at a time
    app.gate.driving = False
    with app.heavy_step():
      pass
    app.gate.driving = True
    with app.heavy_step():
      pass
    monkeypatch.undo()
    assert slept == [0.25, server.DRIVING_MAX_REST]
    with pytest.raises(ValueError), app.heavy_step():
      raise ValueError("unreadable minute")
    assert app.onroad_heavy.acquire(blocking=False)  # given back
    app.onroad_heavy.release()

  def test_requests_stay_on_the_small_cores_while_driving(self, site, monkeypatch):
    from openpilot.sunnypilot.fork.footage import server
    srv, _ = site
    seen = []
    monkeypatch.setattr(server.os, "sched_setaffinity", lambda pid, cores: seen.append((pid, set(cores))), raising=False)
    call(srv, "GET", "/")
    srv.app.gate.driving = False
    call(srv, "GET", "/")
    assert seen[0] == (0, {0, 1, 2, 3}) and seen[1][1] >= set(range(8))

  def test_phone_that_went_away_frees_its_slot(self, site, monkeypatch):
    srv, root = site
    assert srv.RequestHandlerClass.timeout == 60.
    monkeypatch.setattr(srv.RequestHandlerClass, "timeout", 0.5)
    (root / f"{ROUTE}--0" / "qcamera.ts").write_bytes(b"\x47" * (32 << 20))
    socks = []
    for _ in range(2):  # two phones that stop taking data without closing
      s = socket.socket()
      s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
      s.connect(("127.0.0.1", srv.server_address[1]))
      s.sendall(f"GET /ts/{ROUTE}--0.ts?k={token()} HTTP/1.1\r\nHost: 192.168.1.20:5050\r\n\r\n".encode())
      assert s.recv(100)
      socks.append(s)
    assert srv.app.onroad_streams.acquire(timeout=8) and srv.app.onroad_streams.acquire(timeout=8)
    srv.app.onroad_streams.release()
    srv.app.onroad_streams.release()
    for s in socks:
      s.close()

  def test_minute_opens_once_it_is_saved(self, site):
    srv, root = site
    make_live(root, 2)
    assert call(srv, "GET", f"/hls/{ROUTE}.m3u8?n=2&k={token()}")[1].count(b"/ts/") == 2
    (root / f"{ROUTE}--2" / "rlog.lock").unlink()  # loggerd closed it and started the next minute
    fx.make_segment(str(root), f"{ROUTE}--3", frames=40, seed=3)
    make_live(root, 3)
    srv.app.library.invalidate()
    raw = call(srv, "GET", f"/hls/{ROUTE}.m3u8?n=3&k={token()}")[1]
    assert raw.count(b"/ts/") == 3 and f"{ROUTE}--3".encode() not in raw
    assert call(srv, "GET", f"/video/{ROUTE}/2-2/road.mp4?k={token()}")[0] == 200

  def test_old_lock_from_the_future_is_not_recording(self, site):
    """Right after a start the comma's clock is behind until it syncs: the last drive's files look newer than now."""
    srv, root = site
    make_live(root, 2)
    later = time.time() + 7200  # noqa: TID251 (file times are wall clock)
    for f in (root / f"{ROUTE}--2").iterdir():
      os.utime(f, (later, later))
    assert not srv.app.library.segment(f"{ROUTE}--2").live

  def test_deleting_many_minutes_pauses_between_them(self, site, monkeypatch):
    from openpilot.sunnypilot.fork.footage import drives
    srv, _ = site
    slept = []
    monkeypatch.setattr(drives.time, "sleep", slept.append)
    _, raw = call(srv, "POST", "/api/delete", {"route": ROUTE, "from": 0, "to": 1}, {"Cookie": f"{auth.COOKIE}={token()}"})
    assert json.loads(raw)["removed"] == 2 and slept.count(0.1) == 2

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
