"""Camry fork camera sign reader (sign-reader branch): hold logic, model input mapping, screen view, schema."""
import json
import os
import re
from pathlib import Path

import numpy as np
from types import SimpleNamespace

from openpilot.common.constants import CV
from openpilot.sunnypilot.fork.sign_reader import inputs
from openpilot.sunnypilot.fork.sign_reader.display import STALE_TIME, sign_view
from openpilot.sunnypilot.fork.sign_reader.hold import CANDIDATE_TIMEOUT, STABLE_TIME, SignHold
from openpilot.sunnypilot.fork.tests.test_schema_fields import CAR_CAPNP, LOG_CAPNP, _struct_fields

FORK = Path(__file__).resolve().parents[1]
MODEL = FORK / "sign_reader" / "speed_limit_reader.mnn"
SERVICES = FORK.parents[1] / "cereal" / "services.py"
KPH = CV.KPH_TO_MS


def model_meta() -> dict:
  raw = MODEL.read_bytes()
  m = re.search(rb'\{"numbers": \[.*?\], "text": \[.*?\], "outputs": \[.*?\]\}', raw)
  assert m, "bizCode metadata not found in the model file"
  return json.loads(m.group(0))


class TestModelInputs:
  def test_model_outputs_the_reader_needs(self):
    outs = model_meta()["outputs"]
    assert {"nextFrameId", "nextMode", "speedLimit"} <= set(outs)

  def test_every_model_service_is_mapped_or_known_missing(self):
    meta = model_meta()
    for field in meta["numbers"] + meta["text"]:
      service, _ = inputs.split_field(field)
      assert service in inputs.SERVICE_MAP or service in inputs.MISSING_SERVICES, field

  def test_mapped_services_exist(self):
    text = SERVICES.read_text()
    for service in set(inputs.SERVICE_MAP.values()):
      assert f'"{service}"' in text, service

  def test_mapped_fields_exist_in_schema(self):
    log_text = LOG_CAPNP.read_text()
    structs = {"deviceMotion": _struct_fields(log_text, "DeviceMotion"),
               "gpsLocation": _struct_fields(log_text, "GpsLocationData"),
               "gpsLocationExternal": _struct_fields(log_text, "GpsLocationData"),
               "carState": _struct_fields(CAR_CAPNP.read_text(), "CarState")}
    meta = model_meta()
    for field in meta["numbers"] + meta["text"]:
      service, path = inputs.split_field(field)
      mapped = inputs.SERVICE_MAP.get(service)
      if mapped is None or path in ("alive", "age"):
        continue
      first = path.split(".")[0]
      assert first in structs[mapped], f"{field} -> {mapped}.{path}"
      if first == "orientationNED":
        assert path.split(".")[1] in _struct_fields(log_text, "XYZMeasurement")

  def test_read_values(self):
    sm = {
      "deviceMotion": SimpleNamespace(orientationNED=SimpleNamespace(z=1.5), inputsOK=True, sensorsOK=False),
      "carState": SimpleNamespace(vEgo=20.0),
      "gpsLocation": SimpleNamespace(hasFix=True),
    }
    fake = SimpleNamespace(alive={"deviceMotion": True, "gpsLocation": False},
                           recv_time={"gpsLocation": 90.0}, __getitem__=None)

    class SM(dict):
      alive = fake.alive
      recv_time = fake.recv_time
      valid = {}

    s = SM(sm)
    assert inputs.read_number(s, "livePose.orientationNED.z") == 1.5
    assert inputs.read_number(s, "livePose.alive") == 1.0
    assert inputs.read_number(s, "livePose.inputsOK") == 1.0
    assert inputs.read_number(s, "livePose.sensorsOK") == 0.0
    assert inputs.read_number(s, "gpsLocation.hasFix") == 1.0
    assert inputs.read_number(s, "gpsLocation.age", now=100.0) == 10.0
    assert inputs.read_number(s, "frogpilotCarState.vEgo") == 20.0
    assert inputs.read_number(s, "mapdOut.alive") == 0.0
    assert inputs.read_number(s, "mapdOut.wayId") == 0.0
    assert inputs.read_number(s, "somethingNew.value") == 0.0
    assert inputs.read_text(s, "mapdOut.roadName") == ""
    assert inputs.needed_services(["livePose.alive", "mapdOut.wayId", "frogpilotCarState.vEgo"]) == ["carState", "deviceMotion"]


def feed(hold, kph, t0, t1, dt=0.05):
  changed = []
  t = t0
  while t <= t1 + 1e-9:
    if hold.update(kph * KPH, t):
      changed.append(round(t, 2))
    t += dt
  return changed


class TestSignHold:
  def test_nothing_until_a_sign_is_read(self):
    h = SignHold()
    assert not h.update(0., 0.)
    assert h.state(0.)["kph"] == 0

  def test_needs_a_confirming_reading(self):
    h = SignHold()
    assert not h.update(80 * KPH, 0.)
    assert not h.update(80 * KPH, STABLE_TIME / 2)
    assert h.update(80 * KPH, STABLE_TIME)
    assert h.state(1.)["kph"] == 80

  def test_one_frame_misread_never_shows(self):
    h = SignHold()
    feed(h, 80, 0., 2.)
    assert not h.update(30 * KPH, 2.05)
    feed(h, 80, 2.1, 5.)
    assert h.state(5.)["kph"] == 80

  def test_gaps_between_readings_are_fine(self):
    h = SignHold()
    assert not h.update(100 * KPH, 0.)
    assert not h.update(0., 0.5)
    assert h.update(100 * KPH, 1.0)

  def test_first_reading_expires(self):
    h = SignHold()
    assert not h.update(60 * KPH, 0.)
    assert not h.update(60 * KPH, CANDIDATE_TIMEOUT + 0.1)
    assert h.update(60 * KPH, CANDIDATE_TIMEOUT + 0.11 + STABLE_TIME)

  def test_latest_sign_replaces_and_stays(self):
    h = SignHold()
    assert feed(h, 120, 0., 1.)
    assert feed(h, 80, 1.05, 2.)
    feed(h, 0, 2.05, 60.)  # nothing read for a minute: the last sign stays
    st = h.state(60.)
    assert st["kph"] == 80 and st["signs_read"] == 2

  def test_same_sign_again_is_not_a_change(self):
    h = SignHold()
    assert len(feed(h, 80, 0., 1.)) == 1
    assert feed(h, 80.6, 1.05, 3.) == []

  def test_out_of_range_ignored(self):
    h = SignHold()
    assert feed(h, 2, 0., 1.) == []
    assert feed(h, 250, 1., 2.) == []

  def test_units(self):
    h = SignHold()
    feed(h, 100, 0., 1.)
    st = h.state(1.)
    assert st["kph"] == 100 and st["mph"] == 62


class TestSignView:
  def test_reader_off(self):
    assert sign_view(None, 100., True) is None
    assert sign_view({"running": False, "updated": 100.}, 100., True) is None

  def test_reader_error_shows_bang(self):
    st = {"running": False, "error": "model failed to load", "updated": 100.}
    assert sign_view(st, 101., True) == type(sign_view(st, 101., True))("!", False)
    assert sign_view(st, 100. + STALE_TIME + 1, True) is None

  def test_stale_hidden(self):
    st = {"running": True, "updated": 100., "kph": 80, "mph": 50}
    assert sign_view(st, 100. + STALE_TIME + 1, True) is None
    assert sign_view(st, 101., True).text == "80"

  def test_no_sign_yet(self):
    v = sign_view({"running": True, "updated": 100., "kph": 0, "mph": 0}, 100., True)
    assert v.text == "--" and not v.has_sign

  def test_metric_and_imperial(self):
    st = {"running": True, "updated": 100., "kph": 120, "mph": 75}
    assert sign_view(st, 100., True).text == "120"
    assert sign_view(st, 100., False).text == "75"


def test_reader_runs_only_with_toggle_and_car_on():
  from openpilot.system.manager.process_config import fork_sign_reader
  class P:
    def __init__(self, on):
      self.on = on
    def get_bool(self, key):
      assert key == "ForkSignReader"
      return self.on
  assert fork_sign_reader(True, P(True), None)
  assert not fork_sign_reader(True, P(False), None)
  assert not fork_sign_reader(False, P(True), None)


def test_toggle_on_by_default_and_switched_on_once_for_old_installs():
  from openpilot.sunnypilot.fork.tests.test_defaults import _fork_defaults
  assert _fork_defaults()["ForkSignReader"] == ("BOOL", "1")
  manager = (FORK.parents[1] / "system" / "manager" / "manager.py").read_text()
  migration = manager.index('params.get_bool("ForkSignReaderDefaultOn")')
  assert migration < manager.index("# set unset params to their default value")
  assert 'params.put_bool("ForkSignReader", True' in manager


def test_sign_slot_fits_left_column():
  from openpilot.sunnypilot.fork.sign_reader import display as sd
  for width in (72, 92):  # side panel, and the column used with navigation
    cx, cy, d = sd.slot_geometry(0., 0., width)
    assert cx == width / 2 and d <= width - 2 * sd.SIDE_MARGIN
    assert cy - d / 2 >= 66 and cy + d / 2 <= 178  # below the driver icon, above the steering wheel


def test_reader_does_not_publish_or_touch_controls():
  src = (FORK / "sign_reader" / "reader.py").read_text()
  assert "PubMaster" not in src and "pm.send" not in src
  assert "requests" not in src and "urllib" not in src  # nothing downloaded or uploaded


def test_state_file_and_sign_log(tmp_path, monkeypatch):
  from openpilot.sunnypilot.fork.sign_reader import reader
  path = tmp_path / "state.json"
  reader.write_state({"running": True, "kph": 80}, str(path))
  assert json.loads(path.read_text())["kph"] == 80
  reader.log_sign({"time": "t", "kph": 80}, str(tmp_path / "log"))
  reader.log_sign({"time": "u", "kph": 60}, str(tmp_path / "log"))
  lines = (tmp_path / "log" / "signs.csv").read_text().splitlines()
  assert lines == ["time,kph", "t,80", "u,60"]


def test_vendored_runtime_present():
  mnn = FORK.parents[1] / "third_party" / "mnn_py"
  assert (mnn / "MNN" / "__init__.py").is_file()
  assert (mnn / "_mnncengine.cpython-312-aarch64-linux-gnu.so").is_file()
  assert any((mnn / "mnn.libs").iterdir())


def test_pauses_when_overheated():
  from openpilot.sunnypilot.fork.sign_reader.reader import overheated

  class Enum:  # like pycapnp: .raw, no __int__
    def __init__(self, raw):
      self.raw = raw

  assert not overheated(SimpleNamespace(thermalStatus=Enum(0)))
  assert overheated(SimpleNamespace(thermalStatus=Enum(2)))
  assert overheated(SimpleNamespace(thermalStatus=Enum(3)))
  log_text = LOG_CAPNP.read_text()
  assert "thermalStatus" in _struct_fields(log_text, "DeviceState")
  assert '"deviceState"' in SERVICES.read_text()


def test_reader_stopping_never_blocks_engagement():
  src = (FORK.parents[1] / "selfdrive" / "selfdrived" / "selfdrived.py").read_text()
  m = re.search(r"self\.ignored_processes = \{([^}]*)\}", src)
  assert m and "'fork_sign_reader'" in m.group(1)
  pc = (FORK.parents[1] / "system" / "manager" / "process_config.py").read_text()
  assert 'PythonProcess("fork_sign_reader"' in pc


def test_status_trail(tmp_path):
  from openpilot.sunnypilot.fork.sign_reader import reader
  reader.status("starting", str(tmp_path))
  reader.status("model loaded", str(tmp_path))
  lines = (tmp_path / "status.txt").read_text().splitlines()
  assert lines[0].endswith("starting") and lines[1].endswith("model loaded")


def test_camera_frame_is_a_memoryview_in_openpilot_1():
  from openpilot.sunnypilot.fork.sign_reader.reader import frame_array
  import numpy as np
  raw = bytearray(range(256)) * 4
  arr = frame_array(SimpleNamespace(data=memoryview(raw)))
  assert arr.dtype == np.uint8 and arr.size == len(raw) and arr[255] == 255
  py = (FORK.parents[2] / "msgq_repo" / "msgq" / "visionipc" / "visionipc_py.cc")
  if py.exists():  # the binding the device uses
    assert "def data(self) -> memoryview" in py.read_text()
  assert "buf.data.size" not in (FORK / "sign_reader" / "reader.py").read_text()


class TestDebug:
  OUTS = {n: i for i, n in enumerate(["frameId", "mode", "nextFrameId", "nextMode", "signAgreement", "signSpeedLimit",
                                      "speedLimit", "heldSignConfidence", "heldSignLeft", "heldSignTop", "heldSignRight",
                                      "heldSignBottom"])}

  def state(self, agreement=0., sign_kph=0., posted_kph=0., conf=0., box=(0., 0., 0., 0.)):
    import numpy as np
    s = np.zeros(len(self.OUTS), np.float32)
    s[self.OUTS["signAgreement"]] = agreement
    s[self.OUTS["signSpeedLimit"]] = sign_kph * KPH
    s[self.OUTS["speedLimit"]] = posted_kph * KPH
    s[self.OUTS["heldSignConfidence"]] = conf
    for n, v in zip(("heldSignLeft", "heldSignTop", "heldSignRight", "heldSignBottom"), box, strict=True):
      s[self.OUTS[n]] = v
    return s

  def test_display_limit_prefers_posted_then_confident_candidate(self):
    from openpilot.sunnypilot.fork.sign_reader.hold import display_limit
    lim, src = display_limit(self.OUTS, self.state(agreement=0.9, sign_kph=80, posted_kph=100))
    assert round(lim / KPH) == 100 and src == "posted"
    lim, src = display_limit(self.OUTS, self.state(agreement=0.9, sign_kph=80))
    assert round(lim / KPH) == 80 and src == "candidate"
    assert display_limit(self.OUTS, self.state(agreement=0.3, sign_kph=80)) == (0., "")

  def test_per_second_log_and_summary(self, tmp_path, capsys):
    from openpilot.sunnypilot.fork.sign_reader.debug import SignDebug
    d = SignDebug(str(tmp_path))
    t = 0.
    for _ in range(20):  # 2 s at 10 runs/s
      d.add(t, self.OUTS, self.state(agreement=0.7, sign_kph=80, conf=0.5), 25.0, True)
      t += 0.1
    d.add(t + 1.0, self.OUTS, self.state(), 25.0, True)
    rows = (tmp_path / "debug.csv").read_text().splitlines()
    assert rows[0].startswith("time,speed_kph,runs,sign_kph")
    assert len(rows) >= 3 and ",90," in rows[1] and ",80,50,0.7,0.5," in rows[1]
    import importlib.util
    spec = importlib.util.spec_from_file_location("dbg", FORK.parents[2] / "tools" / "fork" / "sign_reader_debug.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.main(str(tmp_path))
    out = capsys.readouterr().out
    assert "80:" in out and "moving >= 20 km/h" in out

  def test_crop_png(self, tmp_path):
    import numpy as np
    import zlib
    from openpilot.sunnypilot.fork.sign_reader.debug import SignDebug, png_gray
    w, h, stride = 64, 48, 64
    frame = np.arange(stride * h * 3 // 2, dtype=np.uint32).astype(np.uint8)
    d = SignDebug(str(tmp_path))
    name = d.maybe_crop(10., self.OUTS, self.state(conf=0.8, sign_kph=60, box=(20., 10., 30., 20.)), frame, w, h, stride)
    assert name and "_60kph_" in name and name.endswith("pct.png")
    data = (tmp_path / "crops" / name).read_bytes()
    assert data.startswith(b"\x89PNG") and b"IEND" in data
    assert d.maybe_crop(11., self.OUTS, self.state(conf=0.8, box=(20., 10., 30., 20.)), frame, w, h, stride) is None  # rate limit
    assert d.maybe_crop(20., self.OUTS, self.state(conf=0.0, box=(20., 10., 30., 20.)), frame, w, h, stride) is None  # no sign held
    png = png_gray(np.zeros((3, 4), np.uint8))
    idat = png[png.index(b"IDAT") + 4:png.index(b"IEND") - 8]
    assert zlib.decompress(idat) == (b"\x00" + b"\x00" * 4) * 3


def test_numbers_are_always_km_h():
  from openpilot.sunnypilot.fork.sign_reader.hold import as_kph_sign
  for kph in (40, 60, 80, 100, 120):
    assert round(as_kph_sign(kph * KPH) / KPH) == kph            # read as km/h already: unchanged
  for number in (60, 80, 100, 120):                              # model took a bare "120" as 120 mph
    assert round(as_kph_sign(number / 2.2369363) / KPH) == number


# --- comma four frames scaled to the comma 3X view (geometry.py) ---

def _nv12(w, h, y_val=0, uv_val=128):
  f = np.full(w * h * 3 // 2, uv_val, np.uint8)
  f[:w * h] = y_val
  return f


def test_geometry_passes_3x_frames_through():
  from openpilot.sunnypilot.fork.sign_reader.geometry import FrameGeometry
  f = _nv12(1928, 1208)
  out = FrameGeometry().to_3x_frame(f, 1928, 1208, 1928, 1928 * 1208)
  assert out[0] is f and out[1:] == (1928, 1208, 1928, 1928 * 1208)


def test_geometry_scales_comma_four_frame_to_3x():
  from openpilot.sunnypilot.fork.sign_reader.geometry import FrameGeometry, TARGET_FOCAL, FOUR_FOCAL
  w, h = 1344, 760
  f = _nv12(w, h)
  y = f[:w * h].reshape(h, w)
  # a bright square right of the optical centre, as a sign would be
  y[300:320, 900:920] = 255
  out, ow, oh, stride, uv = FrameGeometry().to_3x_frame(f, w, h, w, w * h)
  assert (ow, oh, stride, uv) == (1928, 1208, 1928, 1928 * 1208)
  assert out.size == 1928 * 1208 * 3 // 2
  oy = out[:1928 * 1208].reshape(1208, 1928)
  ys, xs = np.nonzero(oy == 255)
  zoom = TARGET_FOCAL / FOUR_FOCAL
  # about 2.3 times bigger, same angle from the centre
  assert abs((xs.max() - xs.min() + 1) - 20 * zoom) <= 2
  assert abs(xs.mean() - (1928 / 2 + (910 - w / 2) * zoom)) <= 2
  assert abs(ys.mean() - (1208 / 2 + (310 - h / 2) * zoom)) <= 2
  assert (out[1928 * 1208:] == 128).all()


def test_geometry_reads_stride_and_uv_offset():
  from openpilot.sunnypilot.fork.sign_reader.geometry import FrameGeometry
  w, h, stride, uv_offset = 1344, 760, 1408, 1408 * 768
  f = np.zeros(uv_offset + stride * h // 2, np.uint8)
  f[:stride * h].reshape(h, stride)[:, :w] = 50
  f[uv_offset:uv_offset + stride * h // 2] = 90
  out, *_ = FrameGeometry().to_3x_frame(f, w, h, stride, uv_offset)
  assert (out[:1928 * 1208] == 50).all() and (out[1928 * 1208:] == 90).all()


def test_reader_feeds_model_the_3x_view():
  src = open(os.path.join(os.path.dirname(__file__), "..", "sign_reader", "reader.py")).read()
  assert "geometry.to_3x_frame(frame_array(buf)" in src
  assert "context = np.array([client.frame_id, width, height, stride, uv_offset," in src


# --- map speed limit fallback (ForkSignMapFallback) ---

class _Resolver:
  def __init__(self, limit=0., valid=False, last=0., last_valid=False):
    self.speedLimit, self.speedLimitValid, self.speedLimitLast, self.speedLimitLastValid = limit, valid, last, last_valid


def test_map_limit_ms():
  from openpilot.sunnypilot.fork.sign_reader.display import map_limit_ms
  assert map_limit_ms(None) == 0
  assert map_limit_ms(_Resolver(25., True)) == 25.
  assert map_limit_ms(_Resolver(0., False, 22., True)) == 22.
  assert map_limit_ms(_Resolver(25., False)) == 0


def test_slot_chooser():
  from openpilot.sunnypilot.fork.sign_reader.display import SignView, SlotChooser
  c = SlotChooser()
  none_yet = SignView("--", False)
  assert c.pick(None, 80, 0., True) is None                       # reader off: stock indicator
  assert c.pick(none_yet, 0, 1., True) == none_yet                 # nothing known
  assert c.pick(none_yet, 80, 2., True) == SignView("80", True, from_map=True)    # map before any sign
  assert c.pick(none_yet, 80, 2., False) == none_yet               # fallback off
  assert c.pick(SignView("120", True), 80, 3., True) == SignView("120", True)  # camera sign read after the map limit
  assert c.pick(SignView("120", True), 80, 4., True) == SignView("120", True)
  assert c.pick(SignView("120", True), 60, 5., True) == SignView("60", True, from_map=True)   # map changed after the sign: new road
  assert c.pick(SignView("100", True), 60, 6., True) == SignView("100", True)  # new sign read
  assert c.pick(SignView("100", True), 0, 7., True) == SignView("100", True)   # map lost
  assert c.pick(SignView("!", False), 0, 8., True) == SignView("!", False)
  assert c.pick(SignView("!", False), 70, 9., True) == SignView("70", True, from_map=True)    # reader stuck: map still helps


def test_slot_chooser_uses_reader_seen_time():
  from openpilot.sunnypilot.fork.sign_reader.display import SignView, SlotChooser
  c = SlotChooser()
  assert c.pick(SignView("--", False), 80, 5., True) == SignView("80", True, from_map=True)
  assert c.pick(SignView("120", True, seen=6.), 80, 6.5, True) == SignView("120", True)
  assert c.pick(SignView("120", True, seen=6.), 100, 8., True) == SignView("100", True, from_map=True)  # map changed: new road
  # the camera reads the same 120 sign again: that's newer than the map change
  assert c.pick(SignView("120", True, seen=9.), 100, 9.5, True) == SignView("120", True)


def test_slot_chooser_new_drive_same_sign_value():
  from openpilot.sunnypilot.fork.sign_reader.display import SignView, SlotChooser
  c = SlotChooser()
  assert c.pick(SignView("120", True), 0, 1., True) == SignView("120", True)
  # next drive: reader starts over with no sign, map known
  assert c.pick(SignView("--", False), 80, 50., True) == SignView("80", True, from_map=True)
  # first camera sign of the new drive has the same value as last drive's: it must still win over the map
  assert c.pick(SignView("120", True), 80, 51., True) == SignView("120", True)


def test_hold_reports_when_sign_last_seen():
  h = SignHold()
  ms = 120 / 3.6
  h.update(ms, 0.)
  h.update(ms, 0.5)
  assert h.state(0.5)["seen"] == 0.5
  h.update(ms, 20.)
  assert h.state(20.)["seen"] == 20.
  assert sign_view(h.state(20.), 20., True).seen == 20.


# --- our own Kuwait sign model (kuwait/, ForkSignOwnModel) ---

def _scene_with_sign(value: int, cx: int, cy: int, d: int):
  """A comma four NV12 frame with a round red-ring speed sign drawn into it."""
  from PIL import Image, ImageDraw, ImageFont
  w, h = 1344, 760
  img = Image.new("RGB", (w, h), (150, 180, 220))
  dr = ImageDraw.Draw(img)
  dr.rectangle([0, 380, w, h], fill=(90, 90, 90))
  dr.ellipse([cx - d // 2, cy - d // 2, cx + d // 2, cy + d // 2], fill=(210, 25, 35))
  r = d * 0.39
  dr.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(240, 240, 235))
  f = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", int(d * (0.36 if value >= 100 else 0.44)))
  dr.text((cx, cy), str(value), font=f, fill=(10, 10, 10), anchor="mm")
  a = np.asarray(img).astype(np.float32)
  y = 0.299 * a[..., 0] + 0.587 * a[..., 1] + 0.114 * a[..., 2]
  u = (a[..., 2] - y) * 0.564 + 128
  v = (a[..., 0] - y) * 0.713 + 128
  uv = np.stack([u[::2, ::2], v[::2, ::2]], axis=-1)
  return np.concatenate([np.clip(y, 0, 255).astype(np.uint8).ravel(), np.clip(uv, 0, 255).astype(np.uint8).ravel()])


def test_ring_finder_finds_the_sign():
  import pytest
  pytest.importorskip("PIL")
  from openpilot.sunnypilot.fork.sign_reader.kuwait.ringfind import RingFinder
  frame = _scene_with_sign(80, 1000, 260, 60)
  rings = RingFinder().find(frame, 1344, 760, 1344, 1344 * 760)
  assert rings and abs(rings[0][0] - 1000) < 8 and abs(rings[0][1] - 260) < 8
  assert 22 <= rings[0][2] <= 36


def test_ring_finder_empty_frame():
  from openpilot.sunnypilot.fork.sign_reader.kuwait.ringfind import RingFinder
  f = np.full(1344 * 760 * 3 // 2, 128, np.uint8)
  assert RingFinder().find(f, 1344, 760, 1344, 1344 * 760) == []


def test_kuwait_engine_reads_a_clear_sign():
  import pytest
  pytest.importorskip("PIL")
  from openpilot.sunnypilot.fork.sign_reader.kuwait.engine import OUTPUTS, KuwaitSignEngine
  eng = KuwaitSignEngine()
  right = 0
  for value in (40, 60, 80, 100, 120):
    limit, state = eng.look(_scene_with_sign(value, 1050, 250, 64), 1344, 760, 1344, 1344 * 760)
    assert round(limit * 3.6) in (0, value), (value, state)   # never a wrong number; unsure reads show nothing
    if limit:
      right += 1
      assert state[OUTPUTS["heldSignConfidence"]] >= 0.95
  assert right >= 4


def test_kuwait_engine_shows_nothing_without_a_sign():
  from openpilot.sunnypilot.fork.sign_reader.kuwait.engine import KuwaitSignEngine
  rng = np.random.default_rng(1)
  f = np.concatenate([rng.integers(0, 255, 1344 * 760, dtype=np.uint8), np.full(1344 * 760 // 2, 128, np.uint8)])
  limit, _ = KuwaitSignEngine().look(f, 1344, 760, 1344, 1344 * 760)
  assert limit == 0


def test_kuwait_model_is_its_own_switch():
  src = open(os.path.join(os.path.dirname(__file__), "..", "sign_reader", "reader.py")).read()
  assert 'if Params().get_bool("ForkSignOwnModel"):' in src and "return _run_kuwait()" in src
  keys = open(os.path.join(os.path.dirname(__file__), "..", "..", "..", "common", "params_keys.h")).read()
  assert '{"ForkSignOwnModel", {PERSISTENT | BACKUP, BOOL, "1"}}' in keys


def test_digit_weights_shipped():
  from openpilot.sunnypilot.fork.sign_reader.kuwait.classifier import WEIGHTS, DigitReader
  from openpilot.sunnypilot.fork.sign_reader.kuwait.features import FEATURE_LEN
  assert os.path.getsize(WEIGHTS) < 8_000_000
  r = DigitReader()
  assert r.mean.shape == (FEATURE_LEN,)


def test_map_number_is_marked_for_the_orange_ring():
  from openpilot.sunnypilot.fork.sign_reader.display import SignView, SlotChooser
  c = SlotChooser()
  assert c.pick(SignView("--", False), 80, 1., True).from_map
  assert not c.pick(SignView("120", True, seen=2.), 80, 2., True).from_map
  src = open(os.path.join(os.path.dirname(__file__), "..", "..", "..", "selfdrive", "ui", "sunnypilot", "mici", "onroad",
                          "sign_display.py")).read()
  assert "ORANGE if view.from_map else RED" in src


# --- Kuwait and GCC offline maps (ForkGccMaps) ---

class _P:
  def __init__(self, **kv):
    self.d = dict(kv)

  def get_bool(self, k):
    return bool(self.d.get(k))

  def get(self, k):
    return self.d.get(k)

  def put(self, k, v):
    self.d[k] = v

  def put_bool(self, k, v):
    self.d[k] = bool(v)

  def remove(self, k):
    self.d.pop(k, None)


def test_gcc_maps_requests_kuwait_and_gcc(tmp_path):
  from openpilot.sunnypilot.fork.gcc_maps import NATIONS, GccMaps
  asked = []
  p, mem = _P(ForkGccMaps=True), _P()
  g = GccMaps()
  assert g.tick(p, mem, str(tmp_path), asked.append, now=0., wall=1e9, is_online=lambda: True)
  assert asked == [NATIONS] and "KW" in NATIONS and "SA" in NATIONS
  assert p.d["OsmLocal"] and p.d["OsmLocationName"] == "KW"
  # nothing arrived yet (no internet): asks again only after the retry gap
  assert not g.tick(p, mem, str(tmp_path), asked.append, now=60., wall=1e9 + 60, is_online=lambda: True)
  assert g.tick(p, mem, str(tmp_path), asked.append, now=700., wall=1e9 + 700, is_online=lambda: True)


def test_gcc_maps_waits_while_downloading_and_when_current(tmp_path):
  from openpilot.sunnypilot.fork.gcc_maps import NATIONS, GccMaps
  asked = []
  (tmp_path / "offline" / "x").mkdir(parents=True)
  (tmp_path / "offline" / "x" / "tile").write_bytes(b"1")
  p = _P(ForkGccMaps=True, OsmLocal=True, OsmLocationName="KW", OsmDownloadedDate=str(1e9), ForkGccMapsNations=",".join(NATIONS))
  g = GccMaps()
  assert not g.tick(p, _P(), str(tmp_path), asked.append, now=0., wall=1e9 + 86400, is_online=lambda: True)         # current: nothing to do
  assert g.tick(p, _P(), str(tmp_path), asked.append, now=0., wall=1e9 + 31 * 86400, is_online=lambda: True)       # a month old: refresh
  p2 = _P(ForkGccMaps=True, OSMDownloadProgress={"total_files": 10, "downloaded_files": 3})
  assert not GccMaps().tick(p2, _P(), str(tmp_path), asked.append, now=0., wall=1e9, is_online=lambda: True)      # mid-download: leave it
  assert not GccMaps().tick(_P(), _P(), str(tmp_path), asked.append)                      # switched off


def test_mapd_manager_calls_gcc_maps():
  src = open(os.path.join(os.path.dirname(__file__), "..", "..", "mapd", "mapd_manager.py")).read()
  assert "gcc_maps.tick(params, mem_params, Paths.mapd_root(), request_refresh_osm_location_data)" in src


def test_gcc_maps_waits_for_internet(tmp_path):
  from openpilot.sunnypilot.fork.gcc_maps import NATIONS, GccMaps
  asked, net = [], [False]
  p, g = _P(ForkGccMaps=True), GccMaps()
  assert not g.tick(p, _P(), str(tmp_path), asked.append, now=0., wall=1e9, is_online=lambda: net[0])
  assert asked == [] and "ForkGccMapsNations" not in p.d       # offline: mapd would drop it, so nothing asked
  net[0] = True
  assert not g.tick(p, _P(), str(tmp_path), asked.append, now=60., wall=1e9, is_online=lambda: net[0])
  assert g.tick(p, _P(), str(tmp_path), asked.append, now=130., wall=1e9, is_online=lambda: net[0])
  assert asked == [NATIONS]
