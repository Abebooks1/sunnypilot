"""
"Keep" marks for the footage page.

A kept minute gets the extended attribute user.fork_keep on its segment folder. The space cleaner
(system/loggerd/deleter.py) removes kept minutes only after everything else, bookmarks and boot logs
included, so recording never stops for lack of space, but a kept clip is the very last thing to go.
Unlike the screen's bookmark (which protects only the 5 newest), there is no limit on how many minutes
can be kept.
"""
import os
import threading
import time

KEEP_ATTR = "user.fork_keep"
PRESERVE_ATTR = "user.preserve"  # set by loggerd for a bookmark (userBookmark)
CACHE_SECONDS = 30.


def _get(path: str, attr: str) -> bytes | None:
  try:
    return os.getxattr(path, attr)
  except (OSError, AttributeError):
    return None


def is_kept(path: str) -> bool:
  return _get(path, KEEP_ATTR) == b"1"


def is_bookmarked(path: str) -> bool:
  return _get(path, PRESERVE_ATTR) == b"1"


def set_kept(path: str, keep: bool) -> None:
  if keep:
    os.setxattr(path, KEEP_ATTR, b"1")
  else:
    try:
      os.removexattr(path, KEEP_ATTR)
    except OSError:
      if is_kept(path):
        raise


_lock = threading.Lock()
_cache: dict[str, tuple[float, frozenset[str]]] = {}


def kept_set(log_root: str, dirs: list[str], max_age: float = CACHE_SECONDS) -> frozenset[str]:
  """Names in dirs that are kept. Re-read at most every max_age seconds (the deleter calls this in a loop)."""
  now = time.monotonic()
  with _lock:
    hit = _cache.get(log_root)
    if hit is not None and now - hit[0] < max_age:
      return hit[1] & frozenset(dirs)
  kept = frozenset(d for d in dirs if is_kept(os.path.join(log_root, d)))
  with _lock:
    _cache[log_root] = (now, kept)
  return kept


def forget_cache() -> None:
  with _lock:
    _cache.clear()
