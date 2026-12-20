#!/usr/bin/env python3
"""
Camry fork: camera speed limit sign reader (param ForkSignReader, off by default). Display only.

Runs FrogPilot's sign model (see NOTICE.md) on the road camera while the car is on, and keeps the latest posted limit
(hold.py) in a small file in RAM that the driving screen draws (selfdrive/ui/sunnypilot/mici/onroad/sign_display.py).
Reading pauses while the comma reports overheating (deviceState.thermalStatus overheated or critical).
It does not publish to cereal, so nothing in controls, the planner or cruise can see it. Each new sign is also appended
to a small CSV on the comma, to check the reader against real signs. Nothing is uploaded or downloaded.
"""
import csv
import json
import os
import sys
import time
import traceback

import numpy as np

from openpilot.common.gps import get_gps_location_service
from openpilot.common.params import Params
from openpilot.common.realtime import set_core_affinity
from openpilot.common.swaglog import cloudlog
from openpilot.sunnypilot.fork.sign_reader.debug import SignDebug
from openpilot.sunnypilot.fork.sign_reader.geometry import FrameGeometry
from openpilot.sunnypilot.fork.sign_reader.hold import SignHold, display_limit
from openpilot.sunnypilot.fork.sign_reader.inputs import needed_services, read_number, read_text
from openpilot.sunnypilot.fork.sign_reader.reader_paths import LOG_DIR, STATE_PATH

MODEL_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "speed_limit_reader.mnn")
MNN_DIR = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "third_party", "mnn_py"))
HEARTBEAT = 2.0  # s between state file rewrites with no new sign, so the screen can tell the reader is alive
CORE = 6         # same core FrogPilot uses; the process also runs at idle priority
OVERHEATED = 2   # deviceState.thermalStatus: ok, warmDEPRECATED, overheated, critical


def overheated(device_state) -> bool:
  status = device_state.thermalStatus
  # pycapnp enum fields have no int() conversion (only .raw); see fork/thermal.py
  return int(getattr(status, "raw", status)) >= OVERHEATED


def status(line: str, log_dir: str = LOG_DIR) -> None:
  """Short start-up / error trail on the comma, for checking why the reader isn't showing anything."""
  try:
    os.makedirs(log_dir, exist_ok=True)
    path = os.path.join(log_dir, "status.txt")
    mode = "a" if os.path.exists(path) and os.path.getsize(path) < 64_000 else "w"
    with open(path, mode) as f:
      f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {line}\n")
  except OSError:
    pass


def idle_with_error(error: str) -> None:
  """Stay up (no crash loop) and keep telling the screen what went wrong."""
  status(f"STOPPED: {error}")
  while True:
    write_state({"running": False, "error": error, "updated": time.monotonic()})
    time.sleep(HEARTBEAT)


def frame_array(buf) -> np.ndarray:
  """The camera frame as a flat uint8 array, without a copy.

  In openpilot 1.0 VisionBuf.data is a memoryview (nanobind), not the numpy array FrogPilot's code expects; FrogPilot's
  buffer.data.size crashed here on the first frame, so the reader died as soon as the camera connected.
  """
  return np.frombuffer(buf.data, dtype=np.uint8)


def _rotate_crops(log_dir: str) -> None:
  """Keep the crops of this drive and the one before: crops -> crops.prev at each start."""
  import shutil
  crops, prev = os.path.join(log_dir, "crops"), os.path.join(log_dir, "crops.prev")
  try:
    if os.path.isdir(crops):
      shutil.rmtree(prev, ignore_errors=True)
      os.replace(crops, prev)
  except OSError:
    pass


def write_state(state: dict, path: str = STATE_PATH) -> None:
  tmp = f"{path}.tmp"
  with open(tmp, "w") as f:
    json.dump(state, f)
  os.replace(tmp, path)


def log_sign(row: dict, log_dir: str = LOG_DIR) -> None:
  try:
    os.makedirs(log_dir, exist_ok=True)
    path = os.path.join(log_dir, "signs.csv")
    new = not os.path.exists(path)
    with open(path, "a", newline="") as f:
      w = csv.DictWriter(f, fieldnames=list(row.keys()))
      if new:
        w.writeheader()
      w.writerow(row)
  except OSError:
    cloudlog.exception("fork sign reader: could not write sign log")


def load_model():
  if MNN_DIR not in sys.path:
    sys.path.insert(0, MNN_DIR)
  import MNN  # vendored runtime, python 3.12 aarch64
  runtime = MNN.nn.create_runtime_manager(({"backend": "CPU", "numThread": 1},))
  modes = [MNN.nn.load_module_from_file(MODEL_PATH, ["frame", "text", "context"], [mode], runtime_manager=runtime) for mode in ("0", "1")]
  meta = json.loads(modes[0].get_info()["bizCode"])
  return MNN, modes, meta


def main():
  try:
    set_core_affinity([CORE])
  except Exception:
    pass
  try:
    os.sched_setscheduler(0, os.SCHED_IDLE, os.sched_param(0))
  except (AttributeError, OSError):
    pass

  status("starting")
  try:
    _run()
  except Exception as e:
    # anything that goes wrong before or while reading: no crash loop, a "!" on screen and the traceback in status.txt
    cloudlog.exception("fork sign reader: stopped on an error")
    status("stopped on an error:\n" + traceback.format_exc())
    idle_with_error(f"{type(e).__name__}: {e}"[:160])


def _run():
  if Params().get_bool("ForkSignOwnModel"):
    return _run_kuwait()
  import openpilot.cereal.messaging as messaging
  from msgq.visionipc import VisionIpcClient
  from openpilot.cereal.visionipc import VisionStreamType  # openpilot 1.0: not in msgq.visionipc any more

  try:
    MNN, modes, meta = load_model()
  except Exception as e:
    # don't crash-loop (manager would restart it every few seconds): say so on screen state and idle
    cloudlog.exception("fork sign reader: model or MNN runtime failed to load")
    status("model load failed:\n" + traceback.format_exc())
    idle_with_error(f"model failed to load: {type(e).__name__}")
  status("model loaded")
  numbers, texts = meta["numbers"], meta["text"]
  outputs = {name: i for i, name in enumerate(meta["outputs"])}
  for needed in ("nextFrameId", "nextMode", "speedLimit"):
    if needed not in outputs:
      cloudlog.error(f"fork sign reader: model has no {needed} output")
      idle_with_error(f"model has no {needed} output")

  gps_service = get_gps_location_service(Params())
  sm = messaging.SubMaster(sorted(set(needed_services(numbers + texts)) | {gps_service, "deviceState"}))

  hold = SignHold()
  write_state(hold.state(time.monotonic()))
  last_write = time.monotonic()

  client = VisionIpcClient("camerad", VisionStreamType.VISION_STREAM_NARROW_ROAD, True)
  while not client.connect(False):
    time.sleep(0.1)
  cloudlog.info("fork sign reader: connected to road camera")
  status("connected to road camera, reading")
  first_run = True
  _rotate_crops(LOG_DIR)
  debug = SignDebug(LOG_DIR)
  geometry = FrameGeometry()  # comma four frames -> comma 3X sized view (geometry.py)

  state = np.zeros(len(outputs), np.float32)
  while True:
    buf = client.recv(1000)
    sm.update(0)
    now = time.monotonic()

    # in Kuwait heat, never add load once the comma reports overheating: pause reading, keep showing the last sign
    hot = sm.seen["deviceState"] and overheated(sm["deviceState"])
    if buf is not None and not hot and client.frame_id >= state[outputs["nextFrameId"]]:
      try:
        frame, width, height, stride, uv_offset = geometry.to_3x_frame(frame_array(buf), buf.width, buf.height, buf.stride,
                                                                       buf.uv_offset)
        text = np.frombuffer("\0".join(read_text(sm, f) for f in texts).encode(), np.uint8)
        context = np.array([client.frame_id, width, height, stride, uv_offset,
                            *(read_number(sm, f, now) for f in numbers), *state], np.float32)

        frame_in = MNN.expr.const(frame, [frame.size], MNN.expr.NCHW, MNN.expr.uint8)
        text_in = MNN.expr.const(text, [text.size], MNN.expr.NCHW, MNN.expr.uint8)
        context_in = MNN.expr.const(context, [context.size], MNN.expr.NCHW, MNN.expr.float)
        mode = int(state[outputs["nextMode"]])
        state = modes[mode if mode in (0, 1) else 0].forward([frame_in, text_in, context_in])[0].read()
      except Exception as e:
        cloudlog.exception("fork sign reader: model run failed")
        status("model run failed:\n" + traceback.format_exc())
        idle_with_error(f"model run failed: {type(e).__name__}")
      if first_run:
        first_run = False
        status(f"first model run ok (camera {buf.width}x{buf.height}, model {width}x{height})")

      gps = sm[gps_service]
      fix = bool(sm.valid[gps_service] and getattr(gps, "hasFix", False))
      try:  # debug log and crops must never stop the reader
        debug.add(now, outputs, state, read_number(sm, "frogpilotCarState.vEgo"), fix)
        debug.maybe_crop(now, outputs, state, frame, width, height, stride)
      except Exception:
        cloudlog.exception("fork sign reader: debug log failed")

      limit, source = display_limit(outputs, state)
      if hold.update(limit, now):
        st = hold.state(time.monotonic())
        write_state(st)
        last_write = now
        log_sign({
          "time": time.strftime("%Y-%m-%d %H:%M:%S"),
          "kph": st["kph"],
          "source": source,
          "speed_kph": round(read_number(sm, "frogpilotCarState.vEgo") * 3.6),
          "agreement": round(float(state[outputs["signAgreement"]]), 3) if "signAgreement" in outputs else "",
          "lat": round(gps.latitude, 5) if fix else "",
          "lon": round(gps.longitude, 5) if fix else "",
        })
        cloudlog.info(f"fork sign reader: new sign {st['kph']} km/h")

    if now - last_write > HEARTBEAT:
      write_state(hold.state(time.monotonic()))
      last_write = now


KUWAIT_EVERY = 6          # frames between looks (about 3 a second at the camera's 20 fps)
KUWAIT_EVERY_STOPPED = 40  # car standing still: about once every 2 s


def _run_kuwait():
  """Our own Kuwait sign model (kuwait/): red ring finder + digit reader, numpy only, no MNN."""
  import openpilot.cereal.messaging as messaging
  from msgq.visionipc import VisionIpcClient
  from openpilot.cereal.visionipc import VisionStreamType
  from openpilot.sunnypilot.fork.sign_reader.kuwait.engine import OUTPUTS, KuwaitSignEngine

  try:
    engine = KuwaitSignEngine()
  except Exception as e:
    cloudlog.exception("fork sign reader: Kuwait sign model failed to load")
    status("Kuwait model load failed:\n" + traceback.format_exc())
    idle_with_error(f"Kuwait model failed to load: {type(e).__name__}")
  status("Kuwait model loaded")

  gps_service = get_gps_location_service(Params())
  sm = messaging.SubMaster(["carState", "deviceState", gps_service])
  hold = SignHold()
  write_state(hold.state(time.monotonic()))
  last_write = time.monotonic()

  client = VisionIpcClient("camerad", VisionStreamType.VISION_STREAM_NARROW_ROAD, True)
  while not client.connect(False):
    time.sleep(0.1)
  status("connected to road camera, reading (Kuwait model)")
  _rotate_crops(LOG_DIR)
  debug = SignDebug(LOG_DIR)
  first_run, last_look = True, -1e9

  while True:
    buf = client.recv(1000)
    sm.update(0)
    now = time.monotonic()
    v_ego = sm["carState"].vEgo if sm.seen["carState"] else 0.
    every = KUWAIT_EVERY if v_ego > 1. else KUWAIT_EVERY_STOPPED
    hot = sm.seen["deviceState"] and overheated(sm["deviceState"])
    if buf is not None and not hot and client.frame_id - last_look >= every:
      last_look = client.frame_id
      try:
        frame = frame_array(buf)
        limit, state = engine.look(frame, buf.width, buf.height, buf.stride, buf.uv_offset, client.frame_id)
      except Exception as e:
        cloudlog.exception("fork sign reader: Kuwait model run failed")
        status("Kuwait model run failed:\n" + traceback.format_exc())
        idle_with_error(f"Kuwait model run failed: {type(e).__name__}")
      if first_run:
        first_run = False
        status(f"first Kuwait model run ok ({buf.width}x{buf.height}, {time.monotonic() - now:.3f} s)")

      gps = sm[gps_service]
      fix = bool(sm.valid[gps_service] and getattr(gps, "hasFix", False))
      try:  # debug log and crops must never stop the reader
        debug.add(now, OUTPUTS, state, v_ego, fix)
        debug.maybe_crop(now, OUTPUTS, state, frame, buf.width, buf.height, buf.stride)
      except Exception:
        cloudlog.exception("fork sign reader: debug log failed")

      if hold.update(limit, now):
        st = hold.state(time.monotonic())
        write_state(st)
        last_write = now
        log_sign({
          "time": time.strftime("%Y-%m-%d %H:%M:%S"),
          "kph": st["kph"],
          "source": "kuwait",
          "speed_kph": round(v_ego * 3.6),
          "agreement": round(float(state[OUTPUTS["signAgreement"]]), 3),
          "lat": round(gps.latitude, 5) if fix else "",
          "lon": round(gps.longitude, 5) if fix else "",
        })
        cloudlog.info(f"fork sign reader: new sign {st['kph']} km/h (Kuwait model)")

    if now - last_write > HEARTBEAT:
      write_state(hold.state(time.monotonic()))
      last_write = now


if __name__ == "__main__":
  main()
