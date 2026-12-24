"""Turn recorded segment files into MP4 videos (full quality HEVC or the small preview) and HLS playlists."""
import contextlib
import itertools
import mmap
import os
import statistics
import threading
from collections import OrderedDict
from dataclasses import dataclass

from openpilot.sunnypilot.fork.footage import h264, hevc, mp4, mpegts
from openpilot.sunnypilot.fork.footage.bitstream import iter_nals

FPS = 20
HEVC_TIMESCALE = 90000
FRAME_TICKS = HEVC_TIMESCALE // FPS

CAMERA_FILES = {
  "road": "fcamera.hevc",
  "wide": "ecamera.hevc",
  "cabin": "dcamera.hevc",
  "preview": "qcamera.ts",
}


class LRU:
  def __init__(self, size: int):
    self.size = size
    self.data: OrderedDict = OrderedDict()
    self.lock = threading.Lock()

  def get(self, key, make):
    with self.lock:
      if key in self.data:
        self.data.move_to_end(key)
        return self.data[key]
    value = make()
    with self.lock:
      self.data[key] = value
      self.data.move_to_end(key)
      while len(self.data) > self.size:
        self.data.popitem(last=False)
    return value


def file_key(path: str) -> tuple:
  st = os.stat(path)
  return (path, st.st_size, st.st_mtime_ns)


# ---------- full quality HEVC ----------

@dataclass
class HevcFileIndex:
  vps: bytes
  sps: bytes
  pps: bytes
  samples: list[tuple[bool, tuple[tuple[int, int], ...]]]  # (keyframe, nal (offset, length) pairs)


_hevc_cache = LRU(40)


def index_hevc(path: str) -> HevcFileIndex:
  def make():
    with open(path, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
      idx = hevc.index_stream(mm)
    return HevcFileIndex(idx.vps, idx.sps, idx.pps, [(s.keyframe, tuple(s.nals)) for s in idx.samples])
  return _hevc_cache.get(file_key(path), make)


def hevc_track(paths: list[str], skipped: list[str] | None = None, step=contextlib.nullcontext) -> mp4.Track:
  """Join full quality minutes. A minute that can't be read (cut short by a power loss, empty) is left out and
  its path added to skipped. Each file is read inside step() (the page paces the work with it)."""
  first = None
  samples: list[mp4.Sample] = []
  for path in paths:
    try:
      with step():
        idx = index_hevc(path)
      if not idx.samples:
        raise ValueError("no frames")
    except (OSError, ValueError, IndexError):
      if skipped is not None:
        skipped.append(path)
      continue
    if first is None:
      first = idx
    elif (idx.vps, idx.sps, idx.pps) != (first.vps, first.sps, first.pps):
      # recorded with other encoder settings (for example after an update): can't share one MP4 header
      if skipped is not None:
        skipped.append(path)
      continue
    for keyframe, nals in idx.samples:
      parts: list[mp4.Part] = []
      size = 0
      for off, length in nals:
        parts.append(("n", path, off, length))
        size += 4 + length
      samples.append(mp4.Sample(size, FRAME_TICKS, keyframe, parts))
  if first is None:
    raise ValueError("this video can't be read")
  config, info = hevc.hvcc(first.vps, first.sps, first.pps)
  entry = mp4.visual_sample_entry(b"hvc1", info.width, info.height, mp4.box(b"hvcC", config))
  return mp4.Track(b"vide", HEVC_TIMESCALE, entry, info.width, info.height, samples)


# ---------- preview (qcamera.ts: H.264 + optional AAC) ----------

@dataclass
class TsFileIndex:
  key: tuple
  sps: bytes
  pps: bytes
  width: int
  height: int
  video: list[tuple[int, int, bool]]  # (size, duration in 90 kHz ticks, keyframe)
  audio_config: tuple | None  # (object type, sample rate index, channels)
  audio_sizes: list[int]
  video_bytes: int


def _ts_payload(path: str):
  """Demux a TS file into (sps, pps, video samples as AVCC bytes, durations, keyframes, adts info, audio frames)."""
  with open(path, "rb") as f:
    data = f.read()
  streams = mpegts.demux(data)
  sps = pps = None
  frames: list[bytes] = []
  keys: list[bool] = []
  pts: list[int | None] = []
  for pes in streams.video:
    out = bytearray()
    key = False
    for off, length in iter_nals(pes.data):
      t = h264.nal_type(pes.data[off])
      nal = pes.data[off:off + length]
      if t == h264.SPS:
        sps = sps or nal
        continue
      if t == h264.PPS:
        pps = pps or nal
        continue
      if t == h264.AUD:
        continue
      key |= t == h264.IDR
      out += length.to_bytes(4, "big") + nal
    if out:
      frames.append(bytes(out))
      keys.append(key)
      pts.append(pes.pts)
  while frames and not keys[0]:
    frames.pop(0)
    keys.pop(0)
    pts.pop(0)
  durations = []
  for a, b in itertools.pairwise(pts):
    d = (b - a) % (1 << 33) if a is not None and b is not None else 0
    durations.append(d if 0 < d < mpegts.PTS_HZ else FRAME_TICKS)
  if frames:
    durations.append(int(statistics.median(durations)) if durations else FRAME_TICKS)
  info = None
  audio: list[bytes] = []
  for pes in streams.audio:
    i, fr = mpegts.split_adts(pes.data)
    if i is not None and info is None:
      info = i
    audio.extend(fr)
  return sps, pps, frames, durations, keys, info, audio


_ts_index_cache = LRU(200)
_ts_blob_cache = LRU(3)


def index_ts(path: str) -> TsFileIndex:
  key = file_key(path)

  def make():
    sps, pps, frames, durations, keys, info, audio = _ts_payload(path)
    if not frames or sps is None or pps is None:
      raise ValueError("no preview video in this minute")
    w, h = h264.parse_sps_size(sps)
    cfg = (info.object_type, info.sample_rate_index, info.channels) if info else None
    return TsFileIndex(key, sps, pps, w, h, [(len(f), d, k) for f, d, k in zip(frames, durations, keys, strict=True)],
                       cfg, [len(a) for a in audio], sum(len(f) for f in frames))
  return _ts_index_cache.get(key, make)


def ts_blob(key: tuple) -> bytes:
  """All video samples of one preview file followed by its audio frames, rebuilt on demand (small LRU)."""
  def make():
    path = key[0]
    if file_key(path) != key:
      raise OSError(f"{path} changed")
    _, _, frames, _, _, _, audio = _ts_payload(path)
    return b"".join(frames) + b"".join(audio)
  return _ts_blob_cache.get(key, make)


def preview_tracks(paths: list[str], skipped: list[str] | None = None, step=contextlib.nullcontext) -> list[mp4.Track]:
  indexes = []
  for p in paths:
    try:
      with step():
        indexes.append(index_ts(p))
    except (OSError, ValueError, IndexError):
      if skipped is not None:
        skipped.append(p)
  if not indexes:
    raise ValueError("this video can't be read")
  first = indexes[0]
  same = []
  for i in indexes:
    if (i.sps, i.pps) == (first.sps, first.pps):
      same.append(i)
    elif skipped is not None:
      skipped.append(i.key[0])
  indexes = same
  video = mp4.Track(b"vide", mpegts.PTS_HZ, mp4.visual_sample_entry(b"avc1", first.width, first.height,
                    mp4.box(b"avcC", h264.avcc(first.sps, first.pps))), first.width, first.height)
  configs = {i.audio_config for i in indexes}
  audio = None
  if len(configs) == 1 and first.audio_config is not None:
    otype, sri, ch = first.audio_config
    adts = mpegts.AdtsInfo(otype, sri, ch)
    sizes = [n for i in indexes for n in i.audio_sizes] or [0]
    seconds = max(1e-3, len(sizes) * 1024 / max(1, adts.sample_rate))
    entry = mp4.aac_sample_entry(ch, adts.sample_rate, adts.audio_specific_config(), max_frame=max(sizes),
                                 avg_bitrate=int(sum(sizes) * 8 / seconds))
    audio = mp4.Track(b"soun", adts.sample_rate, entry)
  video_ticks = 0
  audio_ticks = 0
  for idx in indexes:
    off = 0
    for size, dur, key in idx.video:
      video.samples.append(mp4.Sample(size, dur, key, [("k", idx.key, off, size)]))
      off += size
      video_ticks += dur
    if audio is not None and idx.audio_sizes:
      # each minute's sound ends where its picture ends, so small differences never add up over a long clip
      # (sound past the picture's end is dropped, a short gap is closed by stretching the last frame)
      target = round(video_ticks * audio.timescale / mpegts.PTS_HZ)
      for k, size in enumerate(idx.audio_sizes):
        if audio_ticks + 512 > target:
          break
        dur = 1024
        if k == len(idx.audio_sizes) - 1 or audio_ticks + 2048 > target:
          dur = min(4096, max(1, target - audio_ticks))
        audio.samples.append(mp4.Sample(size, dur, True, [("k", idx.key, off, size)]))
        off += size
        audio_ticks += dur
        if dur != 1024:
          break
  return [video] + ([audio] if audio else [])


def build_video(segment_dirs: list[str], camera: str, creation_unix: float = 0,
                skipped: list[str] | None = None, step=contextlib.nullcontext) -> mp4.VirtualFile:
  fn = CAMERA_FILES[camera]
  paths = [os.path.join(d, fn) for d in segment_dirs if os.path.isfile(os.path.join(d, fn))]
  if not paths:
    raise FileNotFoundError(f"no {camera} video in this stretch")
  if camera == "preview":
    return mp4.build_mp4(preview_tracks(paths, skipped, step), creation_unix, blob_source=ts_blob)
  return mp4.build_mp4([hevc_track(paths, skipped, step)], creation_unix)


# ---------- HLS playlist for Safari (plays qcamera.ts directly, no work on the comma) ----------

_span_cache = LRU(2000)


def ts_timing(path: str) -> tuple[float, int | None, int | None]:
  """(duration seconds, first video PTS, last video PTS) from the start and end of a preview file."""
  def make():
    size = os.path.getsize(path)
    with open(path, "rb") as f:
      head = f.read(65536)
      f.seek(max(0, size - 65536))
      tail = f.read()
    firsts, lasts = _pts(head), _pts(tail)
    dur = 60.0
    if firsts and lasts:
      span = ((lasts[-1] - firsts[0]) % (1 << 33)) / mpegts.PTS_HZ
      if 0.5 <= span <= 120:
        dur = span + 1 / FPS
    return dur, (firsts[0] if firsts else None), (lasts[-1] if lasts else None)
  return _span_cache.get(file_key(path), make)


def _pts(data: bytes) -> list[int]:
  out: list[int] = []
  try:
    start = mpegts._first_sync(data)
  except ValueError:
    return out
  for p in range(start, len(data) - mpegts.PACKET + 1, mpegts.PACKET):
    pkt = data[p:p + mpegts.PACKET]
    if pkt[0] != mpegts.SYNC:
      continue
    _, pusi, off = mpegts._payload(pkt)
    b = pkt[off:] if off >= 0 else b""
    if pusi and len(b) >= 14 and b[:3] == b"\x00\x00\x01" and 0xE0 <= b[3] <= 0xEF and b[7] & 0x80:
      out.append(mpegts.parse_pts(b[9:14]))
  return out


def hls_playlist(entries: list[tuple[int, str, str]]) -> tuple[str, list[float]]:
  """entries: (segment number, path to qcamera.ts, url). Returns the playlist and each entry's duration."""
  lines = ["#EXTM3U", "#EXT-X-VERSION:3", "#EXT-X-PLAYLIST-TYPE:VOD", "#EXT-X-MEDIA-SEQUENCE:0"]
  body: list[str] = []
  durations: list[float] = []
  prev_num = prev_last = None
  for num, path, url in entries:
    dur, first, last = ts_timing(path)
    gap = prev_num is not None and num != prev_num + 1
    jump = prev_last is not None and first is not None and abs(((first - prev_last) % (1 << 33)) - FRAME_TICKS) > mpegts.PTS_HZ // 2
    if body and (gap or jump):
      body.append("#EXT-X-DISCONTINUITY")
    body.append(f"#EXTINF:{dur:.3f},")
    body.append(url)
    durations.append(dur)
    prev_num, prev_last = num, last
  target = int(max(durations, default=60) + 0.999)
  lines.append(f"#EXT-X-TARGETDURATION:{target}")
  return "\n".join(lines + body + ["#EXT-X-ENDLIST", ""]), durations
