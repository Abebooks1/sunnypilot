"""
A "virtual" MP4 file: the header is built in memory and the frame data is read straight from the
recorded files when a byte range is asked for. Nothing is written to disk and nothing is re-encoded,
so serving a whole drive costs little more than copying its files. Range requests (which Safari needs
to play video) work on any part of it.
"""
import array
import bisect
import struct
from collections.abc import Callable, Iterator
from typing import BinaryIO
from dataclasses import dataclass, field

MP4_EPOCH_OFFSET = 2082844800  # seconds from 1904-01-01 to 1970-01-01
MOVIE_TIMESCALE = 1000
MATRIX = struct.pack(">9I", 0x00010000, 0, 0, 0, 0x00010000, 0, 0, 0, 0x40000000)

# a part is ("b", data) | ("f", path, offset, length) | ("k", blob_key, offset, length)
#   | ("n", path, offset, length): one NAL unit from a file, given its 4-byte length in front (length + 4 bytes)
Part = tuple


def box(typ: bytes, *payload: bytes) -> bytes:
  data = b"".join(payload)
  return struct.pack(">I4s", 8 + len(data), typ) + data


def fullbox(typ: bytes, version: int, flags: int, *payload: bytes) -> bytes:
  return box(typ, struct.pack(">I", (version << 24) | flags), *payload)


def visual_sample_entry(fourcc: bytes, width: int, height: int, config: bytes) -> bytes:
  return box(fourcc, b"\x00" * 6, struct.pack(">H", 1), b"\x00" * 16,
             struct.pack(">HHIIIH", width, height, 0x00480000, 0x00480000, 0, 1), b"\x00" * 32,
             struct.pack(">Hh", 0x0018, -1), config)


def _desc(tag: int, payload: bytes) -> bytes:
  # 4-byte size form, as Apple's and ffmpeg's own files write it
  n = len(payload)
  return bytes([tag, 0x80 | (n >> 21) & 0x7F, 0x80 | (n >> 14) & 0x7F, 0x80 | (n >> 7) & 0x7F, n & 0x7F]) + payload


def aac_sample_entry(channels: int, sample_rate: int, asc: bytes, track_id: int = 2, max_frame: int = 0,
                     avg_bitrate: int = 0) -> bytes:
  dcd = _desc(4, bytes([0x40, 0x15]) + max_frame.to_bytes(3, "big") + struct.pack(">II", avg_bitrate, avg_bitrate) +
              _desc(5, asc))
  esds = fullbox(b"esds", 0, 0, _desc(3, struct.pack(">HB", track_id, 0) + dcd + _desc(6, b"\x02")))
  return box(b"mp4a", b"\x00" * 6, struct.pack(">H", 1), b"\x00" * 8,
             struct.pack(">HHHHI", channels, 16, 0, 0, (sample_rate & 0xFFFF) << 16), esds)


@dataclass
class Sample:
  size: int
  duration: int
  sync: bool
  parts: list[Part]


@dataclass
class Track:
  handler: bytes  # b"vide" or b"soun"
  timescale: int
  sample_entry: bytes
  width: int = 0
  height: int = 0
  samples: list[Sample] = field(default_factory=list)
  chunk_seconds: float = 1.0

  @property
  def duration(self) -> int:
    return sum(s.duration for s in self.samples)


def _run_length(values) -> list[tuple[int, int]]:
  runs: list[list[int]] = []
  for v in values:
    if runs and runs[-1][1] == v:
      runs[-1][0] += 1
    else:
      runs.append([1, v])
  return [(c, v) for c, v in runs]


def part_len(p: Part) -> int:
  if p[0] == "b":
    return len(p[1])
  return p[3] + 4 if p[0] == "n" else p[3]


class VirtualFile:
  def __init__(self, parts: list[Part], blob_source: Callable[[object], bytes] | None = None):
    self.parts = parts
    self.blob_source = blob_source
    self.skipped = 0  # minutes left out because they couldn't be read
    self.starts = array.array("q")
    pos = 0
    for p in parts:
      self.starts.append(pos)
      pos += part_len(p)
    self.size = pos

  def iter_range(self, start: int, end: int, block: int = 1 << 18) -> Iterator[bytes]:
    """Yield the bytes [start, end) in pieces of about `block` bytes."""
    end = min(end, self.size)
    if start >= end:
      return
    files: dict[str, BinaryIO] = {}
    out = bytearray()
    try:
      i = bisect.bisect_right(self.starts, start) - 1
      # open every file this range needs up front: if the space cleaner removes a minute meanwhile, an open
      # file stays readable, so a download under way still completes
      last = bisect.bisect_left(self.starts, end)
      for p in self.parts[i:last]:
        if p[0] in ("f", "n") and p[1] not in files:
          files[p[1]] = open(p[1], "rb")
      pos = start
      while pos < end and i < len(self.parts):
        p = self.parts[i]
        p_start = self.starts[i]
        p_len = part_len(p)
        lo = pos - p_start
        hi = min(p_len, end - p_start)
        if p[0] == "b":
          out += p[1][lo:hi]
        elif p[0] in ("f", "n"):
          f = files.get(p[1])
          if f is None:
            f = files[p[1]] = open(p[1], "rb")
          if p[0] == "n":
            prefix = p[3].to_bytes(4, "big")
            if lo < 4:
              out += prefix[lo:min(4, hi)]
            f_lo, f_hi = max(0, lo - 4), max(0, hi - 4)
          else:
            f_lo, f_hi = lo, hi
          if f_hi > f_lo:
            f.seek(p[2] + f_lo)
            data = f.read(f_hi - f_lo)
            if len(data) != f_hi - f_lo:
              raise OSError(f"{p[1]} is shorter than expected")
            out += data
        else:
          assert self.blob_source is not None
          blob = self.blob_source(p[1])
          out += blob[p[2] + lo:p[2] + hi]
        pos = p_start + hi
        i += 1
        if len(out) >= block:
          yield bytes(out)
          out.clear()
      if out:
        yield bytes(out)
    finally:
      for f in files.values():
        f.close()

  def read(self, start: int, end: int) -> bytes:
    return b"".join(self.iter_range(start, end))


def build_mp4(tracks: list[Track], creation_unix: float = 0, blob_source=None) -> VirtualFile:
  """Lay the tracks out as a progressive (moov first) MP4 with roughly one-second interleaved chunks."""
  tracks = [t for t in tracks if t.samples]
  if not tracks:
    raise ValueError("nothing to put in the video")
  ctime = int(creation_unix) + MP4_EPOCH_OFFSET if creation_unix > 0 else 0
  ctime &= 0xFFFFFFFF

  # group samples into chunks (track, first sample, count, start time in seconds)
  chunks = []
  for ti, t in enumerate(tracks):
    per_chunk = max(1, round(t.chunk_seconds * t.timescale / max(1, t.samples[0].duration)))
    time = 0
    for first in range(0, len(t.samples), per_chunk):
      chunks.append((time / t.timescale, ti, first, min(per_chunk, len(t.samples) - first)))
      time += sum(s.duration for s in t.samples[first:first + per_chunk])
  chunks.sort()

  chunk_sizes = [sum(tracks[ti].samples[k].size for k in range(first, first + n)) for _, ti, first, n in chunks]

  def moov(offsets: list[int]) -> bytes:
    movie_dur = max(t.duration * MOVIE_TIMESCALE // t.timescale for t in tracks)
    mvhd = fullbox(b"mvhd", 0, 0, struct.pack(">IIII", ctime, ctime, MOVIE_TIMESCALE, movie_dur),
                   struct.pack(">IH", 0x00010000, 0x0100), b"\x00" * 10, MATRIX, b"\x00" * 24,
                   struct.pack(">I", len(tracks) + 1))
    traks = []
    for ti, t in enumerate(tracks):
      mine = [(ci, n) for ci, (_, cti, _, n) in enumerate(chunks) if cti == ti]
      dur_ms = t.duration * MOVIE_TIMESCALE // t.timescale
      is_video = t.handler == b"vide"
      tkhd = fullbox(b"tkhd", 0, 3, struct.pack(">IIIII", ctime, ctime, ti + 1, 0, dur_ms), b"\x00" * 8,
                     struct.pack(">hhHH", 0, 0, 0 if is_video else 0x0100, 0), MATRIX,
                     struct.pack(">II", t.width << 16, t.height << 16))
      mdhd = fullbox(b"mdhd", 0, 0, struct.pack(">IIIIHH", ctime, ctime, t.timescale, t.duration & 0xFFFFFFFF, 0x55C4, 0))
      name = b"Video\x00" if is_video else b"Sound\x00"
      hdlr = fullbox(b"hdlr", 0, 0, struct.pack(">I4s", 0, t.handler), b"\x00" * 12, name)
      media_header = fullbox(b"vmhd", 0, 1, b"\x00" * 8) if is_video else fullbox(b"smhd", 0, 0, b"\x00" * 4)
      dinf = box(b"dinf", fullbox(b"dref", 0, 0, struct.pack(">I", 1), fullbox(b"url ", 0, 1)))
      stsd = fullbox(b"stsd", 0, 0, struct.pack(">I", 1), t.sample_entry)
      stts_runs = _run_length(s.duration for s in t.samples)
      stts = fullbox(b"stts", 0, 0, struct.pack(">I", len(stts_runs)), b"".join(struct.pack(">II", c, v) for c, v in stts_runs))
      stsc_entries: list[tuple[int, int]] = []
      for k, (_, n) in enumerate(mine):
        if not stsc_entries or stsc_entries[-1][1] != n:
          stsc_entries.append((k + 1, n))
      stsc = fullbox(b"stsc", 0, 0, struct.pack(">I", len(stsc_entries)),
                     b"".join(struct.pack(">III", fc, n, 1) for fc, n in stsc_entries))
      stsz = fullbox(b"stsz", 0, 0, struct.pack(">II", 0, len(t.samples)),
                     struct.pack(f">{len(t.samples)}I", *(s.size for s in t.samples)))
      co64 = fullbox(b"co64", 0, 0, struct.pack(">I", len(mine)), struct.pack(f">{len(mine)}Q", *(offsets[ci] for ci, _ in mine)))
      stbl_parts = [stsd, stts]
      if is_video and not all(s.sync for s in t.samples):
        syncs = [k + 1 for k, s in enumerate(t.samples) if s.sync]
        stbl_parts.append(fullbox(b"stss", 0, 0, struct.pack(">I", len(syncs)), struct.pack(f">{len(syncs)}I", *syncs)))
      stbl_parts += [stsc, stsz, co64]
      minf = box(b"minf", media_header, dinf, box(b"stbl", *stbl_parts))
      traks.append(box(b"trak", tkhd, box(b"mdia", mdhd, hdlr, minf)))
    return box(b"moov", mvhd, *traks)

  ftyp = box(b"ftyp", b"isom", struct.pack(">I", 512), b"isom", b"iso2", b"mp41")
  moov_len = len(moov([0] * len(chunks)))
  payload = sum(chunk_sizes)
  mdat_header = struct.pack(">I4sQ", 1, b"mdat", 16 + payload)
  offsets = []
  pos = len(ftyp) + moov_len + len(mdat_header)
  for size in chunk_sizes:
    offsets.append(pos)
    pos += size
  header = ftyp + moov(offsets) + mdat_header
  assert len(header) == len(ftyp) + moov_len + len(mdat_header)

  parts: list[Part] = [("b", header)]
  for _, ti, first, n in chunks:
    for s in tracks[ti].samples[first:first + n]:
      parts.extend(s.parts)
  return VirtualFile(_merge(parts), blob_source)


def _merge(parts: list[Part]) -> list[Part]:
  """Join neighbouring parts that read one continuous stretch of the same file or blob, and small literal bytes."""
  out: list[Part] = []
  for p in parts:
    if out:
      q = out[-1]
      if p[0] == q[0] == "b" and len(q[1]) < 4096:
        out[-1] = ("b", q[1] + p[1])
        continue
      if p[0] == q[0] and p[0] in ("f", "k") and p[1] == q[1] and q[2] + q[3] == p[2]:
        out[-1] = (p[0], p[1], q[2], q[3] + p[3])
        continue
    out.append(p)
  return out
