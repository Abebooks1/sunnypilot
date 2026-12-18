"""Small JPEG pictures of the road from the drive log (encoderd logs one about every minute into qlog)."""
import os

from openpilot.sunnypilot.fork.footage.media import LRU, file_key

_cache = LRU(400)
MAX_QLOG = 32 * 1024 * 1024


def _decompress(path: str) -> bytes:
  with open(path, "rb") as f:
    raw = f.read(MAX_QLOG)
  if path.endswith(".zst"):
    import zstandard
    with zstandard.ZstdDecompressor().stream_reader(raw, read_across_frames=True) as r:
      return r.read()
  if path.endswith(".bz2"):
    import bz2
    return bz2.decompress(raw)
  return raw


def _from_capnp(data: bytes) -> bytes | None:
  try:
    from openpilot.cereal import log
    for e in log.Event.read_multiple_bytes(data):
      if e.which() == "thumbnail":
        jpg = bytes(e.thumbnail.thumbnail)
        if jpg[:2] == b"\xff\xd8":
          return jpg
  except Exception:
    return None
  return None


def _scan(data: bytes) -> bytes | None:
  start = data.find(b"\xff\xd8\xff")
  while start != -1:
    end = data.find(b"\xff\xd9", start)
    if end == -1:
      return None
    if 1024 < end - start < 512 * 1024:
      return data[start:end + 2]
    start = data.find(b"\xff\xd8\xff", start + 3)
  return None


def segment_thumbnail(segment_path: str) -> bytes | None:
  for fn in ("qlog.zst", "qlog.bz2", "qlog"):
    path = os.path.join(segment_path, fn)
    if os.path.isfile(path):
      break
  else:
    return None

  def make():
    try:
      data = _decompress(path)
    except Exception:
      return None
    return _from_capnp(data) or _scan(data)
  try:
    return _cache.get(file_key(path), make)
  except OSError:
    return None
