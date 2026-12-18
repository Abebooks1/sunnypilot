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


def split_name(name: str) -> tuple[str, int] | None:
  route, sep, seg = name.rpartition("--")
  if not sep or not seg.isdigit() or not NAME_RE.match(route):
    return None
  return route, int(seg)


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
  locked: bool = False  # still being written
  duration: float = SEGMENT_SECONDS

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
      if seg is None:
        continue
      by_route.setdefault(seg.route, Drive(seg.route)).segments.append(seg)
    drives = list(by_route.values())
    for d in drives:
      d.segments.sort(key=lambda s: s.num)
      self._estimate_last_duration(d)
    drives.sort(key=lambda d: d.end_time, reverse=True)
    return drives

  def _estimate_last_duration(self, d: Drive) -> None:
    last = d.segments[-1]
    q = last.files.get("qcamera.ts", 0)
    if q > 0:
      try:
        last.duration = min(SEGMENT_SECONDS, ts_timing(os.path.join(last.path, "qcamera.ts"))[0])
        return
      except Exception:
        pass
    full = [s.files.get("fcamera.hevc", 0) for s in d.segments[:-1] if s.files.get("fcamera.hevc", 0) > 0]
    if full and last.files.get("fcamera.hevc", 0) > 0:
      ratio = last.files["fcamera.hevc"] / statistics.median(full)
      last.duration = max(1., min(SEGMENT_SECONDS, ratio * SEGMENT_SECONDS))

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

  def delete_segments(self, segments: list[Segment]) -> tuple[int, int]:
    """Remove minutes that are not being written. Returns (removed, skipped)."""
    removed = skipped = 0
    for s in segments:
      path = self.segment_path(s.name)
      if path is None or s.locked or any(n.endswith(".lock") for n in os.listdir(path)):
        skipped += 1
        continue
      try:
        shutil.rmtree(path)
        removed += 1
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
