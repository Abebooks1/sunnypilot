#!/usr/bin/env python3
"""
Camry fork: settings the user changed in camry-settings.txt on GitHub (see fork/settings_file.py).

Whenever the comma has internet, every few minutes, this reads the file from the public fork (no account or token on
the device) and compares each line with what the file said last time. Lines that changed become a list of waiting
changes, and the driving screen asks (onroad/settings_prompt.py): "install now" or "at next start". Nothing is applied
before the driver answers. The answer comes back through the ForkRemoteSettingsAnswer param.
- install now: display and other settings go in at once; driving settings (park.FORK_DRIVING_KEYS) go in at once if
  cruise and steering are disengaged, otherwise the moment the driver disengages.
- at next start: the same, once the car is next started (a new boot, or the car going from off to on).
New changes in the file while a list waits make a new list, and the screen asks again.
Lines that didn't change are left alone, so changes made on the comma's screen or in sunnylink stay. Raising the
file's 'sync' number offers every line once.

It only writes param values (the same values the screen and sunnylink write); every process already re-reads these
params while running, so nothing restarts. Missing or stale car messages with the car on count as engaged (fail
closed). Runs at the lowest priority, outside driving: selfdrived ignores this process.
"""
import json
import os
import time
import urllib.error
import urllib.request

from openpilot.sunnypilot.fork import settings_file
from openpilot.sunnypilot.fork.park import FORK_DRIVING_KEYS, is_offroad

REPO = "Abebooks1/sunnypilot"
BRANCH = "camry-custom"
API_URL = f"https://api.github.com/repos/{REPO}/contents/{settings_file.FILE_NAME}?ref={BRANCH}"
RAW_URL = f"https://raw.githubusercontent.com/{REPO}/{BRANCH}/{settings_file.FILE_NAME}"
USER_AGENT = "sunnypilot-camry-fork-settings"

PARAM = "ForkRemoteSettings"            # the feature's own switch (process_config)
STATE_PARAM = "ForkRemoteSettingsState"  # what the file said last time, waiting changes, status for the page
ANSWER_PARAM = "ForkRemoteSettingsAnswer"  # from the screen: "<offer>:now" or "<offer>:start"
NOW, AT_START = "now", "start"
BOOT_ID_PATH = "/proc/sys/kernel/random/boot_id"

FETCH_PERIOD = 180.       # s between checks after a good one
RETRY_PERIOD = 60.        # s after a failed one (no internet is the usual reason)
FIRST_FETCH_DELAY = 20.   # s after start, so the check stays out of the way while the car starts up
API_PAUSE = 1800.         # s to use the plain file address only, after GitHub's API refused (it allows 60 an hour)
TIMEOUT = 15.             # s per request
LOOP_PERIOD = 0.5         # s, how often a waiting change is tried
ENGAGE_SERVICES = ("selfdriveState", "selfdriveStateSP")
HISTORY = 12              # applied changes kept for the page


def read_boot_id() -> str | None:
  try:
    with open(BOOT_ID_PATH) as f:
      return f.read().strip() or None
  except OSError:
    return None


def engaged(sm) -> bool:
  """Cruise or steering (MADS, lane nudges included) engaged. Stale or missing messages count as engaged."""
  try:
    if not all(sm.seen[s] and sm.alive[s] for s in ENGAGE_SERVICES):
      return True
    ss, sp = sm["selfdriveState"], sm["selfdriveStateSP"]
    return bool(ss.enabled) or bool(ss.active) or bool(sp.mads.active)
  except (KeyError, AttributeError):
    return True


def current_value(params, setting: settings_file.Setting):
  try:
    if setting.is_bool:
      return params.get_bool(setting.key)
    value = params.get(setting.key)
    return setting.default if value is None else setting.coerce(value)
  except (TypeError, ValueError):
    return setting.default


def write_value(params, setting: settings_file.Setting, value) -> None:
  if setting.is_bool:
    params.put_bool(setting.key, bool(value))
  elif setting.tenths:
    params.put(setting.key, round(float(value), 1))
  else:
    params.put(setting.key, int(value))


def fetch(etag: str | None, use_api: bool, opener=urllib.request.urlopen) -> tuple[int, str | None, str | None, str]:
  """(HTTP status, text or None when unchanged, etag, where). Raises OSError/urllib errors on failure."""
  url = API_URL if use_api else RAW_URL
  headers = {"User-Agent": USER_AGENT}
  if use_api:
    headers["Accept"] = "application/vnd.github.raw"
  if etag:
    headers["If-None-Match"] = etag
  request = urllib.request.Request(url, headers=headers)
  try:
    with opener(request, timeout=TIMEOUT) as response:
      body = response.read(settings_file.MAX_FILE_BYTES + 1)
      if len(body) > settings_file.MAX_FILE_BYTES:
        raise ValueError("file too big")
      return response.status, body.decode("utf-8"), response.headers.get("ETag"), "api" if use_api else "raw"
  except urllib.error.HTTPError as e:
    if e.code == 304:
      return 304, None, etag, "api" if use_api else "raw"
    raise


class RemoteSettings:
  # wall-clock time on purpose: the page shows how long ago the last check was, across restarts
  def __init__(self, params, opener=urllib.request.urlopen, clock=time.time, boot_id=None):  # noqa: TID251
    self.params = params
    self.opener = opener
    self.clock = clock
    self.boot_id = boot_id if boot_id is not None else read_boot_id()
    self.state = self._load()
    self.api_paused_until = 0.
    self.was_offroad: bool | None = None

  # ---- state kept in one param (survives restarts) ----
  def _load(self) -> dict:
    try:
      raw = self.params.get(STATE_PARAM)
      state = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
      state = {}
    state.setdefault("seen", {})        # key -> value the file had last time
    state.setdefault("sync", 0)
    state.setdefault("pending", {})     # key -> value changed in the file, not applied yet
    state.setdefault("offer", 0)        # bumped whenever the waiting list changes; the screen answers this number
    state.setdefault("decision", None)  # None (screen asks), "now", or "start"
    state.setdefault("decision_boot", None)
    state.setdefault("applied", [])     # [[unix time, key, shown value], ...] newest last
    state.setdefault("rejected", [])    # [[line, name, why], ...] from the last read of the file
    state.setdefault("ignored", [])
    state.setdefault("differs", [])     # keys where the file and the comma disagree (changed on the comma)
    state.setdefault("etag", None)
    state.setdefault("checked", 0.)     # unix time of the last good check
    state.setdefault("error", None)
    return state

  def save(self) -> None:
    try:
      self.params.put(STATE_PARAM, json.dumps(self.state, separators=(",", ":")))
    except Exception:
      pass

  # ---- file -> waiting changes ----
  def take_file(self, text: str) -> None:
    parsed = settings_file.parse(text)
    before_pending = dict(self.state["pending"])
    sync = parsed.sync if parsed.sync is not None else self.state["sync"]
    apply_all = sync != self.state["sync"]
    for key, value in parsed.values.items():
      setting = settings_file.BY_KEY[key]
      before = self.state["seen"].get(key, setting.default)
      if apply_all or value != before:
        if value == current_value(self.params, setting):
          self.state["pending"].pop(key, None)
        else:
          self.state["pending"][key] = value
      self.state["seen"][key] = value
    self.state["sync"] = sync
    self.state["rejected"] = [list(r) for r in parsed.rejected][:10]
    self.state["ignored"] = [list(i) for i in parsed.ignored][:10]
    self.state["differs"] = sorted(k for k, v in parsed.values.items()
                                   if k not in self.state["pending"] and v != current_value(self.params, settings_file.BY_KEY[k]))
    if self.state["pending"] != before_pending:
      self.state["offer"] += 1   # the screen asks again, about the whole list
      self.state["decision"] = None
      self.state["decision_boot"] = None
    if not self.state["pending"]:
      self.state["decision"] = None

  # ---- the driver's answer ----
  def take_answer(self, answer: str | None) -> bool:
    """Answer from the screen, "<offer>:now" or "<offer>:start". An answer to an older list is ignored."""
    if not answer:
      return False
    offer, _, choice = str(answer).partition(":")
    if choice not in (NOW, AT_START) or offer != str(self.state["offer"]) or not self.state["pending"]:
      return False
    self.state["decision"] = choice
    self.state["decision_boot"] = self.boot_id if choice == AT_START else None
    return True

  def car_started(self, offroad: bool) -> bool:
    """True once per off -> on change of the car seen by this process."""
    started = self.was_offroad is True and not offroad
    self.was_offroad = offroad
    return started

  def step(self, held: bool, offroad: bool) -> bool:
    """Applies the waiting list if the driver said so. True when the state changed."""
    started = self.car_started(offroad)
    changed = False
    if self.state["decision"] == AT_START and self.state["pending"]:
      boot = self.state["decision_boot"]
      if started or (boot is not None and self.boot_id is not None and boot != self.boot_id):
        self.state["decision"] = NOW
        self.state["decision_boot"] = None
        changed = True
    if self.state["decision"] == NOW:
      changed = self.apply_pending(held) or changed
      if not self.state["pending"]:
        self.state["decision"] = None
        changed = True
    return changed

  # ---- waiting changes -> params ----
  def apply_pending(self, held: bool) -> bool:
    """Applies what may go in now. held: cruise or steering engaged (driving settings wait). True when anything changed."""
    changed = False
    for key, value in list(self.state["pending"].items()):
      setting = settings_file.BY_KEY.get(key)
      if setting is None:
        self.state["pending"].pop(key)
        changed = True
        continue
      if held and key in FORK_DRIVING_KEYS:
        continue
      try:
        write_value(self.params, setting, value)
      except Exception:
        continue
      self.state["pending"].pop(key)
      self.state["applied"] = (self.state["applied"] + [[round(self.clock()), key, setting.show(value)]])[-HISTORY:]
      changed = True
    return changed

  # ---- one check of the file ----
  def check(self, now: float) -> bool:
    """Fetches the file once. True when it was reached (changed or not)."""
    try:
      text = None
      if now >= self.api_paused_until:
        try:
          _, text, etag, _ = fetch(self.state["etag"], True, self.opener)
          if text is not None:
            self.state["etag"] = etag
          api_ok = True
        except urllib.error.HTTPError as e:
          if e.code in (403, 429):
            self.api_paused_until = now + API_PAUSE
          api_ok = False
        if not api_ok:
          _, text, _, _ = fetch(None, False, self.opener)
      else:
        _, text, _, _ = fetch(None, False, self.opener)
      if text is not None:
        self.take_file(text)
      self.state["checked"] = self.clock()
      self.state["error"] = None
      return True
    except urllib.error.HTTPError as e:
      self.state["error"] = "file not found on GitHub" if e.code == 404 else f"GitHub answered {e.code}"
    except (ValueError, UnicodeDecodeError):
      self.state["error"] = "file unreadable"
    except OSError:  # URLError, timeouts, no network
      self.state["error"] = "no internet"
    return False


def _ago(seconds: float) -> str:
  if seconds < 90:
    return "just now"
  if seconds < 3600:
    return f"{round(seconds / 60)} min ago"
  if seconds < 86400:
    return f"{round(seconds / 3600)} h ago"
  return f"{round(seconds / 86400)} days ago"


def prompt_lines(state: dict, limit: int = 3) -> list[str]:
  """What the screen's prompt lists: 'brake glow: off', in the file's order, then '+N more'."""
  pending = state.get("pending") or {}
  lines = []
  for s in settings_file.SETTINGS:
    if s.key in pending:
      lines.append(f"{s.label}: {s.show(pending[s.key])}")
  if len(lines) > limit:
    lines = lines[:limit - 1] + [f"+{len(lines) - limit + 1} more"]
  return lines


def prompt_offer(state: dict) -> int | None:
  """The list number the screen should ask about, or None when there's nothing to ask."""
  if state.get("pending") and state.get("decision") is None:
    return int(state.get("offer") or 0)
  return None


def status_lines(state: dict, now: float, enabled: bool = True) -> tuple[str, str]:
  """Two short lines for the camry fork page."""
  if not enabled:
    return "turned off", "toggle is below"
  checked = float(state.get("checked") or 0)
  if checked <= 0:
    main = "waiting for internet" if state.get("error") else "not checked yet"
  elif now - checked < -60:  # clock not set yet after start
    main = "checked"
  else:
    main = f"checked {_ago(max(now - checked, 0))}"
  if state.get("error") and checked > 0:
    main += f", now {state['error']}"
  pending = state.get("pending") or {}
  rejected = state.get("rejected") or []
  applied = state.get("applied") or []
  decision = state.get("decision")
  if pending and decision is None:
    detail = f"{len(pending)} {'change' if len(pending) == 1 else 'changes'} to answer on the driving screen"
  elif pending and decision == AT_START:
    detail = f"{len(pending)} to install at next start"
  elif pending:
    detail = f"{len(pending)} waiting until you disengage"
  elif rejected:
    line, name, _why = rejected[0]
    more = f" (+{len(rejected) - 1})" if len(rejected) > 1 else ""
    detail = f"line {line} not used: {name}{more}"
  elif applied:
    _at, key, shown = applied[-1]
    setting = settings_file.BY_KEY.get(key)
    detail = f"last: {setting.label if setting else key} {shown}"
  elif state.get("differs"):
    detail = f"{len(state['differs'])} lines differ from the comma"
  else:
    detail = "nothing changed in the file"
  return main, detail


def main() -> None:
  try:
    os.nice(19)
  except OSError:
    pass
  import openpilot.cereal.messaging as messaging
  from openpilot.common.params import Params

  params = Params()
  rs = RemoteSettings(params)
  sm = messaging.SubMaster(list(ENGAGE_SERVICES))
  next_check = time.monotonic() + FIRST_FETCH_DELAY
  while True:
    sm.update(0)
    offroad = is_offroad(params)
    held = engaged(sm) and not offroad
    dirty = False
    try:
      answer = params.get(ANSWER_PARAM)
    except Exception:
      answer = None
    if answer:
      dirty = rs.take_answer(answer)
      try:
        params.remove(ANSWER_PARAM)
      except Exception:
        pass
    dirty = rs.step(held, offroad) or dirty
    now = time.monotonic()
    if now >= next_check:
      ok = rs.check(now)
      next_check = now + (FETCH_PERIOD if ok else RETRY_PERIOD)
      dirty = True
    if dirty:
      rs.save()
    time.sleep(LOOP_PERIOD)


if __name__ == "__main__":
  main()
