"""Footage page: minutes kept on the page are the last thing the space cleaner removes."""
import os

import pytest

from openpilot.sunnypilot.fork.footage import keep

ROUTE = "0000002a--abcdef1234"


def xattrs_work(path) -> bool:
  try:
    os.setxattr(path, "user.fork_test", b"1")
    os.removexattr(path, "user.fork_test")
    return True
  except (OSError, AttributeError):
    return False


def test_deleter_removes_kept_minutes_last():
  try:
    from openpilot.system.loggerd.deleter import deletion_order
  except Exception as e:  # device-only imports
    pytest.skip(f"deleter not importable here: {e}")
  dirs = ["a--0", "a--1", "boot", "a--2", "a--3"]
  order = deletion_order(dirs, preserved_dirs={"a--1"}, kept=frozenset({"a--0"}))
  assert order == ["a--2", "a--3", "a--1", "boot", "a--0"]


def test_kept_set_is_cached(tmp_path):
  d = tmp_path / "r--0"
  d.mkdir()
  if not xattrs_work(d):
    pytest.skip("no extended attributes on this file system")
  keep.forget_cache()
  assert keep.kept_set(str(tmp_path), ["r--0"]) == frozenset()
  keep.set_kept(str(d), True)
  assert keep.kept_set(str(tmp_path), ["r--0"]) == frozenset()  # cached for a while
  assert keep.kept_set(str(tmp_path), ["r--0"], max_age=0) == frozenset({"r--0"})


def test_deleter_step_keeps_kept_minutes_for_last(tmp_path, monkeypatch):
  try:
    from openpilot.system.loggerd import deleter
  except Exception as e:
    pytest.skip(f"deleter not importable here: {e}")
  if not xattrs_work(tmp_path):
    pytest.skip("no extended attributes on this file system")
  names = [f"{ROUTE}--{n}" for n in range(4)]
  for name in names:
    (tmp_path / name).mkdir()
    (tmp_path / name / "rlog.zst").write_bytes(b"x")
    os.utime(tmp_path / name, (1000 + int(name[-1]), 1000 + int(name[-1])))
  keep.set_kept(str(tmp_path / names[0]), True)
  keep.forget_cache()
  monkeypatch.setattr(deleter.Paths, "log_root", staticmethod(lambda: str(tmp_path)))
  monkeypatch.setattr(deleter, "listdir_by_creation", lambda d: sorted(os.listdir(d)))
  monkeypatch.setattr(deleter, "get_available_bytes", lambda default, path_type="internal": 0)
  monkeypatch.setattr(deleter, "get_available_percent", lambda default, path_type="internal": 0)
  deleted = []
  for _ in range(4):
    _, path = deleter.deleter_step()
    deleted.append(os.path.basename(path))
  assert deleted == names[1:] + names[:1]
