"""Footage page: sign-in protection, drive listing, keep/delete and the cabin video rule, over real HTTP."""
import http.client
import json
import os
import threading

import pytest

from openpilot.sunnypilot.fork.footage import auth, keep, net, server
from openpilot.sunnypilot.fork.footage.drives import Library, split_name
from openpilot.sunnypilot.fork.tests import footage_fixtures as fx

ROUTE = "0000002a--abcdef1234"


class FakeParams:
  def __init__(self, **values):
    self.values = dict(values)

  def get(self, k, block=False, return_default=False):
    return self.values.get(k)

  def get_bool(self, k, block=False):
    return bool(self.values.get(k, False))

  def put(self, k, v):
    self.values[k] = v

  def put_bool(self, k, v, block=False):
    self.values[k] = bool(v)


def xattrs_work(path) -> bool:
  try:
    os.setxattr(path, "user.fork_test", b"1")
    os.removexattr(path, "user.fork_test")
    return True
  except (OSError, AttributeError):
    return False


@pytest.fixture
def site(tmp_path):
  for n in range(3):
    fx.make_segment(str(tmp_path), f"{ROUTE}--{n}", frames=40, seed=n)
  fx.make_segment(str(tmp_path), "0000002b--0123456789--0", frames=20, seed=9)
  os.makedirs(tmp_path / "boot")
  params = FakeParams(ForkFootagePin="482913", ForkCabinCamLocalOnly=True, IsOffroad=True)
  srv = server.serve(log_root=str(tmp_path), host="127.0.0.1", port=0, params=params)
  t = threading.Thread(target=srv.serve_forever, daemon=True)
  t.start()
  yield srv, params, tmp_path
  srv.shutdown()
  srv.server_close()


def call(srv, method, path, body=None, headers=None):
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
  return r.status, dict(r.getheaders()), raw


def token():
  return auth.token_for("482913")


def test_pin_and_tokens():
  p = FakeParams()
  pin = auth.ensure_pin(p)
  assert len(pin) == 6 and pin.isdigit() and auth.ensure_pin(p) == pin
  assert auth.reset_pin(p) == p.values["ForkFootagePin"]
  assert auth.token_ok(auth.token_for("123456"), "123456")
  assert not auth.token_ok(auth.token_for("123456"), "654321")
  assert not auth.token_ok(None, "123456")


def test_login_guard_backs_off():
  now = [0.]
  g = auth.LoginGuard(clock=lambda: now[0])
  for _ in range(4):
    g.record("10.0.0.5", False)
  assert g.wait_seconds("10.0.0.5") == 0
  g.record("10.0.0.5", False)
  assert g.wait_seconds("10.0.0.5") == 60
  g.record("10.0.0.5", False)
  assert g.wait_seconds("10.0.0.5") == 120
  assert g.wait_seconds("10.0.0.6") == 0
  for k in range(30):
    g.record(f"10.0.1.{k}", False)
  assert g.wait_seconds("10.0.0.99") > 0  # many addresses guessing pauses sign-in for everyone


def test_network_rules():
  assert net.client_allowed("192.168.1.4") and net.client_allowed("10.1.2.3") and net.client_allowed("127.0.0.1")
  assert net.client_allowed("::ffff:192.168.43.7")
  assert not net.client_allowed("8.8.8.8")
  assert net.host_allowed("192.168.1.20:5050") and net.host_allowed("comma-abc.local") and net.host_allowed("[fe80::1]:5050")
  assert not net.host_allowed("evil.example.com") and not net.host_allowed(None)


def test_range_header():
  assert server.parse_range(None, 100) is None
  assert server.parse_range("bytes=0-1", 100) == (0, 2)
  assert server.parse_range("bytes=90-", 100) == (90, 100)
  assert server.parse_range("bytes=-10", 100) == (90, 100)
  assert server.parse_range("bytes=50-500", 100) == (50, 100)
  with pytest.raises(ValueError):
    server.parse_range("bytes=100-", 100)


def test_segment_names():
  assert split_name("0000002a--abcdef1234--5") == ("0000002a--abcdef1234", 5)
  assert split_name("2024-01-01--12-00-00--3") == ("2024-01-01--12-00-00", 3)
  for bad in ("boot", "crash", "x--y", "../x--1", "a b--1"):
    assert split_name(bad) is None


def test_needs_pin(site):
  srv, _, _ = site
  assert call(srv, "GET", "/api/drives")[0] == 401
  status, _, raw = call(srv, "GET", "/api/session")
  assert status == 200 and json.loads(raw)["authed"] is False
  status, _, raw = call(srv, "GET", "/")
  assert status == 200 and b"Camry footage" in raw


def test_login_sets_cookie_and_locks_out(site):
  srv, _, _ = site
  status, headers, _ = call(srv, "POST", "/api/login", {"pin": "482913"})
  assert status == 200 and f"{auth.COOKIE}={token()}" in headers["Set-Cookie"] and "HttpOnly" in headers["Set-Cookie"]
  for _ in range(5):
    assert call(srv, "POST", "/api/login", {"pin": "000000"})[0] == 401
  status, _, raw = call(srv, "POST", "/api/login", {"pin": "482913"})
  assert status == 429 and json.loads(raw)["wait"] > 0


def test_refuses_outside_names_and_cross_site(site):
  srv, _, _ = site
  assert call(srv, "GET", "/api/session", headers={"Host": "attacker.example.com"})[0] == 421
  assert call(srv, "POST", "/api/login", {"pin": "482913"}, headers={"X-Footage": ""})[0] == 403
  assert call(srv, "POST", "/api/login", {"pin": "482913"}, headers={"Origin": "http://attacker.example.com"})[0] == 403


def test_drive_list_and_details(site):
  srv, _, _ = site
  status, _, raw = call(srv, "GET", f"/api/drives?k={token()}")
  assert status == 200
  data = json.loads(raw)
  assert [d["route"] for d in data["drives"]] == [ROUTE, "0000002b--0123456789"] or len(data["drives"]) == 2
  d = next(x for x in data["drives"] if x["route"] == ROUTE)
  assert d["minutes"] == 3 and d["first"] == 0 and d["last"] == 2
  assert "cabin" not in d["cams"] and data["cabin_allowed"] is False
  status, _, raw = call(srv, "GET", f"/api/drives/{ROUTE}", headers={"Cookie": f"{auth.COOKIE}={token()}"})
  segs = json.loads(raw)["segments"]
  assert [s["n"] for s in segs] == [0, 1, 2] and all("cabin" not in s["cams"] for s in segs)
  assert segs[0]["sizes"]["road"] > 0 and segs[0]["pd"] == pytest.approx(2.0)


def test_video_ranges_and_download(site):
  srv, _, _ = site
  path = f"/video/{ROUTE}/0-2/road.mp4?k={token()}"
  status, headers, raw = call(srv, "GET", path, headers={"Range": "bytes=0-7"})
  assert status == 206 and raw[4:8] == b"ftyp"
  size = int(headers["Content-Range"].split("/")[1])
  status, headers, full = call(srv, "GET", path)
  assert status == 200 and len(full) == size and headers["Accept-Ranges"] == "bytes"
  status, _, tail = call(srv, "GET", path, headers={"Range": "bytes=-100"})
  assert status == 206 and tail == full[-100:]
  status, headers, _ = call(srv, "GET", f"/video/{ROUTE}/1-1/preview.mp4?k={token()}&dl=1&name=Camry%202026-12-18%200812%20preview")
  assert status == 200 and headers["Content-Disposition"] == 'attachment; filename="Camry 2026-12-18 0812 preview.mp4"'
  status, _, raw = call(srv, "GET", f"/hls/{ROUTE}.m3u8?k={token()}")
  assert status == 200 and raw.startswith(b"#EXTM3U") and raw.count(b"/ts/") == 3
  status, _, raw = call(srv, "GET", f"/ts/{ROUTE}--1.ts?k={token()}")
  assert status == 200 and raw[0] == 0x47


def test_clip_cut_to_the_second(site):
  srv, _, _ = site
  assert server.parse_cut({}) == (0., None) and server.parse_cut({"s": ["12.50"], "e": ["33"]}) == (12.5, 33.)
  for bad in ({"s": ["-1"]}, {"s": ["x"]}, {"e": ["0"]}, {"e": ["1e3"]}, {"s": ["nan"]}):
    with pytest.raises(ValueError):
      server.parse_cut(bad)
  size = {}
  for cut in ("", "&s=1.00", "&e=1.00", "&s=1.00&e=1.00"):  # each minute here is 2 s long, with a key frame every second
    status, headers, raw = call(srv, "GET", f"/video/{ROUTE}/0-2/road.mp4?k={token()}{cut}")
    assert status == 200 and headers["X-Footage-Skipped"] == "0"
    size[cut] = len(raw)
  assert size["&s=1.00&e=1.00"] < size["&s=1.00"] < size[""] and size["&e=1.00"] < size[""]
  path = f"/video/{ROUTE}/1-1/preview.mp4?k={token()}"
  assert call(srv, "GET", path + "&s=0.80&e=1.60")[0] == 200
  assert call(srv, "GET", path + "&s=1.60&e=0.80")[0] == 400
  assert call(srv, "GET", path + "&s=abc")[0] == 400
  assert call(srv, "GET", path + "&s=1.00&e=1.50", headers={"Range": "bytes=4-7"})[2] == b"ftyp"


def test_limit_counts_the_time_picked(site):
  srv, _, _ = site
  srv.app.max_minutes = lambda: 1
  drives = srv.app.library.drives()
  for d in drives:
    for s in d.segments:
      s.duration = 60.
  srv.app.library.drives = lambda: drives
  assert call(srv, "GET", f"/video/{ROUTE}/0-1/road.mp4?k={token()}")[0] == 400
  # one minute across two recorded minutes is still one minute
  assert srv.app.video(ROUTE, 0, 1, "road", (1.0, 1.0)) is not None
  assert call(srv, "GET", f"/video/{ROUTE}/0-1/road.mp4?k={token()}&s=1.00&e=30.00")[0] == 400


def test_page_for_the_home_screen_icon(site):
  srv, _, _ = site
  status, headers, raw = call(srv, "GET", "/save?route=x&a=0&b=0&cam=road")
  assert status == 200 and headers["Content-Type"].startswith("text/html") and "Content-Security-Policy" in headers
  assert b"482913" not in raw and token().encode() not in raw
  assert call(srv, "GET", f"/video/{ROUTE}/0-0/road.mp4?s=1.00")[0] == 401  # the page alone opens nothing
  page = call(srv, "GET", "/")[2].decode()
  assert "navigator.standalone" in page and "/save?" in page


def test_cabin_video_stays_on_device(site):
  srv, params, _ = site
  assert call(srv, "GET", f"/video/{ROUTE}/0-0/cabin.mp4?k={token()}")[0] == 403
  params.values["ForkCabinCamLocalOnly"] = False
  assert call(srv, "GET", f"/video/{ROUTE}/0-0/cabin.mp4?k={token()}")[0] == 200


class ClosedGate:
  allowed = False
  onroad = True
  reason = "comma too hot"


def test_nothing_while_too_hot(site):
  srv, _, _ = site
  srv.app.gate = ClosedGate()  # the comma is too hot: everything but the page itself is refused
  assert call(srv, "GET", f"/video/{ROUTE}/0-0/road.mp4?k={token()}")[0] == 409
  assert call(srv, "GET", f"/api/drives?k={token()}")[0] == 409
  assert call(srv, "GET", f"/hls/{ROUTE}.m3u8?k={token()}")[0] == 409
  assert call(srv, "POST", "/api/delete", {"route": ROUTE}, headers={"Cookie": f"{auth.COOKIE}={token()}"})[0] == 409
  _, _, raw = call(srv, "GET", f"/api/drives?k={token()}")
  assert "too hot" in json.loads(raw)["error"]
  assert call(srv, "GET", "/")[0] == 200


def test_keep_and_delete(site):
  srv, _, root = site
  cookie = {"Cookie": f"{auth.COOKIE}={token()}"}
  assert call(srv, "POST", "/api/keep", {"route": ROUTE, "from": 1, "to": 2, "keep": True})[0] == 401
  if xattrs_work(root):
    status, _, raw = call(srv, "POST", "/api/keep", {"route": ROUTE, "from": 1, "to": 2, "keep": True}, cookie)
    assert status == 200 and json.loads(raw)["changed"] == 2
    assert keep.is_kept(str(root / f"{ROUTE}--1")) and not keep.is_kept(str(root / f"{ROUTE}--0"))
    call(srv, "POST", "/api/keep", {"route": ROUTE, "from": 2, "to": 2, "keep": False}, cookie)
    assert not keep.is_kept(str(root / f"{ROUTE}--2"))
  (root / f"{ROUTE}--2" / "rlog.lock").write_bytes(b"")
  status, _, raw = call(srv, "POST", "/api/delete", {"route": ROUTE, "from": 0, "to": 2}, cookie)
  assert status == 200 and json.loads(raw) == {"ok": True, "removed": 2, "skipped": 1}
  assert sorted(p.name for p in root.iterdir() if p.name.startswith(ROUTE)) == [f"{ROUTE}--2"]


def test_library_skips_other_folders(tmp_path):
  fx.make_segment(str(tmp_path), f"{ROUTE}--0", frames=20)
  os.makedirs(tmp_path / "boot")
  (tmp_path / "crash").write_text("x")
  lib = Library(str(tmp_path))
  assert [d.route for d in lib.drives()] == [ROUTE]
  assert lib.segment_path("../etc--1") is None and lib.segment_path(f"{ROUTE}--0") is not None


def test_starts_with_storage_full(tmp_path):
  class FullParams(FakeParams):
    def put(self, k, v):
      raise OSError(28, "No space left on device")
  srv = server.serve(log_root=str(tmp_path), host="127.0.0.1", port=0, params=FullParams())
  srv.server_close()


def test_drive_order_and_empty_folders(tmp_path):
  fx.make_segment(str(tmp_path), "0000000a--1111111111--0", frames=20, seed=1)
  fx.make_segment(str(tmp_path), "0000000b--2222222222--0", frames=20, seed=2)
  os.utime(tmp_path / "0000000b--2222222222--0" / "fcamera.hevc", (1000, 1000))  # clock was wrong at start-up
  os.makedirs(tmp_path / "0000000c--3333333333--0")  # empty minute folder
  drives = Library(str(tmp_path)).drives()
  assert [d.route for d in drives] == ["0000000b--2222222222", "0000000a--1111111111"]


def test_road_picture_from_log(tmp_path):
  import bz2
  from openpilot.sunnypilot.fork.footage import thumbs
  rng = __import__("random").Random(3)
  jpg = (b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x02\x00\x00\x01\x00\x01\x00\x00" + b"\xff\xdb\x00\x43\x00" + bytes(64) +
         b"\xff\xc0\x00\x11\x08\x00\x10\x00\x10\x03\x01\x22\x00\x02\x11\x01\x03\x11\x01" + b"\xff\xda\x00\x0c\x03\x01\x00\x02\x11\x03\x11\x00\x3f\x00" +
         bytes(rng.randrange(1, 0xFF) for _ in range(2000)) + b"\xff\xd9")
  noise = bytes(rng.randrange(256) for _ in range(300000)).replace(b"\xff\xd8\xff", b"\xff\xd8\x00")
  log = noise[:500] + b"\xff\xd8\xff\xe0\x00\x10JFIF" + noise[500:150000] + jpg + noise[150000:]
  seg = tmp_path / "r--0"
  seg.mkdir()
  (seg / "qlog.bz2").write_bytes(bz2.compress(log))
  assert thumbs.segment_thumbnail(str(seg)) == jpg
  old = thumbs.CHUNK
  try:
    thumbs.CHUNK = 777  # the picture is split across many pieces
    assert thumbs.qlog_thumbnail(str(seg / "qlog.bz2")) == jpg
  finally:
    thumbs.CHUNK = old
  (seg / "qlog.bz2").write_bytes(b"not a log")
  assert thumbs.qlog_thumbnail(str(seg / "qlog.bz2")) is None
