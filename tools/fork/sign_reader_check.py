#!/usr/bin/env python3
"""
Camry fork: why isn't the speed sign reader showing anything? Read-only check, run on the comma over SSH:
  cd /data/openpilot && PYTHONPATH=/data/openpilot python3 tools/fork/sign_reader_check.py
Best run with the car ON (the reader only runs then). Prints one line per check; changes nothing.
"""
import glob
import hashlib
import json
import os
import sys
import time
import traceback

OK, BAD, INFO = "OK  ", "FAIL", "    "


def say(tag, msg):
  print(f"[{tag}] {msg}", flush=True)


def main():
  repo = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
  os.chdir(repo)
  say(INFO, f"repo {repo}, commit {os.popen('git log -1 --format=%h').read().strip()}")

  from openpilot.common.params import Params
  p = Params()
  on = p.get_bool("ForkSignReader")
  say(OK if on else BAD, f"toggle ForkSignReader = {on}  (one-time switch-on done: {p.get_bool('ForkSignReaderDefaultOn')})")
  onroad = not p.get_bool("IsOffroad")
  say(INFO, f"car on (not IsOffroad) = {onroad}" + ("" if onroad else "  -> the reader only runs while the car is on"))

  from openpilot.sunnypilot.fork.sign_reader import reader_paths
  model = os.path.join(repo, "openpilot/sunnypilot/fork/sign_reader/speed_limit_reader.mnn")
  if os.path.isfile(model):
    with open(model, "rb") as f:
      head = f.read(200)
      digest = hashlib.sha256(head + f.read()).hexdigest()
    lfs_pointer = head.startswith(b"version https://git-lfs")
    good = digest.startswith("ae5a41d22a81")
    say(OK if good else BAD, f"model file {os.path.getsize(model)} bytes, sha256 {digest[:12]}" +
        ("  (git-lfs pointer, not the model!)" if lfs_pointer else "" if good else "  (unexpected content)"))
  else:
    say(BAD, f"model file missing: {model}")
  so = glob.glob(os.path.join(repo, "openpilot/third_party/mnn_py/_mnncengine*.so"))
  say(OK if so else BAD, f"MNN runtime library: {os.path.basename(so[0]) if so else 'missing'}")

  try:
    from openpilot.sunnypilot.fork.sign_reader import reader
    say(OK, "reader module imports")
  except Exception:
    say(BAD, "reader module import failed:\n" + traceback.format_exc())
    return

  try:
    t = time.monotonic()
    MNN, modes, meta = reader.load_model()
    say(OK, f"MNN {getattr(MNN, 'version', lambda: '?')()} and model load in {time.monotonic() - t:.1f} s, outputs: {meta['outputs']}")
  except Exception:
    say(BAD, "MNN or model load failed:\n" + traceback.format_exc())
    MNN = None

  if MNN is not None:
    try:
      import numpy as np
      w, h = 1928, 1208
      stride, uv_off = w, w * h
      frame = reader.frame_array(type("Buf", (), {"data": memoryview(bytearray(uv_off + uv_off // 2))})())  # like VisionBuf
      outs = {n: i for i, n in enumerate(meta["outputs"])}
      state = np.zeros(len(outs), np.float32)
      text = np.frombuffer("\0".join("" for _ in meta["text"]).encode(), np.uint8)
      ctx = np.array([0, w, h, stride, uv_off, *([0.] * len(meta["numbers"])), *state], np.float32)
      t = time.monotonic()
      res = modes[0].forward([MNN.expr.const(frame, [frame.size], MNN.expr.NCHW, MNN.expr.uint8),
                              MNN.expr.const(text, [max(text.size, 1)], MNN.expr.NCHW, MNN.expr.uint8),
                              MNN.expr.const(ctx, [ctx.size], MNN.expr.NCHW, MNN.expr.float)])[0].read()
      say(OK, f"model ran on a blank frame in {time.monotonic() - t:.2f} s, speedLimit={float(res[outs['speedLimit']]):.1f}")
    except Exception:
      say(BAD, "model run on a blank frame failed:\n" + traceback.format_exc())

  if MNN is not None and onroad:
    try:
      import numpy as np
      from msgq.visionipc import VisionIpcClient
      from openpilot.cereal.visionipc import VisionStreamType
      client = VisionIpcClient("camerad", VisionStreamType.VISION_STREAM_NARROW_ROAD, True)
      t0 = time.monotonic()
      while not client.connect(False) and time.monotonic() - t0 < 5:
        time.sleep(0.1)
      buf = client.recv(2000) if client.is_connected() else None
      if buf is None:
        say(BAD, "no road camera frame in 5 s")
      else:
        frame = reader.frame_array(buf)
        outs = {n: i for i, n in enumerate(meta["outputs"])}
        state = np.zeros(len(outs), np.float32)
        text = np.frombuffer("\0".join("" for _ in meta["text"]).encode(), np.uint8)
        ctx = np.array([client.frame_id, buf.width, buf.height, buf.stride, buf.uv_offset,
                        *([0.] * len(meta["numbers"])), *state], np.float32)
        t = time.monotonic()
        modes[0].forward([MNN.expr.const(frame, [frame.size], MNN.expr.NCHW, MNN.expr.uint8),
                          MNN.expr.const(text, [max(text.size, 1)], MNN.expr.NCHW, MNN.expr.uint8),
                          MNN.expr.const(ctx, [ctx.size], MNN.expr.NCHW, MNN.expr.float)])[0].read()
        say(OK, f"model ran on a live road camera frame {buf.width}x{buf.height} in {time.monotonic() - t:.2f} s")
    except Exception:
      say(BAD, "live camera frame test failed:\n" + traceback.format_exc())

  try:
    import openpilot.cereal.messaging as messaging
    sock = messaging.sub_sock("managerState", timeout=3000)
    msg = messaging.recv_one(sock)
    if msg is None:
      say(INFO, "no managerState in 3 s (is openpilot running?)")
    else:
      procs = {pr.name: pr for pr in msg.managerState.processes}
      pr = procs.get("fork_sign_reader")
      if pr is None:
        say(BAD, "manager doesn't list fork_sign_reader (old build running? reboot after updating)")
      else:
        say(OK if pr.running or not pr.shouldBeRunning else BAD,
            f"manager: fork_sign_reader shouldBeRunning={pr.shouldBeRunning} running={pr.running} exitCode={pr.exitCode}")
  except Exception:
    say(INFO, "couldn't read managerState:\n" + traceback.format_exc())

  path = reader_paths.STATE_PATH
  if os.path.exists(path):
    with open(path) as f:
      st = json.load(f)
    age = time.monotonic() - float(st.get("updated", 0))
    say(INFO, f"screen state ({age:.0f} s old): {st}")
  else:
    say(INFO, f"no screen state file {path} (reader hasn't run since boot)")

  status = os.path.join(reader_paths.LOG_DIR, "status.txt")
  if os.path.exists(status):
    with open(status) as f:
      lines = f.read().splitlines()[-15:]
    say(INFO, "reader status trail (last lines):\n  " + "\n  ".join(lines))
  else:
    say(INFO, f"no {status} yet (written by the reader from this update on)")
  signs = os.path.join(reader_paths.LOG_DIR, "signs.csv")
  say(INFO, f"signs read so far: {max(0, sum(1 for _ in open(signs)) - 1) if os.path.exists(signs) else 0}")


if __name__ == "__main__":
  sys.exit(main())
