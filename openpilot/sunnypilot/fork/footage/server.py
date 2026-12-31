#!/usr/bin/env python3
"""
Camry fork footage page: http://<comma's address>:5050 on the same Wi-Fi or hotspot, in every gear, driving or not
(gate.py). It stays light while the car is on: lowest priority, a few streams at a time, capped speed, the minute being
recorded left out. While driving it takes even less (DRIVING_* below), so driving and recording always come first.
It closes only while the comma is too hot.

Protection: answers only devices on the local network, refuses outside web names (DNS rebinding), asks for
the PIN shown on the comma (Settings > camry fork) and slows down guessing. Nothing is uploaded anywhere.
With ForkCabinCamLocalOnly on, cabin (driver camera) video is not offered or served by this page at all.
"""
import contextlib
import ctypes
import hmac
import json
import os
import platform
import re
import socket
import threading
import time
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from openpilot.common.params import Params
from openpilot.sunnypilot.fork.footage import auth, keep, media, net, thumbs
from openpilot.sunnypilot.fork.footage.drives import Drive, Library, Segment
from openpilot.sunnypilot.fork.footage.gate import AlwaysOpen, CarGate

PARAM = "ForkFootagePage"
PAGE = Path(__file__).with_name("index.html")
SAVE_PAGE = Path(__file__).with_name("save.html")  # opened by the Home Screen icon's Download button, see there
CLEANER_MIN_BYTES = 5 * 1024 ** 3  # system/loggerd/deleter.py MIN_BYTES
CLEANER_MIN_PERCENT = 10
MAX_JOIN_MINUTES = 90
# car on: share the comma gently with the driving software that keeps running
ONROAD_MAX_STREAMS = 2
ONROAD_STREAM_WAIT = 20.  # s a third video waits for a free slot before "busy"
ONROAD_BYTES_PER_SECOND = 8 << 20  # per video
# car on and not parked. openpilot itself steps back when memory runs over 90%, and joining minutes costs memory and a
# read through every file, so a joined video is shorter, and preparing it rests as long as it works
DRIVING_JOIN_MINUTES = 30
DRIVING_BYTES_PER_SECOND = 4 << 20  # per video; full quality video plays at about 1.3 MB/s
DRIVING_MAX_REST = 1.0  # s
DRIVING_DELETE_PAUSE = 0.1  # s between minutes, the space cleaner's own pace
DRIVING_CORES = {0, 1, 2, 3}  # the small cores, where loggerd and the uploaders run; the big ones are for driving
ALL_CORES = set(range(max(8, os.cpu_count() or 1)))  # not the current mask: big cores can be asleep when this starts
SOCKET_TIMEOUT = 60.  # s without the other side taking or sending anything (phone left the Wi-Fi, video paused)
CLOSED_MESSAGE = "The comma is too hot right now. The footage page opens again once it has cooled down."
OPEN_WHEN_CLOSED = ("/", "/index.html", "/save", "/api/session")
SAFE_NAME = re.compile(r"[^A-Za-z0-9 ._()-]+")
CSP = "; ".join([
  "default-src 'self'", "img-src 'self' data:", "media-src 'self' blob:", "style-src 'self' 'unsafe-inline'",
  "script-src 'self' 'unsafe-inline'", "frame-ancestors 'none'", "base-uri 'none'", "form-action 'self'",
])


def _cabin_allowed(params) -> bool:
  try:
    return not params.get_bool("ForkCabinCamLocalOnly")
  except Exception:
    return False


def parse_range(header: str | None, size: int) -> tuple[int, int] | None:
  """(start, end exclusive) for a single 'bytes=' range, None for no/unsupported header. Raises ValueError if unsatisfiable."""
  if not header:
    return None
  m = re.fullmatch(r"\s*bytes=(\d*)-(\d*)\s*", header)
  if not m or (not m.group(1) and not m.group(2)):
    return None
  a, b = m.groups()
  if a == "":
    n = int(b)
    if n == 0:
      raise ValueError("empty suffix range")
    return max(0, size - n), size
  start = int(a)
  end = min(size, int(b) + 1) if b else size
  if start >= size or end <= start:
    raise ValueError("range not satisfiable")
  return start, end


def parse_cut(query: dict) -> media.Cut:
  """?s=12.5&e=33: seconds into the first minute where a clip starts and into the last minute where it ends."""
  values: list[float | None] = []
  for key in ("s", "e"):
    raw = query.get(key, [""])[0]
    if raw and not re.fullmatch(r"\d{1,3}(\.\d{1,3})?", raw):
      raise ValueError("bad start or end")
    values.append(float(raw) if raw else None)
  start, end = values
  if end is not None and end <= 0:
    raise ValueError("bad start or end")
  return start or 0., end


class FootageApp:
  def __init__(self, log_root: str, params=None, gate=None):
    self.params = params if params is not None else Params()
    self.gate = gate if gate is not None else AlwaysOpen()
    self.library = Library(log_root)
    self._conns: set[socket.socket] = set()
    self._conns_lock = threading.Lock()
    self.onroad_streams = threading.BoundedSemaphore(ONROAD_MAX_STREAMS)
    self.onroad_heavy = threading.BoundedSemaphore(1)  # one video index or picture at a time with the car on
    self.guard = auth.LoginGuard()
    self._video_cache = media.LRU(3)
    self._video_locks: dict[tuple, threading.Lock] = {}
    self._locks_lock = threading.Lock()
    self._pin_cache: tuple[float, str | None] = (-1e9, None)

  def add_conn(self, conn) -> None:
    with self._conns_lock:
      self._conns.add(conn)

  def drop_conn(self, conn) -> None:
    with self._conns_lock:
      self._conns.discard(conn)

  def cut_streams(self) -> None:
    """The comma got too hot: end every open connection at once."""
    with self._conns_lock:
      conns = list(self._conns)
    for c in conns:
      try:
        c.shutdown(socket.SHUT_RDWR)
      except OSError:
        pass

  def heavy(self):
    """With the car on, one video index or picture at a time; with the car off, no limit."""
    return _Limit(self.onroad_heavy if self.gate.onroad else None, 30.)

  @contextlib.contextmanager
  def heavy_step(self):
    """One minute's file or one picture. While driving, rest as long as the step took, so preparing a long video never
    keeps a core busy; others (pictures, another video) get their turn in between."""
    with self.heavy():
      t0 = time.monotonic()
      yield
      took = time.monotonic() - t0
    if self.gate.driving:
      time.sleep(min(took, DRIVING_MAX_REST))

  def max_minutes(self) -> int:
    return DRIVING_JOIN_MINUTES if self.gate.driving else MAX_JOIN_MINUTES

  def stream_rate(self) -> int | None:
    """Bytes per second for one video right now; None: no cap (car off)."""
    if not self.gate.onroad:
      return None
    return DRIVING_BYTES_PER_SECOND if self.gate.driving else ONROAD_BYTES_PER_SECOND

  def use_cores(self) -> None:
    """Keep this request's thread off the big cores while driving."""
    try:
      os.sched_setaffinity(0, DRIVING_CORES if self.gate.driving else ALL_CORES)
    except (OSError, AttributeError):
      pass

  def pin(self) -> str | None:
    now = time.monotonic()
    if now - self._pin_cache[0] > 3:
      self._pin_cache = (now, auth.read_pin(self.params))
    return self._pin_cache[1]

  def cameras_for(self, seg: Segment) -> list[str]:
    cams = seg.cameras()
    if not _cabin_allowed(self.params):
      cams = [c for c in cams if c != "cabin"]
    return cams

  def segment_json(self, s: Segment) -> dict:
    cams = self.cameras_for(s)
    out = {"n": s.num, "name": s.name, "start": s.start_time, "duration": round(s.duration, 2), "size": s.size,
           "cams": cams, "sizes": {c: s.files.get(media.CAMERA_FILES[c], 0) for c in cams},
           "bookmarked": s.bookmarked, "kept": s.kept, "recording": s.live,
           "thumb": any(fn.startswith("qlog") for fn in s.files)}
    if "preview" in cams:
      try:
        out["pd"] = round(media.ts_timing(os.path.join(s.path, "qcamera.ts"))[0], 3)
      except Exception:
        out["pd"] = 60.0
    return out

  def drive_json(self, d: Drive, with_segments: bool = False) -> dict:
    # a picture from about a minute in; fall back to any minute that has a drive log
    order = [s for s in d.segments[1:2] + d.segments[:1] + d.segments[2:] if not s.live] or d.segments
    thumb_seg = next((s for s in order if any(fn.startswith("qlog") for fn in s.files)), order[0])
    out = {
      "route": d.route, "start": d.start_time, "end": d.end_time, "duration": round(d.duration, 1), "size": d.size,
      "minutes": len(d.segments), "first": d.segments[0].num, "last": d.segments[-1].num,
      "bookmarks": sum(s.bookmarked for s in d.segments), "kept": sum(s.kept for s in d.segments),
      "kept_size": sum(s.size for s in d.segments if s.kept), "recording": any(s.live for s in d.segments),
      "thumb": thumb_seg.name, "cams": sorted({c for s in d.segments for c in self.cameras_for(s)}),
      "max_minutes": self.max_minutes(),
    }
    if with_segments:
      out["segments"] = [self.segment_json(s) for s in d.segments]
    return out

  def overview(self) -> dict:
    drives = self.library.drives()
    disk = self.library.disk()
    footage = sum(d.size for d in drives)
    kept_size = sum(s.size for d in drives for s in d.segments if s.kept)
    cleaner_at = max(CLEANER_MIN_BYTES, disk["total"] * CLEANER_MIN_PERCENT // 100)
    return {
      "drives": [self.drive_json(d) for d in drives],
      "disk": {**disk, "footage": footage, "kept": kept_size, "cleaner_at": cleaner_at},
      "cabin_allowed": _cabin_allowed(self.params), "onroad": bool(self.gate.onroad),
    }

  def segments_in(self, d: Drive, a: int, b: int, include_live: bool = False) -> list[Segment]:
    # videos leave out the minute being recorded right now (it is still growing); it shows once the next minute starts
    return [s for s in d.segments if a <= s.num <= b and (include_live or not s.live)]

  def video(self, route: str, a: int, b: int, cam: str, cut: media.Cut = (0., None)):
    """Minutes a to b of a drive as one video, from cut[0] seconds into minute a to cut[1] seconds into minute b."""
    start, end = cut
    if a == b and end is not None and end <= start:
      raise ValueError("the end must come after the start")
    key = (route, a, b, cam, start, end)
    with self._locks_lock:
      lock = self._video_locks.setdefault(key, threading.Lock())
    with lock:
      def make():
        d = self.library.drive(route)
        if d is None:
          raise FileNotFoundError("drive not found")
        segs = [s for s in self.segments_in(d, a, b) if cam in self.cameras_for(s)]
        if not segs:
          raise FileNotFoundError(f"no {cam} video in this stretch")
        cuts: dict[str, media.Cut] = {}
        seconds = sum(s.duration for s in segs)
        if start > 0 and segs[0].num == a:
          cuts[segs[0].path] = (start, None)
          seconds -= min(start, segs[0].duration)
        if end is not None and segs[-1].num == b:
          cuts[segs[-1].path] = (cuts.get(segs[-1].path, (0., None))[0], end)
          seconds -= max(0., segs[-1].duration - end)
        if seconds > self.max_minutes() * 60 + 1:
          raise ValueError(f"pick at most {self.max_minutes()} minutes at a time")
        sig = tuple((s.name, s.files.get(media.CAMERA_FILES[cam], 0)) for s in segs)
        skipped: list[str] = []
        begins = segs[0].start_time + (start if segs[0].num == a else 0.)
        vf = media.build_video([s.path for s in segs], cam, begins, skipped, self.heavy_step, cuts)
        vf.skipped = len(skipped)
        return sig, vf
      sig, vf = self._video_cache.get(key, make)
      # rebuild if the files changed (deleted minutes, a minute still being written)
      d = self.library.drive(route)
      now_sig = tuple((s.name, s.files.get(media.CAMERA_FILES[cam], 0)) for s in self.segments_in(d, a, b)
                      if cam in self.cameras_for(s)) if d else ()
      if now_sig != sig:
        with self._video_cache.lock:
          self._video_cache.data.pop(key, None)
        _, vf = self._video_cache.get(key, make)
      return vf


class _Limit:
  def __init__(self, sem, timeout):
    self.sem, self.timeout, self.held = sem, timeout, False

  def __enter__(self):
    if self.sem is not None:
      self.held = self.sem.acquire(timeout=self.timeout)
      if not self.held:
        raise BusyError("the comma is busy with another video; try again in a moment")
    return self

  def __exit__(self, *exc):
    if self.held:
      self.sem.release()
    return False


class BusyError(Exception):
  pass


def make_handler(app: FootageApp):
  class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = SOCKET_TIMEOUT  # a phone that left the Wi-Fi mustn't hold one of the few video slots

    def setup(self):
      super().setup()
      app.add_conn(self.connection)

    def finish(self):
      try:
        super().finish()
      finally:
        app.drop_conn(self.connection)

    def _closed(self) -> bool:
      """True (and answered 409) when the page is closed: the comma is too hot."""
      if app.gate.allowed:
        return False
      self._error(HTTPStatus.CONFLICT, CLOSED_MESSAGE)
      return True
    server_version = "CamryFootage/1"
    sys_version = ""

    def log_message(self, format, *args):  # noqa: A002
      pass

    # ---- plumbing ----
    def _send(self, status: int, body: bytes = b"", ctype: str = "application/json", headers: dict | None = None):
      self._started = True
      self.send_response(status)
      self.send_header("Content-Type", ctype)
      self.send_header("Content-Length", str(len(body)))
      self._common_headers()
      for k, v in (headers or {}).items():
        self.send_header(k, v)
      self.end_headers()
      if self.command != "HEAD":
        self.wfile.write(body)

    def _common_headers(self):
      self.send_header("X-Content-Type-Options", "nosniff")
      self.send_header("X-Frame-Options", "DENY")
      self.send_header("Referrer-Policy", "no-referrer")
      self.send_header("Cache-Control", "no-store")

    def _json(self, obj, status: int = 200, headers: dict | None = None):
      self._send(status, json.dumps(obj).encode(), "application/json", headers)

    def _error(self, status: int, message: str):
      self._json({"error": message}, status)

    def _token(self, query: dict) -> str | None:
      if "k" in query:
        return query["k"][0]
      cookie = SimpleCookie(self.headers.get("Cookie", ""))
      return cookie[auth.COOKIE].value if auth.COOKIE in cookie else None

    def _authed(self, query: dict) -> bool:
      return auth.token_ok(self._token(query), app.pin())

    def _read_body(self) -> bytes:
      """Always read the request body first, so an early answer doesn't leave it in the connection."""
      n = int(self.headers.get("Content-Length") or 0)
      if n > 4096:
        self.close_connection = True
        raise ValueError("request too large")
      return self.rfile.read(n) if n > 0 else b""

    def _read_json(self) -> dict:
      data = json.loads(self._body or b"{}")
      if not isinstance(data, dict):
        raise ValueError("bad request")
      return data

    def _gate(self) -> bool:
      if not net.client_allowed(self.client_address[0]):
        self._error(HTTPStatus.FORBIDDEN, "only devices on the local network can open this page")
        return False
      if not net.host_allowed(self.headers.get("Host")):
        self._error(HTTPStatus.MISDIRECTED_REQUEST, "open the page by the comma's address")
        return False
      return True

    def _post_allowed(self) -> bool:
      if self.headers.get("X-Footage") != "1":
        self._error(HTTPStatus.FORBIDDEN, "missing request header")
        return False
      origin = self.headers.get("Origin")
      if origin and urlparse(origin).netloc != self.headers.get("Host"):
        self._error(HTTPStatus.FORBIDDEN, "cross-site request refused")
        return False
      return True

    def _send_stream(self, size: int, chunks, ctype: str, extra: dict, rng: tuple[int, int] | None):
      if self.command != "HEAD" and app.gate.onroad:
        with _Limit(app.onroad_streams, ONROAD_STREAM_WAIT):
          self._send_stream_body(size, chunks, ctype, extra, rng)
      else:
        self._send_stream_body(size, chunks, ctype, extra, rng)

    def _send_stream_body(self, size: int, chunks, ctype: str, extra: dict, rng: tuple[int, int] | None):
      start, end = rng if rng else (0, size)
      self._started = True
      self.send_response(HTTPStatus.PARTIAL_CONTENT if rng else HTTPStatus.OK)
      self.send_header("Content-Type", ctype)
      self.send_header("Accept-Ranges", "bytes")
      self.send_header("Content-Length", str(end - start))
      if rng:
        self.send_header("Content-Range", f"bytes {start}-{end - 1}/{size}")
      self._common_headers()
      for k, v in extra.items():
        self.send_header(k, v)
      self.end_headers()
      if self.command == "HEAD":
        return
      next_at = time.monotonic()
      for piece in chunks(start, end):
        if not app.gate.allowed:
          self.close_connection = True  # too hot: stop sending at once
          return
        self.wfile.write(piece)
        rate = app.stream_rate()  # looked up for every piece: a long download follows the car in and out of Park
        now = time.monotonic()
        next_at = max(next_at, now - 0.5) + (len(piece) / rate if rate else 0.)
        if next_at > now:
          time.sleep(min(next_at - now, 0.5))

    # ---- routes ----
    def do_HEAD(self):
      self.do_GET()

    def do_GET(self):
      self._started = False
      try:
        self._get()
      except (BrokenPipeError, ConnectionResetError):
        self.close_connection = True
      except FileNotFoundError as e:
        self._safe_error(HTTPStatus.NOT_FOUND, str(e) or "not found")
      except ValueError as e:
        self._safe_error(HTTPStatus.BAD_REQUEST, str(e))
      except BusyError as e:
        self._safe_error(HTTPStatus.SERVICE_UNAVAILABLE, str(e))
      except Exception as e:
        self._safe_error(HTTPStatus.INTERNAL_SERVER_ERROR, f"something went wrong: {type(e).__name__}")

    def do_POST(self):
      self._started = False
      try:
        self._body = self._read_body()
        self._post()
      except (BrokenPipeError, ConnectionResetError):
        self.close_connection = True
      except (ValueError, json.JSONDecodeError) as e:
        self._safe_error(HTTPStatus.BAD_REQUEST, str(e))
      except Exception as e:
        self._safe_error(HTTPStatus.INTERNAL_SERVER_ERROR, f"something went wrong: {type(e).__name__}")

    def _safe_error(self, status, message):
      if getattr(self, "_started", False):
        self.close_connection = True  # the answer was already under way: just end the connection
        return
      try:
        self._error(status, message)
      except OSError:
        self.close_connection = True

    def _get(self):
      if not self._gate():
        return
      app.use_cores()
      url = urlparse(self.path)
      path, query = url.path, parse_qs(url.query)

      if path in ("/", "/index.html"):
        self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8", {"Content-Security-Policy": CSP})
        return
      if path == "/save":  # the page only: the video it asks for goes through every check below
        self._send(200, SAVE_PAGE.read_bytes(), "text/html; charset=utf-8", {"Content-Security-Policy": CSP})
        return
      if path == "/api/session":
        ok = self._authed(query)
        self._json({"authed": ok, "token": self._token(query) if ok else None,
                    "wait": round(app.guard.wait_seconds(self.client_address[0]))})
        return

      if self._closed():
        return
      if not self._authed(query):
        self._error(HTTPStatus.UNAUTHORIZED, "enter the PIN shown on the comma")
        return

      if path == "/api/drives":
        self._json(app.overview())
        return
      m = re.fullmatch(r"/api/drives/([0-9A-Za-z_-]+)", path)
      if m:
        d = app.library.drive(m.group(1))
        if d is None:
          raise FileNotFoundError("drive not found")
        self._json(app.drive_json(d, with_segments=True))
        return

      m = re.fullmatch(r"/thumb/([0-9A-Za-z_-]+)\.jpg", path)
      if m:
        seg = app.library.segment(m.group(1))
        if seg is None or seg.live:
          raise FileNotFoundError("no picture")
        with app.heavy_step():
          jpg = thumbs.segment_thumbnail(seg.path)
        if jpg is None:
          raise FileNotFoundError("no picture")
        self._send(200, jpg, "image/jpeg", {"Cache-Control": "private, max-age=86400"})
        return

      m = re.fullmatch(r"/hls/([0-9A-Za-z_-]+)\.m3u8", path)
      if m:
        d = app.library.drive(m.group(1))
        if d is None:
          raise FileNotFoundError("drive not found")
        token = self._token(query)
        entries = [(s.num, os.path.join(s.path, "qcamera.ts"), f"/ts/{s.name}.ts?k={token}")
                   for s in d.segments if s.files.get("qcamera.ts", 0) > 0 and not s.live]
        if not entries:
          raise FileNotFoundError("no preview video")
        playlist, _ = media.hls_playlist(entries)
        self._send(200, playlist.encode(), "application/vnd.apple.mpegurl")
        return

      m = re.fullmatch(r"/ts/([0-9A-Za-z_-]+)\.ts", path)
      if m:
        seg = app.library.segment(m.group(1))
        fn = os.path.join(seg.path, "qcamera.ts") if seg is not None and not seg.live else None
        if not fn or not os.path.isfile(fn):
          raise FileNotFoundError("no preview video")
        size = os.path.getsize(fn)
        try:
          rng = parse_range(self.headers.get("Range"), size)
        except ValueError:
          self._send(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE, b"", "text/plain", {"Content-Range": f"bytes */{size}"})
          return

        def file_chunks(start, end, fn=fn):
          with open(fn, "rb") as f:
            f.seek(start)
            left = end - start
            while left > 0:
              piece = f.read(min(left, 1 << 18))
              if not piece:
                break
              left -= len(piece)
              yield piece
        self._send_stream(size, file_chunks, "video/mp2t", {}, rng)
        return

      m = re.fullmatch(r"/video/([0-9A-Za-z_-]+)/(\d+)-(\d+)/(road|wide|cabin|preview)\.mp4", path)
      if m:
        route, a, b, cam = m.group(1), int(m.group(2)), int(m.group(3)), m.group(4)
        if cam == "cabin" and not _cabin_allowed(app.params):
          self._error(HTTPStatus.FORBIDDEN, "cabin video stays on the comma (Settings > camry fork)")
          return
        if b < a:
          a, b = b, a
        vf = app.video(route, a, b, cam, parse_cut(query))
        try:
          rng = parse_range(self.headers.get("Range"), vf.size)
        except ValueError:
          self._send(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE, b"", "text/plain", {"Content-Range": f"bytes */{vf.size}"})
          return
        extra = {"X-Footage-Skipped": str(getattr(vf, "skipped", 0))}
        if "dl" in query:
          name = SAFE_NAME.sub("", query.get("name", [f"{route} {a}-{b} {cam}"])[0])[:80].strip() or "footage"
          extra["Content-Disposition"] = f'attachment; filename="{name}.mp4"'
        self._send_stream(vf.size, vf.iter_range, "video/mp4", extra, rng)
        return

      self._error(HTTPStatus.NOT_FOUND, "not found")

    def _post(self):
      if not self._gate() or not self._post_allowed():
        return
      path = urlparse(self.path).path
      ip = self.client_address[0]

      if path == "/api/login":
        wait = app.guard.wait_seconds(ip)
        if wait > 0:
          self._json({"ok": False, "wait": round(wait)}, HTTPStatus.TOO_MANY_REQUESTS)
          return
        pin = str(self._read_json().get("pin", "")).strip()
        current = app.pin()
        ok = current is not None and hmac.compare_digest(pin.encode(), current.encode())
        app.guard.record(ip, ok)
        if not ok:
          self._json({"ok": False, "wait": round(app.guard.wait_seconds(ip))}, HTTPStatus.UNAUTHORIZED)
          return
        token = auth.token_for(current)
        cookie = f"{auth.COOKIE}={token}; Path=/; Max-Age=31536000; HttpOnly; SameSite=Strict"
        self._json({"ok": True, "token": token}, headers={"Set-Cookie": cookie})
        return
      if path == "/api/logout":
        self._json({"ok": True}, headers={"Set-Cookie": f"{auth.COOKIE}=; Path=/; Max-Age=0; HttpOnly; SameSite=Strict"})
        return

      if self._closed():
        return
      if not self._authed({}):
        self._error(HTTPStatus.UNAUTHORIZED, "enter the PIN shown on the comma")
        return

      body = self._read_json()
      route = str(body.get("route", ""))
      d = app.library.drive(route)
      if d is None:
        self._error(HTTPStatus.NOT_FOUND, "drive not found")
        return
      a = int(body.get("from", d.segments[0].num))
      b = int(body.get("to", d.segments[-1].num))
      if b < a:
        a, b = b, a
      segs = app.segments_in(d, a, b, include_live=True)  # delete skips (and counts) the minute being recorded

      if path == "/api/keep":
        want = bool(body.get("keep", True))
        changed = 0
        for s in segs:
          if s.kept != want:
            keep.set_kept(s.path, want)
            changed += 1
        keep.forget_cache()
        app.library.invalidate()
        self._json({"ok": True, "changed": changed})
        return
      if path == "/api/delete":
        pause = DRIVING_DELETE_PAUSE if app.gate.driving else 0.
        removed, skipped = app.library.delete_segments(segs, pause)
        self._json({"ok": True, "removed": removed, "skipped": skipped})
        return
      self._error(HTTPStatus.NOT_FOUND, "not found")

  return Handler


class FootageServer(ThreadingHTTPServer):
  daemon_threads = True
  allow_reuse_address = True
  request_queue_size = 16
  app: FootageApp

  def handle_error(self, request, client_address):
    import sys
    if isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionResetError, TimeoutError)):
      return  # the browser went away (common when a video player seeks)
    super().handle_error(request, client_address)


def serve(log_root: str | None = None, host: str = "0.0.0.0", port: int = net.PORT, params=None, gate=None) -> FootageServer:
  if log_root is None:
    from openpilot.common.hardware.hw import Paths
    log_root = Paths.log_root()
  app = FootageApp(log_root, params, gate)
  try:
    auth.ensure_pin(app.params)
  except Exception:
    pass  # disk full: the settings page makes one later

  server = FootageServer((host, port), make_handler(app))
  server.app = app
  return server


IOPRIO_SET = {"aarch64": 30, "x86_64": 251}  # syscall numbers


def lowest_priority() -> None:
  """Lowest CPU priority and lowest best-effort disk priority, so recording and driving always come first."""
  try:
    os.setpriority(os.PRIO_PROCESS, 0, 19)
  except OSError:
    pass
  nr = IOPRIO_SET.get(platform.machine())
  if nr is not None:
    try:
      # ioprio_set(IOPRIO_WHO_PROCESS, this process, class best-effort (2) << 13 | level 7); threads made later inherit it
      ctypes.CDLL(None, use_errno=True).syscall(nr, 1, 0, (2 << 13) | 7)
    except Exception:
      pass


def main():
  lowest_priority()
  params = Params()
  gate = CarGate(params)
  server = serve(params=params, gate=gate)
  gate._on_close = server.app.cut_streams
  gate.start()
  try:
    server.serve_forever(poll_interval=1.0)
  except KeyboardInterrupt:
    pass
  finally:
    server.server_close()


if __name__ == "__main__":
  main()
