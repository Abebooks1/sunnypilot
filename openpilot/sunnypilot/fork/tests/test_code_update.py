"""Fork updates from the driving screen: download, install, undo and recovery against real git repos, plus the
background process's answers and the screen/page texts."""
import json
import os
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from openpilot.sunnypilot.fork import code_update as cu
from openpilot.sunnypilot.fork import code_updated as cud

OPENPILOT = Path(__file__).resolve().parents[3]
REPO_ROOT = OPENPILOT.parent

FAKE_LFS = r'''#!/usr/bin/env python3
"""Stand-in for the repo's lfs.py: same store layout (.git/lfs/objects), objects come from FAKE_LFS_STORE."""
import os, re, shutil, subprocess, sys
from pathlib import Path
POINTER_RE = re.compile(rb"\Aversion https://git-lfs\.github\.com/spec/v1\noid sha256:([0-9a-f]{64})\nsize ([0-9]+)\n\Z")
def git(*a): return subprocess.run(["git", *a], capture_output=True, check=True).stdout
# like the real lfs.py: refresh the index afterwards so filled-in files count as unchanged
ROOT = Path(git("rev-parse", "--show-toplevel").decode().strip())
GIT_DIR = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir").decode().strip())
def object_path(oid): return GIT_DIR / "lfs" / "objects" / oid[:2] / oid[2:4] / oid
def download_one(oid, size):
  dst = object_path(oid); dst.parent.mkdir(parents=True, exist_ok=True)
  shutil.copyfile(Path(os.environ["FAKE_LFS_STORE"]) / oid, dst); return dst
def parallel(fn, args): return [fn(*a) for a in args]
def pull():
  FAIL_MARK
  done = []
  for name in git("-C", str(ROOT), "ls-files").decode().splitlines():
    p = ROOT / name
    if p.is_file() and p.stat().st_size < 1024 and (m := POINTER_RE.match(p.read_bytes())):
      shutil.copyfile(object_path(m[1].decode()), p)
      done.append(name)
  if done:
    entries = git("-C", str(ROOT), "ls-files", "--stage", "-z", "--", *done)
    subprocess.run(["git", "update-index", "-z", "--index-info"], input=entries, capture_output=True, check=True)
    subprocess.run(["git", "update-index", "-q", "--refresh"], capture_output=True)
if __name__ == "__main__" and sys.argv[1] == "pull":
  pull()
'''


def sh(cwd, *args, check=True) -> str:
  p = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
  if check and p.returncode != 0:
    raise AssertionError(f"git {' '.join(args)}: {p.stderr}")
  return p.stdout.strip()


def lfs_pointer(store: Path, content: bytes) -> bytes:
  import hashlib
  oid = hashlib.sha256(content).hexdigest()
  (store / oid).write_bytes(content)
  return f"version https://git-lfs.github.com/spec/v1\noid sha256:{oid}\nsize {len(content)}\n".encode()


CLEAN = r'''import hashlib, sys
d = sys.stdin.buffer.read()
if d.startswith(b"version https://git-lfs.github.com/spec/v1\n"):
  sys.stdout.buffer.write(d)
else:
  sys.stdout.buffer.write(f"version https://git-lfs.github.com/spec/v1\noid sha256:{hashlib.sha256(d).hexdigest()}\nsize {len(d)}\n".encode())
'''


@pytest.fixture
def world(tmp_path, monkeypatch):
  """A GitHub stand-in (bare repos), the developer's clone, and the comma's checkout (on camry-custom)."""
  clean = tmp_path / "lfs_clean.py"   # the comma's LFS clean filter, so filled-in files match their pointers
  clean.write_text(CLEAN)
  for i, (k, v) in enumerate((("protocol.file.allow", "always"), ("user.name", "t"), ("user.email", "t@t"),
                              ("init.defaultBranch", "master"), ("advice.detachedHead", "false"),
                              ("commit.gpgsign", "false"), ("push.negotiate", "false"), ("core.hooksPath", "/dev/null"),
                              ("filter.lfs.clean", f"python3 {clean}"), ("filter.lfs.required", "false"))):
    monkeypatch.setenv(f"GIT_CONFIG_KEY_{i}", k)
    monkeypatch.setenv(f"GIT_CONFIG_VALUE_{i}", v)
  monkeypatch.setenv("GIT_CONFIG_COUNT", "10")
  monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")  # this machine's own git-lfs setup stays out
  monkeypatch.setattr(cu, "_login_path", os.environ.get("PATH", ""))
  work = tmp_path / "fork_update"
  monkeypatch.setattr(cu, "WORK_DIR", str(work))
  params_dir = tmp_path / "params"
  params_dir.mkdir()
  monkeypatch.setattr(cu, "PARAMS_DIR", str(params_dir))
  store = tmp_path / "lfs_store"
  store.mkdir()
  monkeypatch.setenv("FAKE_LFS_STORE", str(store))

  # opendbc stand-in: master plus the fork's branch opendbc-camry
  odbc_bare = tmp_path / "opendbc.git"
  sh(tmp_path, "init", "--bare", str(odbc_bare))
  odbc = tmp_path / "odbc_dev"
  sh(tmp_path, "clone", str(odbc_bare), str(odbc))
  (odbc / "safety.h").write_text("v1\n")
  sh(odbc, "add", ".")
  sh(odbc, "commit", "-m", "safety v1")
  sh(odbc, "push", "origin", "HEAD:master", "HEAD:opendbc-camry")

  bare = tmp_path / "sunnypilot.git"
  sh(tmp_path, "init", "--bare", str(bare))
  dev = tmp_path / "dev"
  sh(tmp_path, "clone", str(bare), str(dev))
  sh(dev, "checkout", "-b", "camry-custom")
  (dev / "code.py").write_text("x = 1\n")
  (dev / "other.py").write_text("y = 1\n")
  (dev / ".gitattributes").write_text("*.bin filter=lfs diff=lfs merge=lfs -text\n")
  (dev / "model.bin").write_bytes(lfs_pointer(store, b"model one" * 200))
  (dev / "lfs.py").write_text(FAKE_LFS.replace("FAIL_MARK", "pass"))
  sh(dev, "submodule", "add", "-b", "opendbc-camry", str(odbc_bare), "opendbc_repo")
  sh(dev, "add", ".")
  sh(dev, "commit", "-m", "first build")
  sh(dev, "push", "origin", "camry-custom")

  device = tmp_path / "device"
  sh(tmp_path, "clone", "--recurse-submodules", "-b", "camry-custom", str(bare), str(device))
  # the comma has the model file filled in (as after a real lfs pull)
  first_model = b"model one" * 200   # (its LFS store object is missing: going back must still work)
  (device / "model.bin").write_bytes(first_model)
  entries = subprocess.run(["git", "ls-files", "--stage", "-z", "model.bin"], cwd=device, capture_output=True).stdout
  subprocess.run(["git", "update-index", "-z", "--index-info"], cwd=device, input=entries, check=True)
  sh(device, "update-index", "-q", "--refresh", check=False)
  assert sh(device, "status", "--porcelain", "--untracked-files=no") == ""
  return NS(tmp=tmp_path, bare=bare, dev=dev, device=device, odbc=odbc, store=store, work=work, params_dir=params_dir)


def push_update(w, *, code="x = 2\n", model: bytes | None = b"model two" * 300, odbc_text="v2\n", lfs_fail=False,
                subject="fork: lane nudges hold the centre") -> str:
  (w.odbc / "safety.h").write_text(odbc_text)
  sh(w.odbc, "commit", "-am", "safety v2")
  sh(w.odbc, "push", "origin", "HEAD:opendbc-camry")   # only on the fork's branch, like the real opendbc-camry
  odbc_sha = sh(w.odbc, "rev-parse", "HEAD")
  sub = w.dev / "opendbc_repo"
  sh(sub, "fetch", "origin", "opendbc-camry")
  sh(sub, "checkout", odbc_sha)
  (w.dev / "code.py").write_text(code)
  if model is not None:
    (w.dev / "model.bin").write_bytes(lfs_pointer(w.store, model))
  if lfs_fail:
    (w.dev / "lfs.py").write_text(FAKE_LFS.replace("FAIL_MARK", "sys.exit('download broke')"))
  sh(w.dev, "add", ".")
  sh(w.dev, "commit", "-m", subject)
  sh(w.dev, "push", "origin", "camry-custom")
  return sh(w.dev, "rev-parse", "HEAD")


# ---------------- download ----------------

def test_up_to_date(world):
  p = cu.prepare(str(world.device))
  assert p.status == "up_to_date"


def test_download_gets_everything_and_changes_nothing(world):
  old = cu.head(str(world.device))
  target = push_update(world)
  p = cu.prepare(str(world.device))
  assert p.status == "ready" and p.target == target and p.current == old
  assert p.subjects == ["fork: lane nudges hold the centre"] and p.count == 1 and p.lfs == 1
  assert cu.head(str(world.device)) == old                                   # running build untouched
  assert (world.device / "code.py").read_text() == "x = 1\n"
  assert cu.missing_submodule_commits(str(world.device), target) == []       # opendbc commit from opendbc-camry
  files = cu.lfs_changes(str(world.device), old, target)
  assert [f.path for f in files] == ["model.bin"] and cu.lfs_missing(str(world.device), files) == []


def test_no_internet_is_reported(world):
  sh(world.device, "remote", "set-url", "origin", str(world.tmp / "nowhere.git"))
  with pytest.raises(cu.UpdateError):
    cu.prepare(str(world.device))


def test_wrong_branch_is_reported(world):
  sh(world.device, "checkout", "-b", "something-else")
  with pytest.raises(cu.UpdateError, match="not camry-custom"):
    cu.prepare(str(world.device))


def test_comma_ahead_is_not_offered(world):
  (world.device / "code.py").write_text("x = 9\n")
  sh(world.device, "commit", "-am", "local")
  assert cu.prepare(str(world.device)).status == "ahead"


def test_local_edit_the_build_would_overwrite_blocks(world):
  push_update(world)
  (world.device / "code.py").write_text("x = 'mine'\n")
  p = cu.prepare(str(world.device))
  assert p.status == "blocked" and p.blocked == ["code.py"]
  r = cu.install(str(world.device), p.target)
  assert not r["ok"] and "local edits" in r["why"] and not r["retry"]
  assert (world.device / "code.py").read_text() == "x = 'mine'\n"


# ---------------- install ----------------

def test_install_moves_everything_and_keeps_unrelated_edits(world):
  old = cu.head(str(world.device))
  target = push_update(world)
  (world.device / "other.py").write_text("y = 'my edit'\n")   # like the qrcode files that show as modified
  cu.prepare(str(world.device))
  r = cu.install(str(world.device), target)
  assert r["ok"], r
  assert r["from"] == old and r["to"] == target
  assert cu.head(str(world.device)) == target
  assert cu.current_branch(str(world.device)) == "camry-custom"
  assert (world.device / "code.py").read_text() == "x = 2\n"
  assert (world.device / "opendbc_repo" / "safety.h").read_text() == "v2\n"
  assert (world.device / "model.bin").read_bytes() == b"model two" * 300
  assert (world.device / "other.py").read_text() == "y = 'my edit'\n"
  assert not (world.work / cu.INPROGRESS_NAME).exists()


def test_install_without_download_does_nothing(world):
  old = cu.head(str(world.device))
  target = push_update(world)
  r = cu.install(str(world.device), target)
  assert not r["ok"] and r["retry"] and cu.head(str(world.device)) == old


def test_failed_install_goes_back(world):
  old = cu.head(str(world.device))
  target = push_update(world, lfs_fail=True)
  cu.prepare(str(world.device))
  r = cu.install(str(world.device), target)
  assert not r["ok"] and "model files didn't go in" in r["why"] and r["rolled_back"]
  assert cu.head(str(world.device)) == old
  assert (world.device / "code.py").read_text() == "x = 1\n"
  assert (world.device / "opendbc_repo" / "safety.h").read_text() == "v1\n"
  assert (world.device / "model.bin").read_bytes() == b"model one" * 200


def test_install_with_no_lfs_change_never_runs_lfs(world):
  target = push_update(world, model=None, lfs_fail=True)   # broken lfs.py, but no LFS file changes
  cu.prepare(str(world.device))
  r = cu.install(str(world.device), target)
  assert r["ok"], r


def test_power_cut_mid_install_is_finished_at_start(world):
  old = cu.head(str(world.device))
  target = push_update(world)
  cu.prepare(str(world.device))
  # cut off after the checkout, before submodules and model files
  sh(world.device, *cu.NO_LFS, "reset", "--keep", target)
  cu._write_json(cu.INPROGRESS_NAME, {"target": target, "old": old})
  assert cu.boot(str(world.device)) == 0 or cu.head(str(world.device)) == target
  assert cu.head(str(world.device)) == target
  assert (world.device / "opendbc_repo" / "safety.h").read_text() == "v2\n"
  assert (world.device / "model.bin").read_bytes() == b"model two" * 300
  result = cu.read_json(cu.RESULT_NAME)
  assert result["ok"] and result["recovered"]
  assert not (world.work / cu.INPROGRESS_NAME).exists()


def test_boot_installs_the_answered_build(world):
  old = cu.head(str(world.device))
  target = push_update(world)
  cu.prepare(str(world.device))
  cu.write_request(target, old)
  assert cu.boot(str(world.device)) == 0
  assert cu.head(str(world.device)) == target
  assert not (world.work / cu.REQUEST_NAME).exists()
  assert cu.read_json(cu.RESULT_NAME)["ok"]


def test_boot_with_toggle_off_installs_nothing(world):
  old = cu.head(str(world.device))
  target = push_update(world)
  cu.prepare(str(world.device))
  cu.write_request(target, old)
  (world.params_dir / cu.TOGGLE_PARAM).write_text("0")
  assert cu.boot(str(world.device)) == 1
  assert cu.head(str(world.device)) == old and not (world.work / cu.REQUEST_NAME).exists()


def test_boot_with_nothing_to_do(world):
  assert cu.boot(str(world.device)) == 1
  assert cu.main(["x", "boot"]) == 1


# ---------------- background process ----------------

class FakeParams:
  def __init__(self):
    self.store = {}

  def get(self, k, block=False, return_default=False):
    return self.store.get(k)

  def get_bool(self, k, block=False):
    return bool(self.store.get(k))

  def put(self, k, v, block=False):
    self.store[k] = v

  def put_bool(self, k, v, block=False):
    self.store[k] = bool(v)

  def remove(self, k):
    self.store.pop(k, None)


class Harness:
  def __init__(self, monkeypatch, tmp_path):
    monkeypatch.setattr(cu, "WORK_DIR", str(tmp_path / "work"))
    self.remote = "b" * 40
    self.head = "a" * 40
    monkeypatch.setattr(cu, "remote_head", lambda repo: self.remote)
    monkeypatch.setattr(cu, "head", lambda repo: self.head)
    self.prepared = []
    self.installs = []
    self.reboots = 0
    self.install_result = {"ok": True, "why": "", "retry": False}
    self.params = FakeParams()

    def preparer(repo, remote):
      self.prepared.append(remote)
      return cu.Prepared("ready", self.head, remote, ["fork: lane nudges hold the centre", "fork: earlier start"], 2)

    def installer(repo, target, allow_network=False):
      self.installs.append(target)
      return dict(self.install_result, to=target, **{"from": self.head})

    def rebooter():
      self.reboots += 1
    self.u = cud.CodeUpdater(self.params, repo="/x", clock=lambda: 1000.0, installer=installer, preparer=preparer,
                             rebooter=rebooter)


@pytest.fixture
def h(monkeypatch, tmp_path):
  return Harness(monkeypatch, tmp_path)


def test_new_build_is_offered_once(h):
  assert h.u.check()
  assert h.u.state["pending"] and h.u.state["offer"] == 1 and cu.prompt_offer(h.u.state) == 1
  assert h.u.check()
  assert h.prepared == [h.remote] and h.u.state["offer"] == 1


def test_now_waits_for_park_then_installs_and_restarts(h):
  h.u.check()
  assert not h.u.step(True) and h.installs == []               # nothing before the answer
  assert h.u.take_answer("1:now")
  assert cu.read_json(cu.REQUEST_NAME)["target"] == h.remote   # switched off before Park: next start installs it
  assert not h.u.step(False) and h.installs == []              # driving: never mid-drive (user, 23 Dec)
  assert h.u.step(True)
  assert h.installs == [h.remote] and h.reboots == 1
  assert not h.u.state["pending"] and h.u.state["last"]["ok"]
  assert cu.read_json(cu.REQUEST_NAME) is None
  assert cu.installing(h.u.state, h.u.boot_id) and cu.notice(h.u.state) is None
  # after the restart: no summary, no installing card, on this start or any later one (user, 24 Dec)
  h.head = h.remote
  h.u.save()
  for boot in ("boot-after", "boot-later", "boot-after"):
    again = cud.CodeUpdater(h.params, repo="/x", clock=lambda: 1000.0, boot_id=boot)  # same clock reading each start
    again.startup()
    again.save()
    assert cu.notice(again.state) is None and not cu.installing(again.state, boot)
    assert cu.prompt_offer(again.state) is None


def test_installing_card_ends_without_a_restart(h):
  h.u.check()
  h.u.take_answer("1:now")
  h.u.step(True)
  assert cu.installing(h.u.state, h.u.boot_id)
  assert not cu.installing(h.u.state, "another start")
  assert not h.u.tick(0.0)
  assert h.u.tick(1e12) and not cu.installing(h.u.state, h.u.boot_id)


def test_at_next_start_leaves_it_to_the_start(h):
  h.u.check()
  assert h.u.take_answer("1:start")
  assert not h.u.step(True) and h.installs == []
  assert cu.read_json(cu.REQUEST_NAME)["target"] == h.remote


def test_x_closes_the_card_until_the_next_drive(h, monkeypatch):
  h.u.boot_id = "boot-1"
  h.u.check()
  assert h.u.take_answer("1:later")
  assert h.u.state["decision"] is None and h.u.state["pending"] and cu.prompt_offer(h.u.state) is None
  assert cu.read_json(cu.REQUEST_NAME) is None                 # nothing chosen, nothing installs
  assert cu.status_lines(h.u.state, 1000.0)[1].endswith("card closed, back next drive")
  assert not h.u.step(True) and h.installs == []
  h.u.check()
  assert cu.prompt_offer(h.u.state) is None                    # stays closed for the rest of this drive
  # next drive = next start of the comma (the car cuts its power) ...
  h.u.save()
  again = cud.CodeUpdater(h.params, repo="/x", boot_id="boot-2")
  again.startup()
  assert cu.prompt_offer(again.state) == 1
  # ... or the car going from off to on with the comma still on
  assert again.take_answer("1:later") and cu.prompt_offer(again.state) is None
  assert not again.new_drive(False)
  assert not again.new_drive(True)
  assert again.new_drive(False) and cu.prompt_offer(again.state) == 1
  # an answer still works after reopening
  assert again.take_answer("1:start") and again.state["decision"] == "start"


def test_once_parked_also_waits_for_cruise_main_off():
  class SM:
    def __init__(self, seen=True, alive=True, main_on=False):
      self.seen, self.alive = {"carState": seen}, {"carState": alive}
      self.cs = NS(cruiseState=NS(available=main_on))

    def __getitem__(self, k):
      return self.cs
  assert cud.cruise_main_off(SM(main_on=False))
  assert not cud.cruise_main_off(SM(main_on=True))
  assert not cud.cruise_main_off(SM(seen=False)) and not cud.cruise_main_off(SM(alive=False))   # fail closed
  src = (OPENPILOT / "sunnypilot/fork/code_updated.py").read_text()
  assert "updater.step(offroad or (parked_idle_sm(sm) and cruise_main_off(sm)))" in src


def test_old_or_bad_answers_are_ignored(h):
  h.u.check()
  assert not h.u.take_answer("0:now")
  assert not h.u.take_answer("1:soon")
  assert h.u.state["decision"] is None


def test_newer_build_asks_again(h):
  h.u.check()
  h.u.take_answer("1:start")
  h.remote = "c" * 40
  h.u.check()
  assert h.u.state["offer"] == 2 and h.u.state["decision"] is None and h.u.state["target"] == h.remote
  assert cu.read_json(cu.REQUEST_NAME) is None


def test_failed_install_is_not_offered_again(h):
  h.install_result = {"ok": False, "why": "local edits on the comma would be lost: code.py", "retry": False,
                      "rolled_back": False}
  h.u.check()
  h.u.take_answer("1:now")
  h.u.step(True)
  assert h.reboots == 0 and not h.u.state["pending"] and h.u.state["failed_target"] == h.remote
  h.u.check()
  assert not h.u.state["pending"] and cu.prompt_offer(h.u.state) is None
  assert "didn't install" in cu.status_lines(h.u.state, 1000.0)[1]
  title, lines = cu.notice(h.u.state)[1:]
  assert title.endswith("not installed") and lines == ["local edits on the comma would be lost: code.py",
                                                       "the old build is still on"]
  # shown once: gone after about 30 s, and never again at a later start
  assert not h.u.tick(__import__("time").monotonic()) and cu.notice(h.u.state) is not None
  assert h.u.tick(__import__("time").monotonic() + cud.NOTICE_TIME + 1) and cu.notice(h.u.state) is None
  h.u.state["notice"] = {"ok": False, "to": h.remote, "why": "x", "id": 5}
  h.u.save()
  later = cud.CodeUpdater(h.params, repo="/x", boot_id="next start")
  later.startup()
  assert cu.notice(later.state) is None


def test_failed_start_install_shows_once_at_that_start(h):
  cu._write_json(cu.RESULT_NAME, {"ok": False, "from": h.head, "to": h.remote, "why": "no internet", "retry": True})
  h.u.startup()
  assert cu.notice(h.u.state)[1] == f"fork update {h.remote[:7]} not installed"
  h.u.save()
  again = cud.CodeUpdater(h.params, repo="/x", boot_id="the start after")
  again.startup()
  assert cu.notice(again.state) is None


def test_retryable_failure_downloads_and_asks_again(h):
  h.install_result = {"ok": False, "why": "not downloaded yet: opendbc_repo 1234567", "retry": True}
  h.u.check()
  h.u.take_answer("1:now")
  h.u.step(True)
  h.u.check()
  assert h.prepared == [h.remote, h.remote] and h.u.state["pending"] and h.u.state["offer"] == 2


def test_up_to_date_clears_the_offer(h):
  h.u.check()
  h.head = h.remote
  h.u.check()
  assert not h.u.state["pending"] and cu.status_lines(h.u.state, 1000.0)[1] == "up to date"


def test_startup_takes_in_the_start_install(h):
  h.u.check()
  h.u.take_answer("1:start")
  cu._write_json(cu.RESULT_NAME, {"ok": True, "from": h.head, "to": h.remote, "why": "", "rolled_back": False})
  h.head = h.remote
  h.u.startup()
  assert not h.u.state["pending"] and h.u.state["current"] == h.remote
  assert cu.read_json(cu.RESULT_NAME) is None
  assert cu.status_lines(h.u.state, 1000.0)[1] == "up to date, last update installed"


def test_errors_show_on_the_page(h, monkeypatch):
  def offline(repo):
    raise cu.UpdateError("no internet")
  monkeypatch.setattr(cu, "remote_head", offline)
  assert not h.u.check()
  assert cu.status_lines(h.u.state, 1000.0)[0] == "waiting for internet"


def test_state_survives_a_restart(h):
  h.u.check()
  h.u.save()
  again = cud.CodeUpdater(h.params, repo="/x", clock=lambda: 1000.0)
  assert again.state["pending"] and again.state["offer"] == 1 and again.state["target"] == h.remote


# ---------------- texts ----------------

def test_card_texts():
  state = {"pending": True, "offer": 3, "decision": None, "target": "f505d6f0" + "0" * 32,
           "subjects": ["fork: lane nudges start earlier", "fork: full screen card", "fix x", "fix y"], "count": 4}
  assert cu.prompt_title(state) == "fork update f505d6f"
  # two lines of commits, then what "once parked" waits for (24 Dec: Park and cruise main off)
  assert cu.prompt_lines(state, 3) == ["Lane nudges start earlier", "+3 more", cu.PARKED_HINT]
  assert cu.prompt_lines(dict(state, subjects=state["subjects"][:2], count=2), 3) == ["Lane nudges start earlier",
                                                                                     "Full screen card", cu.PARKED_HINT]
  assert "cruise off" in cu.PARKED_HINT and "Park" in cu.PARKED_HINT
  assert cu.prompt_offer(dict(state, decision="now")) is None


def test_page_texts():
  base = {"current": "a" * 40, "checked": 1000.0, "target": "b" * 40}
  assert cu.status_lines({}, 0, enabled=False) == ("turned off", "toggle is below")
  assert cu.status_lines(dict(base, pending=True, decision="now"), 1050.0) == ("aaaaaaa, checked just now",
                                                                               "bbbbbbb installs in Park, cruise off")
  assert cu.status_lines(dict(base, pending=True, decision="start"), 1100.0)[1] == "bbbbbbb installs at next start"
  assert cu.status_lines(dict(base, blocked=["code.py"]), 1100.0)[1] == "bbbbbbb blocked by local edits: code.py"


# ---------------- wiring ----------------

def test_checks_every_5_minutes():
  # the user's pick (22 Dec); git ls-remote isn't GitHub's 60-an-hour API, so this is well within limits
  assert cud.CHECK_PERIOD == 300 and cud.RETRY_PERIOD <= cud.CHECK_PERIOD and cud.FIRST_CHECK_DELAY <= 30


def test_wiring():
  procs = (OPENPILOT / "system/manager/process_config.py").read_text()
  assert 'PythonProcess("fork_code_updated", "openpilot.sunnypilot.fork.code_updated", fork_code_updates' in procs
  assert 'PythonProcess("updated", "openpilot.system.updated.updated", stock_updater' in procs
  assert "'fork_code_updated'" in (OPENPILOT / "selfdrive/selfdrived/selfdrived.py").read_text()
  keys = (OPENPILOT / "common/params_keys.h").read_text()
  for key, kind in (("ForkCodeUpdates", 'BOOL, "1"'), ("ForkCodeUpdateState", "STRING"), ("ForkCodeUpdateAnswer", "STRING")):
    assert re.search(rf'\{{"{key}", \{{[^}}]*{kind}', keys), key
  launch = (REPO_ROOT / "launch_chffrplus.sh").read_text()
  hook = launch.index("code_update.py\" boot")
  assert hook < launch.index("ln -sfn \"$(pwd)\" /data/pythonpath") and hook < launch.index("agnos_init\n  fi")
  assert f"/data/fork_update/{cu.REQUEST_NAME}" in launch and f"/data/fork_update/{cu.INPROGRESS_NAME}" in launch
  assert cu.REPO_DIR == str(REPO_ROOT)
  # the start-up part must run before anything is set up: standard library only
  src = (OPENPILOT / "sunnypilot/fork/code_update.py").read_text()
  assert "import openpilot" not in src and "from openpilot" not in src
  assert cud.ANSWER_PARAM == "ForkCodeUpdateAnswer" and cud.STATE_PARAM == "ForkCodeUpdateState"
  assert json.loads(json.dumps(cud.CodeUpdater(FakeParams(), repo="/x").state))["phase"] == "idle"


def _prompt_module(monkeypatch):
  import importlib
  import sys
  import types
  from unittest import mock
  app = types.ModuleType("openpilot.system.ui.lib.application")
  app.gui_app = mock.MagicMock()
  app.FontWeight = mock.MagicMock()
  tm = types.ModuleType("openpilot.system.ui.lib.text_measure")
  tm.measure_text_cached = mock.MagicMock()
  monkeypatch.setitem(sys.modules, "openpilot.system.ui.lib.application", app)
  monkeypatch.setitem(sys.modules, "openpilot.system.ui.lib.text_measure", tm)
  monkeypatch.delitem(sys.modules, "openpilot.selfdrive.ui.sunnypilot.mici.onroad.settings_prompt", raising=False)
  return importlib.import_module("openpilot.selfdrive.ui.sunnypilot.mici.onroad.settings_prompt")


def test_screen_card_asks_settings_first_then_the_build(monkeypatch):
  sp = _prompt_module(monkeypatch)
  from openpilot.sunnypilot.fork import remote_settingsd as rsd
  p = FakeParams()
  p.put_bool(cud.PARAM, True)
  p.put_bool(rsd.PARAM, True)
  build = {"pending": True, "offer": 4, "decision": None, "target": "c" * 40, "subjects": ["fork: a"], "count": 1}
  p.put(cud.STATE_PARAM, json.dumps(build))
  p.put(rsd.STATE_PARAM, json.dumps({"pending": {"ForkBrakeGlow": False}, "offer": 2, "decision": None}))
  source, offer, title, lines, installing = sp.choose(p, {sp.SETTINGS: None, sp.CODE: None})
  assert (source, offer, title, installing) == (sp.SETTINGS, 2, sp.TITLE, False)
  source, offer, title, lines, installing = sp.choose(p, {sp.SETTINGS: 2, sp.CODE: None})   # settings answered
  assert (source, offer, title, lines) == (sp.CODE, 4, "fork update ccccccc", ["A", cu.PARKED_HINT])
  card = (OPENPILOT / "selfdrive/ui/sunnypilot/mici/onroad/settings_prompt.py").read_text()
  assert sp.CODE_NOW_LABEL == "once parked" and sp.NOW_LABEL == "install now"   # settings card keeps its label
  assert "CODE_NOW_LABEL if self._source == CODE else NOW_LABEL" in card
  assert sp.choose(p, {sp.SETTINGS: 2, sp.CODE: 4})[1] is None
  p.put(cud.STATE_PARAM, json.dumps(dict(build, phase="installing", phase_boot="b1")))
  source, offer, title, lines, installing = sp.choose(p, {sp.SETTINGS: 2, sp.CODE: None}, "b1")
  assert installing and offer is None and title == sp.INSTALLING_TITLE
  assert not sp.choose(p, {sp.SETTINGS: 2, sp.CODE: None}, "b2")[4]   # a later start never shows it
  p.put_bool(cud.PARAM, False)
  assert sp.choose(p, {sp.SETTINGS: 2, sp.CODE: None})[1] is None and not sp.choose(p, {sp.SETTINGS: 2})[4]

  prompt = sp.SettingsPrompt(params=p)
  prompt._source, prompt._offer, prompt._pressed = sp.CODE, 4, cu.LATER   # the X
  monkeypatch.setattr(prompt, "_button_at", lambda pos: cu.LATER)
  prompt.release(None)
  assert p.get(cud.ANSWER_PARAM) == "4:later" and not prompt.showing()
  prompt._source, prompt._offer, prompt._pressed = sp.CODE, 4, cu.NOW
  monkeypatch.setattr(prompt, "_button_at", lambda pos: cu.NOW)
  prompt.release(None)
  assert p.get(cud.ANSWER_PARAM) == "4:now" and p.get(rsd.ANSWER_PARAM) is None and not prompt.showing()


def test_screen_says_how_the_install_ended_and_a_tap_hides_it(monkeypatch):
  sp = _prompt_module(monkeypatch)
  p = FakeParams()
  p.put_bool(cud.PARAM, True)
  p.put(cud.STATE_PARAM, json.dumps({"notice": {"ok": False, "to": "d" * 40, "why": "no internet", "kept_old": True,
                                                "id": 3}}))
  prompt = sp.SettingsPrompt(params=p)
  prompt.update()
  assert prompt.showing() and prompt._title == "fork update ddddddd not installed"
  assert prompt._lines == ["no internet", "the old build is still on"] and prompt._offer is None
  prompt.release(None)
  assert not prompt.showing()
  prompt._read_at = -1e9
  prompt.update()
  assert not prompt.showing()   # once tapped away it stays away
  p.put(cud.STATE_PARAM, json.dumps({"notice": {"ok": True, "to": "d" * 40, "id": 4}}))
  prompt._read_at = -1e9
  prompt.update()
  assert not prompt.showing()   # a good install shows no summary


def test_whole_way_with_real_git(world):
  """The background process with the real download and install: GitHub push -> card -> install now in Park."""
  params = FakeParams()
  reboots = []
  u = cud.CodeUpdater(params, repo=str(world.device), clock=lambda: 1000.0, rebooter=lambda: reboots.append(1))
  u.startup()
  assert u.check() and not u.state["pending"]
  target = push_update(world)
  assert u.check() and u.state["pending"] and u.state["target"] == target
  assert cu.prompt_lines(u.state) == ["Lane nudges hold the centre", cu.PARKED_HINT]
  assert u.take_answer(f"{u.state['offer']}:now")
  assert not u.step(False) and cu.head(str(world.device)) != target   # driving: waits
  assert u.step(True) and reboots == [1]
  assert cu.head(str(world.device)) == target and u.state["last"]["ok"]


def test_x_sits_top_right_above_the_buttons_and_clear_of_the_text():
  card = (OPENPILOT / "selfdrive/ui/sunnypilot/mici/onroad/settings_prompt.py").read_text()
  v = {k: int(re.search(rf"^{k} = (\d+)", card, flags=re.M).group(1))
       for k in ("PAD", "TITLE_SIZE", "BUTTON_H", "CLOSE_SIZE", "CLOSE_MARGIN")}
  height = 240
  close_bottom = v["CLOSE_MARGIN"] + v["CLOSE_SIZE"]
  assert close_bottom <= v["PAD"] + v["TITLE_SIZE"] + 10        # above the first line of text
  assert close_bottom < height - v["PAD"] - v["BUTTON_H"]       # above the buttons
  assert "closable = self._source == CODE and self._offer is not None" in card   # only the fork update card


# ---------------- the build after an install (24 Dec 2026: UI died on a key the stale params library didn't know) ----

def _sconsign(repo: Path) -> Path:
  f = repo / ".sconsign.dblite"
  f.write_bytes(b"recorded time stamps")
  return f


def test_install_makes_the_next_build_read_contents(world):
  target = push_update(world)
  cu.prepare(str(world.device))
  sign = _sconsign(world.device)
  cu._write_text(cu.BUILT_NAME, cu.head(str(world.device)))
  assert cu.install(str(world.device), target)["ok"]
  assert not sign.exists() and cu.read_json(cu.BUILT_NAME) is None and not (world.work / cu.BUILT_NAME).exists()


def test_rollback_and_recovery_also_make_the_build_read_contents(world):
  old = cu.head(str(world.device))
  target = push_update(world, lfs_fail=True)
  cu.prepare(str(world.device))
  sign = _sconsign(world.device)
  r = cu.install(str(world.device), target)
  assert not r["ok"] and r["rolled_back"] and not sign.exists()
  sign = _sconsign(world.device)
  cu._write_json(cu.INPROGRESS_NAME, {"target": old, "old": old})
  cu.boot(str(world.device))
  assert not sign.exists()


def test_same_clock_at_every_start_still_rebuilds(world):
  """The comma's clock reads the same time at each start: a changed file can carry the exact time stamp scons
  recorded for the old one. The check at start goes by the commit, never by time stamps."""
  repo = str(world.device)
  sign = _sconsign(world.device)
  cu.mark_built(repo)
  assert not cu.prebuild(repo) and sign.exists()             # same commit, clean build: scons's record stays
  stamp = os.stat(world.device / "code.py").st_mtime_ns
  target = push_update(world)
  cu.prepare(repo)
  sh(world.device, *cu.NO_LFS, "reset", "--keep", target)    # e.g. an update over ssh, or the old installer
  os.utime(world.device / "code.py", ns=(stamp, stamp))      # new content, the old time stamp
  sign = _sconsign(world.device)
  assert cu.prebuild(repo) and not sign.exists()             # still made to read contents
  sign = _sconsign(world.device)
  assert cu.prebuild(repo) and not sign.exists()             # and again at every start until a build finishes
  cu.mark_built(repo)
  sign = _sconsign(world.device)
  assert not cu.prebuild(repo) and sign.exists()
  assert (world.work / cu.BUILT_NAME).read_text().strip() == target


def _launch_build_part() -> str:
  launch = (REPO_ROOT / "launch_chffrplus.sh").read_text()
  start = launch.index('  if [ ! -f "$DIR/prebuilt" ]; then')
  end = launch.index("  ./manager.py")
  return launch[start:end]


@pytest.mark.parametrize("build_ok", [True, False])
def test_start_up_build_records_only_a_clean_build(world, build_ok):
  """Runs launch_chffrplus.sh's own build lines with a stand-in build.py: an interrupted or failed build is not
  recorded, so the next start makes scons read contents again (manager.py starts either way)."""
  import shutil
  fork = world.device / "openpilot" / "sunnypilot" / "fork"
  fork.mkdir(parents=True)
  shutil.copy(OPENPILOT / "sunnypilot/fork/code_update.py", fork / "code_update.py")
  manager = world.device / "openpilot" / "system" / "manager"
  manager.mkdir(parents=True)
  (manager / "build.py").write_text(f"#!/bin/sh\nexit {0 if build_ok else 1}\n")
  (manager / "build.py").chmod(0o755)
  sign = _sconsign(world.device)
  script = f'DIR="{world.device}"\ncd "$DIR/openpilot/system/manager"\n' + _launch_build_part()
  env = dict(os.environ, FORK_UPDATE_DIR=str(world.work))
  p = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env)
  assert p.returncode == 0, p.stderr
  assert not sign.exists()                                    # nothing built cleanly before: contents are read
  built = world.work / cu.BUILT_NAME
  if build_ok:
    assert built.read_text().strip() == cu.head(str(world.device))
  else:
    assert not built.exists()
  launch = (REPO_ROOT / "launch_chffrplus.sh").read_text()
  assert launch.index("prebuild") < launch.index("./build.py") < launch.index('code_update.py" built') < \
    launch.index("  ./manager.py")


# ---------------- a settings key the built params library doesn't know yet ----------------

def _real_params(monkeypatch, known: set[str]):
  """The repo's own common/params.py on a stand-in for the compiled library that knows only `known`."""
  import ctypes
  import importlib.util

  class Fn:
    def __init__(self, f):
      self.f = f
      self.argtypes = self.restype = None

    def __call__(self, *a):
      return self.f(*a)

  store: dict[bytes, bytes] = {}
  empty = lambda *a: None  # noqa: E731
  fns = {
    "params_last_error": lambda: None,
    "params_create": lambda *a: 1,
    "params_check_key": lambda p, k: k.decode() in known,
    "params_get_key_type": lambda p, k: 1,
    "params_get_bool": lambda p, k, b: store.get(k) == b"1",
    "params_put_bool": lambda p, k, v, b: store.__setitem__(k, b"1" if v else b"0") or 0,
  }

  class Lib:
    def __getattr__(self, name):
      return Fn(fns.get(name, empty))

  monkeypatch.setattr(ctypes, "CDLL", lambda *a, **k: Lib())
  spec = importlib.util.spec_from_file_location("real_params_for_test", OPENPILOT / "common/params.py")
  mod = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(mod)
  return mod, store


def test_ui_survives_a_fork_key_the_library_does_not_know(monkeypatch):
  mod, store = _real_params(monkeypatch, {"ForkBrakeGlow", "IsOffroad"})
  p = mod.Params()
  # stock behaviour everywhere else: an unknown key raises (driving processes are unchanged)
  with pytest.raises(mod.UnknownKeyName):
    p.get_bool("ForkComfortLearn")
  # the UI opts in: unknown Fork keys read as unset, writes are skipped
  mod.SOFT_UNKNOWN_PREFIXES = (b"Fork",)
  assert p.get_bool("ForkComfortLearn") is False
  assert p.get("ForkComfortLevel") is None and p.get_default_value("ForkComfortLevel") is None
  p.put_bool("ForkComfortLearn", True)
  p.put("ForkComfortLevel", 5)
  p.remove("ForkComfortLevel")
  assert store == {}
  with pytest.raises(mod.UnknownKeyName):                    # only the listed prefix
    p.get_bool("SomethingElse")
  p.put_bool("ForkBrakeGlow", True)                          # known keys work as before
  assert p.get_bool("ForkBrakeGlow") is True


def test_ui_process_opts_in_before_anything_reads_params():
  ui = (OPENPILOT / "selfdrive/ui/ui.py").read_text()
  flag = ui.index('_params.SOFT_UNKNOWN_PREFIXES = (b"Fork",)')
  assert flag < ui.index("from openpilot.selfdrive.ui.ui_state import ui_state")
  assert flag < ui.index("from openpilot.cereal import messaging")
  # and no other process opts in
  hits = [str(f.relative_to(OPENPILOT)) for f in OPENPILOT.rglob("*.py")
          if "SOFT_UNKNOWN_PREFIXES = (" in f.read_text(errors="replace") and "/tests/" not in str(f)]
  assert hits == ["selfdrive/ui/ui.py"]


# ---------------- phone settings saves are not builds (24 Dec 2026) ----------------

def push_settings(w, text: str, subject: str = "Settings from phone: brake glow off") -> str:
  (w.dev / "camry-settings.txt").write_text(text)
  sh(w.dev, "add", "camry-settings.txt")
  sh(w.dev, "commit", "-m", subject)
  sh(w.dev, "push", "origin", "camry-custom")
  return sh(w.dev, "rev-parse", "HEAD")


def test_settings_saves_alone_are_no_update(world):
  params = FakeParams()
  u = cud.CodeUpdater(params, repo=str(world.device), clock=lambda: 1000.0, rebooter=lambda: None)
  calls = []
  real = cu.prepare

  def counting(repo, remote=None):
    calls.append(remote)
    return real(repo, remote)
  u.preparer = counting
  old = cu.head(str(world.device))
  remote = push_settings(world, "ForkBrakeGlow = off\n")
  assert cu.prepare(str(world.device)).status == "settings_only"
  assert u.check() and not u.state["pending"] and cu.prompt_offer(u.state) is None
  assert cu.read_json(cu.REQUEST_NAME) is None and cu.head(str(world.device)) == old
  assert u.check() and calls == [remote]                      # not looked at again until something new lands
  remote2 = push_settings(world, "ForkBrakeGlow = on\n", "Settings from phone: brake glow on")
  assert u.check() and not u.state["pending"] and calls == [remote, remote2]


def test_build_with_settings_saves_lists_only_the_code_commits(world):
  push_settings(world, "ForkBrakeGlow = off\n")
  code = push_update(world)
  remote = push_settings(world, "ForkBrakeGlow = on\n", "Settings from phone: brake glow on")
  p = cu.prepare(str(world.device))
  assert p.status == "ready" and p.target == remote and p.code_head == code
  assert p.subjects == ["fork: lane nudges hold the centre"] and p.count == 1


@pytest.mark.parametrize("answer", ["start", "now", None])
def test_waiting_offer_keeps_its_answer_when_only_settings_follow(world, answer):
  params = FakeParams()
  u = cud.CodeUpdater(params, repo=str(world.device), clock=lambda: 1000.0, rebooter=lambda: None)
  code = push_update(world)
  assert u.check() and u.state["pending"] and u.state["target"] == code
  offer = u.state["offer"]
  if answer:
    assert u.take_answer(f"{offer}:{answer}")
  remote = push_settings(world, "ForkBrakeGlow = off\n")
  assert u.check()
  assert u.state["pending"] and u.state["offer"] == offer and u.state["decision"] == answer   # no new card
  assert u.state["target"] == remote and u.state["subjects"] == ["fork: lane nudges hold the centre"]
  if answer:
    assert cu.read_json(cu.REQUEST_NAME)["target"] == remote   # the start-up install takes the newer commit
    assert cu.boot(str(world.device)) == 0 and cu.head(str(world.device)) == remote
    assert (world.device / "camry-settings.txt").read_text() == "ForkBrakeGlow = off\n"
  else:
    assert cu.read_json(cu.REQUEST_NAME) is None


def test_failed_build_is_not_offered_again_after_settings_saves(h):
  h.install_result = {"ok": False, "why": "local edits on the comma would be lost: code.py", "retry": False}

  def preparer(repo, remote):
    return cu.Prepared("ready", h.head, remote, ["fork: x"], 1, code_head="c0de" * 10)
  h.u.preparer = preparer
  h.u.check()
  h.u.take_answer("1:now")
  h.u.step(True)
  assert h.u.state["failed_code"] == "c0de" * 10
  h.remote = "d" * 40   # a settings save on top of the failed build
  h.u.check()
  assert not h.u.state["pending"] and cu.prompt_offer(h.u.state) is None


def test_settings_process_reads_github_not_the_installed_file():
  src = (OPENPILOT / "sunnypilot/fork/remote_settingsd.py").read_text()
  assert "api.github.com/repos/" in src and "raw.githubusercontent.com/" in src
  assert "REPO_ROOT" not in src and "BASEDIR" not in src and "open(settings_file" not in src
  assert "camry-settings.txt" in cu.SETTINGS_ONLY_FILES
