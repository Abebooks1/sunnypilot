"""Scan the comma's recordings folder and group the one-minute segments into drives."""
import os
import re
import shutil
import statistics
import threading
import time
from dataclasses import dataclass, field

from openpilot.sunnypilot.fork.footage import keep
from openpilot.sunnypilot.fork.footage.media import CAMERA_FILES, ts_timing

NAME_RE = re.compile(r"^[0-9A-Za-z_-]{1,64}$")
SEGMENT_SECONDS = 60.
LIVE_SECONDS = 20.  # a minute with a lock file that changed this recently is being recorded right now


def split_name(name: str) -> tuple[str, int] | None:
  route, sep, seg = name.rpartition("--")
  if not sep or not seg.isdigit() or not NAME_RE.match(route):
    return None
  return route, int(seg)


ROUTE_COUNTER_RE = re.compile(r"^([0-9a-f]{8})--[0-9a-f]+$")


def drive_order(d) -> tuple:
  """Newest first. Current openpilot names drives <counter>--<random>; the counter keeps counting even when the
  clock was wrong at start-up, so it orders drives better than file times."""
  m = ROUTE_COUNTER_RE.match(d.route)
  return (1, int(m.group(1), 16), d.end_time) if m else (0, 0, d.end_time)


@dataclass
class Segment:
  name: str
  route: str
  num: int
  path: str
  files: dict[str, int]  # file name -> size
  end_time: float  # newest file change, about when the minute ended
  bookmarked: bool = False
  kept: bool = False
  locked: bool = False  # has a .lock file (being written, or left behind when power was cut)
  duration: float = SEGMENT_SECONDS

  @property
  def live(self) -> bool:
    """Being recorded right now (the car is on and loggerd writes this minute). The Camry cuts the comma's power at
    switch-off, so the last minute of every drive keeps a stale lock file; that one is old and counts as finished
    (also while the clock is still behind right after a start, when its files look like they are from the future)."""
    return self.locked and abs(time.time() - self.end_time) < LIVE_SECONDS  # noqa: TID251 (file times are wall clock)

  @property
  def size(self) -> int:
    return sum(self.files.values())

  def cameras(self) -> list[str]:
    return [cam for cam, fn in CAMERA_FILES.items() if self.files.get(fn, 0) > 0]

  @property
  def start_time(self) -> float:
    return self.end_time - self.duration


@dataclass
class Drive:
  route: str
  segments: list[Segment] = field(default_factory=list)

  @property
  def start_time(self) -> float:
    return self.segments[0].start_time

  @property
  def end_time(self) -> float:
    return self.segments[-1].end_time

  @property
  def duration(self) -> float:
    return sum(s.duration for s in self.segments)

  @property
  def size(self) -> int:
    return sum(s.size for s in self.segments)


class Library:
  def __init__(self, log_root: str):
    self.log_root = log_root
    self._lock = threading.Lock()
    self._files_cache: dict[str, tuple[int, dict[str, int], float, bool]] = {}
    self._drives_cache: tuple[float, list[Drive]] = (-1e9, [])

  def invalidate(self) -> None:
    with self._lock:
      self._drives_cache = (-1e9, [])

  def _segment(self, name: str) -> Segment | None:
    parts = split_name(name)
    if parts is None:
      return None
    path = os.path.join(self.log_root, name)
    try:
      st = os.stat(path)
    except OSError:
      return None
    with self._lock:
      hit = self._files_cache.get(name)
    locked: bool
    if hit is not None and hit[0] == st.st_mtime_ns and not hit[3]:
      files, end_time, locked = hit[1], hit[2], hit[3]
    else:
      files, end_time, locked = {}, st.st_mtime, False
      try:
        with os.scandir(path) as it:
          for e in it:
            if not e.is_file(follow_symlinks=False):
              continue
            fst = e.stat(follow_symlinks=False)
            if e.name.endswith(".lock"):
              locked = True
              continue
            files[e.name] = fst.st_size
            end_time = max(end_time, fst.st_mtime)
      except OSError:
        return None
      with self._lock:
        self._files_cache[name] = (st.st_mtime_ns, files, end_time, locked)
    return Segment(name, parts[0], parts[1], path, files, end_time, keep.is_bookmarked(path), keep.is_kept(path), locked)

  def drives(self, max_age: float = 2.0) -> list[Drive]:
    """All drives, newest first. Re-scanned at most every max_age seconds (a video player asks many times)."""
    now = time.monotonic()
    with self._lock:
      if now - self._drives_cache[0] < max_age:
        return self._drives_cache[1]
    drives = self._scan()
    with self._lock:
      self._drives_cache = (now, drives)
    return drives

  def _scan(self) -> list[Drive]:
    try:
      names = os.listdir(self.log_root)
    except OSError:
      return []
    by_route: dict[str, Drive] = {}
    for name in names:
      seg = self._segment(name)
      if seg is None or seg.size == 0:
        continue  # not a minute of a drive, or an empty folder
      by_route.setdefault(seg.route, Drive(seg.route)).segments.append(seg)
    drives = list(by_route.values())
    for d in drives:
      d.segments.sort(key=lambda s: s.num)
      self._estimate_last_duration(d)
    drives.sort(key=drive_order, reverse=True)
    return drives

  def _estimate_last_duration(self, d: Drive) -> None:
    """Every minute but the last is a full minute. The last one is measured from its preview's timestamps,
    or else estimated from its size next to the full minutes."""
    last = d.segments[-1]
    if last.files.get("qcamera.ts", 0) > 0:
      try:
        dur, first, _ = ts_timing(os.path.join(last.path, "qcamera.ts"))
        if first is not None:
          last.duration = min(SEGMENT_SECONDS, dur)
          return
      except Exception:
        pass
    for fn, per_minute in (("fcamera.hevc", None), ("qcamera.ts", 256_000 / 8 * 60)):
      size = last.files.get(fn, 0)
      if size <= 0:
        continue
      full = [s.files.get(fn, 0) for s in d.segments[:-1] if s.files.get(fn, 0) > 0]
      ref = statistics.median(full) if full else per_minute
      if ref:
        last.duration = max(1., min(SEGMENT_SECONDS, size / ref * SEGMENT_SECONDS))
        return

  def drive(self, route: str) -> Drive | None:
    if not NAME_RE.match(route):
      return None
    for d in self.drives():
      if d.route == route:
        return d
    return None

  def segment_path(self, name: str) -> str | None:
    if split_name(name) is None:
      return None
    path = os.path.join(self.log_root, name)
    root = os.path.realpath(self.log_root)
    if os.path.dirname(os.path.realpath(path)) != root or not os.path.isdir(path):
      return None
    return path

  def segment(self, name: str) -> Segment | None:
    """One minute by folder name, read fresh (so .live is current); None if it isn't a minute folder here."""
    if self.segment_path(name) is None:
      return None
    return self._segment(name)

  def delete_segments(self, segments: list[Segment], pause: float = 0.) -> tuple[int, int]:
    """Remove minutes that are not being recorded right now, resting pause seconds after each. Returns (removed, skipped)."""
    removed = skipped = 0
    for s in segments:
      path = self.segment_path(s.name)
      fresh = self._segment(s.name) if path is not None else None  # look again: recording may have started since
      if path is None or fresh is None or s.live or fresh.live:
        skipped += 1
        continue
      try:
        shutil.rmtree(path)
        removed += 1
        if pause > 0:
          time.sleep(pause)
      except OSError:
        skipped += 1
      with self._lock:
        self._files_cache.pop(s.name, None)
    keep.forget_cache()
    self.invalidate()
    return removed, skipped

  def disk(self) -> dict:
    try:
      st = os.statvfs(self.log_root)
      total, free = st.f_blocks * st.f_frsize, st.f_bavail * st.f_frsize
    except OSError:
      total = free = 0
    return {"total": total, "free": free}
