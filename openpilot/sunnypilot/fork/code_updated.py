#!/usr/bin/env python3
"""
Camry fork: background process for new builds of the fork (camry-custom on GitHub). Git work is in fork/code_update.py.

Whenever the comma has internet (car on or off) it asks GitHub every 5 minutes whether camry-custom has a newer commit.
If it has, it downloads all of it in the background (code, submodules incl. the panda code, model files), and the
driving screen shows the same full-screen card as settings from GitHub: the new commits and "once parked" /
"at next start". Nothing is installed before the driver answers.
- once parked: installs once the car is in Park (stopped, nothing engaged) with the cruise main button off, or off, then
  restarts the comma (user, 23 Dec 2026: never mid-drive). Main off as well (24 Dec): with main on, the restart cuts the
  cruise messages the car is waiting for and the cluster shows a cruise fault until the car is restarted (user's
  reading; the car's PCM_CRUISE_2 MAIN_ON / ACC_FAULTED). Tapped while driving it waits; switched off first, it
  installs at next start.
- at next start: launch_chffrplus.sh installs it at the next start, before openpilot starts.
- X (top right): closes the card without choosing; it comes back on the next drive (next start of the comma, or the
  car going from off to on).
Either way the comma then builds and pandad flashes the panda like after an update over ssh. A failed install goes back
to the old build and the camry fork page says why. While this is on, sunnypilot's own updater stays off, so the two
never touch the same files.
"""
import json
import os
import time

from openpilot.sunnypilot.fork import code_update as cu

PARAM = "ForkCodeUpdates"
STATE_PARAM = "ForkCodeUpdateState"
ANSWER_PARAM = "ForkCodeUpdateAnswer"   # from the screen: "<offer>:now" or "<offer>:start"
NOW, AT_START, LATER = cu.NOW, cu.AT_START, cu.LATER

CHECK_PERIOD = 300.     # s between checks after a good one (user, 22 Dec: every 5 minutes)
RETRY_PERIOD = 60.      # s after a failed one (no internet is the usual reason)
FIRST_CHECK_DELAY = 20. # s after start, out of the way while the car starts up
LOOP_PERIOD = 0.5
INSTALLING_MAX = 120.   # s the installing card may stay up if the restart doesn't come
NOTICE_TIME = cu.NOTICE_TIME
STOCK_FINALIZED_FLAG = "/data/safe_staging/finalized/.overlay_consistent"


class CodeUpdater:
  # wall-clock time on purpose: the page shows how long ago the last check was, across restarts
  def __init__(self, params, repo: str = cu.REPO_DIR, clock=time.time, installer=None, preparer=None,  # noqa: TID251
               rebooter=None, boot_id=None):
    self.params = params
    self.boot_id = boot_id if boot_id is not None else _read_boot_id()
    self.was_offroad: bool | None = None
    self.notice_until: float | None = None      # monotonic; a failed install's card goes away after NOTICE_TIME
    self.installing_until: float | None = None  # monotonic; only matters if a restart never came
    self.repo = repo
    self.clock = clock
    self.installer = installer or cu.install
    self.preparer = preparer or cu.prepare
    self.rebooter = rebooter or _reboot
    self.state = self._load()

  def _load(self) -> dict:
    try:
      raw = self.params.get(STATE_PARAM)
      state = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
      state = {}
    for key, default in (("current", ""), ("target", ""), ("subjects", []), ("count", 0), ("needs_network", False),
                         ("pending", False), ("offer", 0), ("decision", None), ("blocked", []), ("error", None),
                         ("checked", 0.), ("failed_target", ""), ("phase", "idle"), ("last", {}), ("notice", {}), ("dismissed_boot", None),
                         ("code_head", ""), ("failed_code", ""), ("settings_only_remote", "")):
      state.setdefault(key, default)
    if state["phase"] != "idle":
      state["phase"] = "idle"  # a restart mid-way: the next check sorts it out
    return state

  def save(self) -> None:
    try:
      self.params.put(STATE_PARAM, json.dumps(self.state, separators=(",", ":")))
    except Exception:
      pass

  # ---- after a start ----
  def startup(self) -> None:
    """Takes in what the start-up install did, and where the checkout is now."""
    if self.state["notice"]:  # from an earlier start: never shown again (24 Dec: no summary on every start)
      self.state["notice"] = {}
    result = cu.read_json(cu.RESULT_NAME)
    if result:
      self.take_result(result)
      cu.remove_file(cu.RESULT_NAME)
    try:
      self.state["current"] = cu.head(self.repo)
    except cu.UpdateError:
      pass
    if self.state["pending"] and self.state["target"] and self.state["target"] == self.state["current"]:
      self.state["pending"] = False
      self.state["decision"] = None
    if not self.state["pending"] or self.state["decision"] is None:
      cu.remove_file(cu.REQUEST_NAME)
    if self.state["dismissed_boot"] is not None and self.state["dismissed_boot"] != self.boot_id:
      self.state["dismissed_boot"] = None   # closed with X on an earlier drive: ask again
    try:  # sunnypilot's own updater is off while this runs; an update it left ready must not be swapped in
      os.unlink(STOCK_FINALIZED_FLAG)
    except OSError:
      pass

  def take_result(self, result: dict) -> None:
    self.state["last"] = {k: result.get(k) for k in ("ok", "from", "to", "why", "rolled_back", "at")}
    started = bool(result.get("from")) and result.get("ok") is not None
    if started and not result.get("ok"):  # only a failure gets a card, once, for NOTICE_TIME
      kept_old = result.get("rolled_back") or not result.get("recovered")
      self.state["notice_id"] = int(self.state.get("notice_id") or 0) + 1
      self.state["notice"] = {"ok": False, "to": result.get("to"), "why": result.get("why"), "kept_old": bool(kept_old),
                              "id": self.state["notice_id"]}
      self.notice_until = time.monotonic() + NOTICE_TIME
    else:
      self.state["notice"] = {}
    if result.get("ok"):
      self.state["pending"] = False
      self.state["decision"] = None
      self.state["error"] = None
      self.state["failed_target"] = ""
      self.state["failed_code"] = ""
    else:
      to = str(result.get("to") or "")
      if result.get("retry"):
        self.state["pending"] = False   # downloaded again at the next check, then asked again
        self.state["decision"] = None
      else:
        self.state["failed_target"] = to  # not offered again; a newer commit is (not just newer settings saves)
        self.state["failed_code"] = self.state.get("code_head") or to
        self.state["pending"] = False
        self.state["decision"] = None

  # ---- GitHub ----
  def check(self) -> bool:
    """One look at GitHub (and a download when there's something new). True when GitHub was reached."""
    try:
      remote = cu.remote_head(self.repo)
      self.state["checked"] = self.clock()
      self.state["error"] = None
      self.state["current"] = cu.head(self.repo)
      if remote == self.state["current"]:
        self._clear_offer()
        self.state["blocked"] = []
        return True
      if remote == self.state["target"] and (self.state["pending"] or remote == self.state["failed_target"]):
        return True  # already downloaded and offered (or it failed and isn't offered again)
      if remote == self.state["settings_only_remote"]:
        return True  # only phone settings saves since the installed build: nothing to install
      self.state["phase"] = "downloading"
      self.save()
      p = self.preparer(self.repo, remote)
      self.state["phase"] = "idle"
      self.state["current"] = p.current
      if p.status in ("up_to_date", "ahead"):
        self._clear_offer()
        self.state["blocked"] = []
      elif p.status == "settings_only":  # phone saves only: remote_settingsd applies them live, no card, no restart
        self._clear_offer()
        self.state["blocked"] = []
        self.state["settings_only_remote"] = p.target
      elif p.status == "blocked":
        self._clear_offer()
        self.state["target"] = p.target
        self.state["blocked"] = p.blocked[:5]
      else:
        self.state["blocked"] = []
        self.state["settings_only_remote"] = ""
        self._new_offer(p)
      return True
    except cu.UpdateError as e:
      self.state["phase"] = "idle"
      self.state["error"] = str(e)[:160]
    except Exception as e:  # never let a surprise stop the process; the page shows it
      self.state["phase"] = "idle"
      self.state["error"] = f"unexpected: {type(e).__name__}"
    return False

  def _clear_offer(self) -> None:
    if self.state["pending"]:
      cu.remove_file(cu.REQUEST_NAME)
    self.state["pending"] = False
    self.state["decision"] = None

  def _new_offer(self, p) -> None:
    code = getattr(p, "code_head", "") or p.target
    # the same code as the card already shows, with only phone settings saves on top: keep the card and the answer,
    # just install the newer commit (its settings file is harmless; remote_settingsd reads GitHub's copy anyway)
    same = self.state["pending"] and (p.target == self.state["target"] or code == self.state["code_head"])
    self.state.update(target=p.target, subjects=p.subjects[:cu.MAX_SUBJECTS], count=p.count, needs_network=p.needs_network,
                      code_head=code)
    if p.target == self.state["failed_target"] or code == self.state["failed_code"]:
      self.state["pending"] = False
      return
    if same and self.state["decision"] in (NOW, AT_START):
      try:  # the start-up install goes to the newer commit too
        cu.write_request(self.state["target"], self.state["current"], bool(self.state["needs_network"]))
      except OSError:
        pass
    if not same:
      cu.remove_file(cu.REQUEST_NAME)
      self.state["pending"] = True
      self.state["offer"] += 1      # the screen asks again, about the whole new list
      self.state["decision"] = None

  # ---- the driver's answer ----
  def take_answer(self, answer: str | None) -> bool:
    if not answer:
      return False
    offer, _, choice = str(answer).partition(":")
    if choice not in (NOW, AT_START, LATER) or offer != str(self.state["offer"]) or not self.state["pending"]:
      return False
    if choice == LATER:  # X: no answer, the card comes back on the next drive
      self.state["dismissed_boot"] = self.boot_id or "unknown"
      return True
    self.state["decision"] = choice
    try:  # both answers install at the next start if nothing else has by then
      cu.write_request(self.state["target"], self.state["current"], bool(self.state["needs_network"]))
    except OSError:
      pass
    return True

  def tick(self, now: float) -> bool:
    """Ends a failed install's card after NOTICE_TIME, and the installing card if no restart came. now: monotonic."""
    changed = False
    if self.state["notice"] and (self.notice_until is None or now >= self.notice_until):
      self.state["notice"] = {}
      self.notice_until = None
      changed = True
    if self.state["phase"] == "installing" and (self.installing_until is None or now >= self.installing_until):
      self.state["phase"] = "idle"
      self.installing_until = None
      changed = True
    return changed

  def new_drive(self, offroad: bool) -> bool:
    """The car going from off to on (with the comma staying on) is a new drive too: a card closed with X comes back."""
    started = self.was_offroad is True and not offroad
    self.was_offroad = offroad
    if started and self.state["dismissed_boot"] is not None:
      self.state["dismissed_boot"] = None
      return True
    return False

  def step(self, can_install_now: bool) -> bool:
    """can_install_now: car off, or in Park, stopped and not engaged. Installs a "now" answer. True when state changed."""
    if not (self.state["pending"] and self.state["decision"] == NOW and can_install_now):
      return False
    self.state["phase"] = "installing"
    self.state["phase_boot"] = self.boot_id
    self.save()
    result = self.installer(self.repo, self.state["target"], allow_network=bool(self.state["needs_network"]))
    self.state["phase"] = "idle"
    if result.get("ok"):
      cu.remove_file(cu.REQUEST_NAME)
      self.take_result(result)
      self.state["current"] = self.state["target"]
      self.state["phase"] = "installing"  # the card says so until the restart
      self.state["phase_boot"] = self.boot_id
      self.installing_until = time.monotonic() + INSTALLING_MAX
      self.save()
      self.rebooter()
      return True
    cu.remove_file(cu.REQUEST_NAME)
    self.take_result(result)
    return True


def cruise_main_off(sm) -> bool:
  """The car's cruise main button is off (carState.cruiseState.available, from PCM_CRUISE_2 MAIN_ON on the Camry).
  Missing or stale carState counts as on (fail closed: the install waits)."""
  try:
    if not (sm.seen["carState"] and sm.alive["carState"]):
      return False
    return not bool(sm["carState"].cruiseState.available)
  except (KeyError, AttributeError):
    return False


def _read_boot_id() -> str | None:
  try:
    with open("/proc/sys/kernel/random/boot_id") as f:
      return f.read().strip() or None
  except OSError:
    return None


def _reboot() -> None:
  try:
    from openpilot.common.hardware import HARDWARE
    HARDWARE.reboot(reason="fork update")
  except Exception:
    os.system("sudo reboot")


def main() -> None:
  try:
    os.nice(19)
  except OSError:
    pass
  try:  # disk too: idle class, so logging never waits on a download
    import subprocess
    subprocess.run(["ionice", "-c", "3", "-p", str(os.getpid())], capture_output=True, timeout=5)
  except Exception:
    pass
  import openpilot.cereal.messaging as messaging
  from openpilot.common.params import Params
  from openpilot.sunnypilot.fork.park import PARK_SERVICES, is_offroad, parked_idle_sm

  params = Params()
  updater = CodeUpdater(params)
  updater.startup()
  updater.save()
  sm = messaging.SubMaster(list(PARK_SERVICES))
  next_check = time.monotonic() + FIRST_CHECK_DELAY
  while True:
    sm.update(0)
    dirty = False
    try:
      answer = params.get(ANSWER_PARAM)
    except Exception:
      answer = None
    if answer:
      dirty = updater.take_answer(answer)
      try:
        params.remove(ANSWER_PARAM)
      except Exception:
        pass
    offroad = is_offroad(params)
    dirty = updater.new_drive(offroad) or dirty
    dirty = updater.step(offroad or (parked_idle_sm(sm) and cruise_main_off(sm))) or dirty
    dirty = updater.tick(time.monotonic()) or dirty
    now = time.monotonic()
    if now >= next_check:
      ok = updater.check()
      next_check = time.monotonic() + (CHECK_PERIOD if ok else RETRY_PERIOD)
      dirty = True
    if dirty:
      updater.save()
    time.sleep(LOOP_PERIOD)


if __name__ == "__main__":
  main()
