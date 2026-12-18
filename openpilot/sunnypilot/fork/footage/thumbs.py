"""
Small JPEG pictures of the road from the drive log. encoderd makes one about every minute (a quarter of the
road camera's size) and loggerd writes every one into qlog.

The log is decompressed a piece at a time and searched for the first JPEG, so a picture costs a fraction of a
second and a few MB of memory. At most two are made at once, however many the page asks for.
"""
import os
import threading

from openpilot.sunnypilot.fork.footage.media import LRU, file_key

_cache = LRU(400)
_busy = threading.BoundedSemaphore(2)
CHUNK = 1 << 20
MAX_SCAN = 64 << 20  # never decompress more than this per minute
MAX_JPEG = 512 << 10
JPEG_SEGMENT_MARKERS = {0xC0, 0xC1, 0xC2, 0xC4, 0xDB, 0xDD, 0xFE} | set(range(0xE0, 0xF0))


INCOMPLETE = -1


def jpeg_end(data: bytes, start: int) -> int | None:
  """End (exclusive) of a well-formed JPEG starting at data[start]; None if it isn't one, INCOMPLETE if data
  stops before the picture could be checked (it may continue in the next piece)."""
  pos = start + 2
  saw_frame = False
  while True:
    if pos + 4 > len(data):
      return INCOMPLETE
    if data[pos] != 0xFF:
      return None
    marker = data[pos + 1]
    if marker == 0xDA:  # start of scan: picture data runs to the end marker
      if not saw_frame:
        return None
      end = data.find(b"\xff\xd9", pos + 2, start + MAX_JPEG)
      if end != -1:
        return end + 2
      return INCOMPLETE if len(data) < start + MAX_JPEG else None
    if marker not in JPEG_SEGMENT_MARKERS:
      return None
    saw_frame |= marker in (0xC0, 0xC1, 0xC2)
    length = (data[pos + 2] << 8) | data[pos + 3]
    if length < 2 or pos - start > 64 * 1024:
      return None
    pos += 2 + length


def find_jpeg(data: bytes) -> tuple[bytes | None, int]:
  """(first well-formed JPEG, offset from which a later call must search again)."""
  pos = data.find(b"\xff\xd8\xff")
  while pos != -1:
    end = jpeg_end(data, pos)
    if end == INCOMPLETE:
      return None, pos  # cut off by the piece boundary: look again once more is read
    if end is not None and end - pos > 512:
      return data[pos:end], end
    pos = data.find(b"\xff\xd8\xff", pos + 3)
  return None, max(0, len(data) - 2)


def _chunks(path: str):
  with open(path, "rb") as f:
    if path.endswith(".zst"):
      import zstandard
      reader = zstandard.ZstdDecompressor().stream_reader(f, read_across_frames=True)
    elif path.endswith(".bz2"):
      import bz2
      reader = bz2.BZ2File(f)
    else:
      reader = f
    total = 0
    while total < MAX_SCAN:
      piece = reader.read(CHUNK)
      if not piece:
        return
      total += len(piece)
      yield piece


def qlog_thumbnail(path: str) -> bytes | None:
  buf = b""
  try:
    for piece in _chunks(path):
      buf += piece
      jpg, keep_from = find_jpeg(buf)
      if jpg is not None:
        return jpg
      buf = buf[keep_from:]
  except Exception:
    return None  # cut-off or damaged log: no picture
  return None


def segment_thumbnail(segment_path: str) -> bytes | None:
  for fn in ("qlog.zst", "qlog.bz2", "qlog"):
    path = os.path.join(segment_path, fn)
    if os.path.isfile(path):
      break
  else:
    return None

  def make():
    with _busy:
      return qlog_thumbnail(path)
  try:
    return _cache.get(file_key(path), make)
  except OSError:
    return None
