"""Small synthetic recordings for the footage page tests (no ffmpeg or camera needed)."""
import os
import random

# real parameter sets from a 526x330 4:2:0 encode (same layout the comma's encoders write)
HEVC_VPS = bytes.fromhex("40010c01ffff01600000030090000003000003003f928090")
HEVC_SPS = bytes.fromhex("42010101600000030090000003000003003fa004220151d49964a924caf0168080000003008000000a04")
HEVC_PPS = bytes.fromhex("4401c172b46240")
H264_SPS = bytes.fromhex("674d4015d900842bea4c0440000003004000000a03c58b92")
H264_PPS = bytes.fromhex("68ebc3cb20")


def _payload(rng: random.Random, n: int) -> bytes:
  return bytes(rng.randrange(0x10, 0xFF) for _ in range(n))  # never forms a start code


def hevc_stream(frames: int = 40, gop: int = 20, slices: int = 1, seed: int = 0) -> bytes:
  rng = random.Random(seed)
  out = bytearray()
  for nal in (HEVC_VPS, HEVC_SPS, HEVC_PPS):
    out += b"\x00\x00\x00\x01" + nal
  for i in range(frames):
    t = 19 if i % gop == 0 else 1
    for s in range(slices):
      first = 0x80 if s == 0 else 0x00
      out += b"\x00\x00\x01" + bytes([t << 1, 0x01, first | 0x10]) + _payload(rng, rng.randrange(20, 400))
  return bytes(out)


def _pts_bytes(pts: int, marker: int = 0x21) -> bytes:
  return bytes([marker | ((pts >> 29) & 0x0E), (pts >> 22) & 0xFF, ((pts >> 14) & 0xFE) | 1, (pts >> 7) & 0xFF, ((pts << 1) & 0xFE) | 1])


def _packets(pid: int, payload: bytes, pusi: bool, cc: list[int]) -> bytes:
  out = bytearray()
  first = True
  while payload or first:
    chunk = payload[:184]
    payload = payload[184:]
    head = bytes([0x47, (0x40 if (pusi and first) else 0) | (pid >> 8), pid & 0xFF])
    if len(chunk) == 184:
      out += head + bytes([0x10 | cc[0]]) + chunk
    else:
      stuff = 184 - len(chunk)
      af = bytes([stuff - 1]) + (b"\x00" + b"\xff" * (stuff - 2) if stuff >= 2 else b"")
      out += head + bytes([0x30 | cc[0]]) + af + chunk
    cc[0] = (cc[0] + 1) & 15
    first = False
  return bytes(out)


def adts_frame(n: int, seed: int) -> bytes:
  body = bytes((seed * 7 + k) & 0x7F for k in range(n))
  length = 7 + n
  sri, ch = 8, 1  # 16 kHz mono, AAC LC
  return bytes([0xFF, 0xF1, (1 << 6) | (sri << 2) | (ch >> 2), ((ch & 3) << 6) | (length >> 11),
                (length >> 3) & 0xFF, ((length & 7) << 5) | 0x1F, 0xFC]) + body


def ts_stream(frames: int = 30, gop: int = 15, audio: bool = True, pts0: int = 900000, seed: int = 0) -> bytes:
  rng = random.Random(seed)
  pat = bytes([0x00, 0x00, 0xB0, 0x0D, 0x00, 0x01, 0xC1, 0x00, 0x00, 0x00, 0x01, 0xF0, 0x00, 0, 0, 0, 0])
  streams = b"\x1b\xe1\x00\xf0\x00" + (b"\x0f\xe1\x01\xf0\x00" if audio else b"")
  sec_len = 9 + len(streams) + 4
  pmt = bytes([0x00, 0x02, 0xB0, sec_len, 0x00, 0x01, 0xC1, 0x00, 0x00, 0xE1, 0x00, 0xF0, 0x00]) + streams + b"\x00" * 4
  out = bytearray(_packets(0, pat, True, [0]) + _packets(0x1000, pmt, True, [0]))
  vcc, acc = [0], [0]
  for i in range(frames):
    pts = pts0 + i * 4500
    es = b"\x00\x00\x00\x01\x09\xf0"  # access unit delimiter
    if i % gop == 0:
      es += b"\x00\x00\x00\x01" + H264_SPS + b"\x00\x00\x00\x01" + H264_PPS
      es += b"\x00\x00\x01\x65\x88" + _payload(rng, rng.randrange(50, 600))
    else:
      es += b"\x00\x00\x01\x41\x9a" + _payload(rng, rng.randrange(20, 300))
    pes = b"\x00\x00\x01\xe0\x00\x00\x80\x80\x05" + _pts_bytes(pts) + es
    out += _packets(0x100, pes, True, vcc)
    if audio and i % 2 == 0:
      a = adts_frame(40, i) + adts_frame(40, i + 1)
      pes = b"\x00\x00\x01\xc0" + (len(a) + 8).to_bytes(2, "big") + b"\x80\x80\x05" + _pts_bytes(pts) + a
      out += _packets(0x101, pes, True, acc)
  return bytes(out)


def make_segment(root: str, name: str, frames: int = 40, seed: int = 0, cabin: bool = True) -> str:
  path = os.path.join(root, name)
  os.makedirs(path, exist_ok=True)
  with open(os.path.join(path, "fcamera.hevc"), "wb") as f:
    f.write(hevc_stream(frames, seed=seed))
  with open(os.path.join(path, "ecamera.hevc"), "wb") as f:
    f.write(hevc_stream(frames, seed=seed + 100))
  if cabin:
    with open(os.path.join(path, "dcamera.hevc"), "wb") as f:
      f.write(hevc_stream(frames, seed=seed + 200))
  with open(os.path.join(path, "qcamera.ts"), "wb") as f:
    f.write(ts_stream(frames, seed=seed, pts0=900000 + seed * frames * 4500))
  with open(os.path.join(path, "rlog.zst"), "wb") as f:
    f.write(b"\x28\xb5\x2f\xfd")
  return path
