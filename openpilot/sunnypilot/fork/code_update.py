#!/usr/bin/env python3
"""
Camry fork: new builds of the fork (branch camry-custom on GitHub), downloaded in the background and installed only
after the driver answers the driving screen's card ("once parked" / "at next start").

This file is the git side, plain Python with no openpilot imports, because launch_chffrplus.sh runs it at start, before
anything else is set up. fork/code_updated.py is the background process that uses it while the comma runs.

Download (car on or off, lowest priority, nothing in the running code changes):
- git ls-remote finds the branch's newest commit; git fetch brings it into refs/remotes/origin/camry-custom.
- every submodule commit the new build points at is fetched into its submodule (opendbc from its branch, opendbc-camry,
  the others by commit), so the panda code comes along too.
- model and picture files kept in LFS that the new build changes are downloaded into .git/lfs/objects with the new
  build's own lfs.py.
- local edits on the comma that the new build would overwrite are found here and reported; nothing is offered then.

Install (after "once parked": in Park with cruise main off, or with the car off; or at the next start before openpilot starts):
- git reset --keep: moves camry-custom to the new commit and keeps local edits to files the build doesn't change (the
  qrcode test files that show as modified are left alone); it refuses, and changes nothing, if an edit would be lost.
- git submodule sync + update --init --recursive (everything is already downloaded, so no internet is needed), then
  lfs.py pull when LFS files changed.
- checks the result; on any failure everything goes back to the old commit. A file in /data/fork_update marks an
  install in progress, so a power cut half way is finished (or undone) at the next start.
After a good install the comma restarts (or launch_chffrplus.sh restarts itself); the usual start-up build and
pandad's panda flash then run exactly as after an update over ssh.
"""
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

REPO_DIR = str(Path(__file__).resolve().parents[3])
WORK_DIR = os.getenv("FORK_UPDATE_DIR", "/data/fork_update")
PARAMS_DIR = os.getenv("FORK_UPDATE_PARAMS_DIR", "/data/params/d")
BRANCH = "camry-custom"
REMOTE = "origin"
TOGGLE_PARAM = "ForkCodeUpdates"

REQUEST_NAME = "install_at_start.json"   # written by code_updated once the driver answered; read at start
INPROGRESS_NAME = "installing.json"      # exists only while an install runs (power cut -> finished at next start)
RESULT_NAME = "last_install.json"        # outcome of the last install, for the page
LOG_NAME = "install.log"
BUILT_NAME = "built_head"                # commit of the last build that finished cleanly (launch_chffrplus.sh)
LOG_MAX = 256 * 1024

KEEP_REF = "refs/fork-update/next"
# files whose changes alone never make a new build: the phone app saves settings as commits to camry-settings.txt, and
# remote_settingsd reads that file from GitHub (never the installed copy) and applies it live (user, 24 Dec 2026)
SETTINGS_ONLY_FILES = ("camry-settings.txt",)
CODE_PATHSPEC = (".", *(f":(exclude){f}" for f in SETTINGS_ONLY_FILES))       # holds fetched submodule commits until they're checked out
MAX_SUBJECTS = 30
POINTER_MAX = 1024
POINTER_RE = re.compile(rb"\Aversion https://git-lfs\.github\.com/spec/v1\noid sha256:([0-9a-f]{64})\nsize ([0-9]+)\n\Z")
SHA_RE = re.compile(r"\A[0-9a-f]{40}\Z")

# checkouts without the installed LFS client, like sunnypilot's own updater: the new build's lfs.py fills them in after
NO_LFS = ["-c", "filter.lfs.process=", "-c", "filter.lfs.smudge=", "-c", "filter.lfs.clean=",
          "-c", "filter.lfs.required=false", "-c", "core.hooksPath=/dev/null"]
NET = ["-c", "http.lowSpeedLimit=1000", "-c", "http.lowSpeedTime=60", "-c", "protocol.version=2"]

LS_REMOTE_TIMEOUT = 60
FETCH_TIMEOUT = 900
LOCAL_TIMEOUT = 300
LFS_TIMEOUT = 3600


class UpdateError(Exception):
  """Something the page can show as is ("no internet", "commit not found", ...)."""


class GitError(UpdateError):
  pass


_login_path: str | None = None


def login_path() -> str:
  """PATH of a login shell: on the comma some tools (stock git-lfs) are only found there."""
  global _login_path
  if _login_path is None:
    path = os.environ.get("PATH", "")
    try:
      out = subprocess.run(["bash", "-lc", 'printf %s "$PATH"'], capture_output=True, text=True, timeout=10).stdout
      if out.strip():
        path = ":".join(dict.fromkeys(out.strip().split(":") + path.split(":")))
    except (OSError, subprocess.SubprocessError):
      pass
    _login_path = path
  return _login_path


def _env() -> dict[str, str]:
  env = dict(os.environ)
  env["PATH"] = login_path()
  env["GIT_TERMINAL_PROMPT"] = "0"
  env["LC_ALL"] = "C"
  env.pop("GIT_DIR", None)
  env.pop("GIT_WORK_TREE", None)
  return env


def git(repo: str, *args: str, timeout: float = LOCAL_TIMEOUT, check: bool = True, data: bytes | None = None) -> str:
  return git_bytes(repo, *args, timeout=timeout, check=check, data=data).decode("utf-8", "replace")


def git_bytes(repo: str, *args: str, timeout: float = LOCAL_TIMEOUT, check: bool = True, data: bytes | None = None) -> bytes:
  try:
    p = subprocess.run(["git", *args], cwd=repo, input=data, capture_output=True, timeout=timeout, env=_env())
  except subprocess.TimeoutExpired as e:
    raise GitError(f"git {args[0] if args else ''} took too long") from e
  except OSError as e:
    raise GitError(f"git didn't run: {e}") from e
  if check and p.returncode != 0:
    raise GitError(_git_message(args, p.stderr.decode("utf-8", "replace")))
  return p.stdout


def _git_message(args, stderr: str) -> str:
  low = stderr.lower()
  if any(s in low for s in ("could not resolve host", "unable to access", "failed to connect", "network is unreachable",
                            "connection timed out", "operation too slow", "temporary failure in name resolution")):
    return "no internet"
  words = [a for a in args if not a.startswith("-") and "=" not in a]
  last = [line for line in stderr.strip().splitlines() if line.strip()]
  return f"git {words[0] if words else ''} failed: {last[-1][:160] if last else 'no message'}"


def run_log(message: str) -> None:
  line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}"
  print(f"fork update: {message}", flush=True)
  try:
    os.makedirs(WORK_DIR, exist_ok=True)
    path = os.path.join(WORK_DIR, LOG_NAME)
    if os.path.exists(path) and os.path.getsize(path) > LOG_MAX:
      os.replace(path, path + ".1")
    with open(path, "a") as f:
      f.write(line + "\n")
  except OSError:
    pass


# ---------------- small git questions ----------------

def head(repo: str) -> str:
  return git(repo, "rev-parse", "HEAD").strip()


def current_branch(repo: str) -> str:
  return git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip()


def has_commit(repo: str, sha: str) -> bool:
  return bool(sha) and _sub_has(repo, sha)


def is_ancestor(repo: str, a: str, b: str) -> bool:
  return subprocess.run(["git", "merge-base", "--is-ancestor", a, b], cwd=repo, capture_output=True, env=_env(),
                        timeout=120).returncode == 0


def remote_head(repo: str, branch: str = BRANCH) -> str:
  out = git(repo, *NET, "ls-remote", "--heads", REMOTE, f"refs/heads/{branch}", timeout=LS_REMOTE_TIMEOUT)
  for line in out.splitlines():
    sha, _, ref = line.partition("\t")
    if ref.strip() == f"refs/heads/{branch}" and SHA_RE.match(sha.strip()):
      return sha.strip()
  raise UpdateError(f"branch {branch} not found on GitHub")


def fetch_branch(repo: str, branch: str = BRANCH) -> None:
  git(repo, *NET, "fetch", "--no-tags", "--no-recurse-submodules", REMOTE,
      f"+refs/heads/{branch}:refs/remotes/{REMOTE}/{branch}", timeout=FETCH_TIMEOUT)


def subjects(repo: str, old: str, new: str, limit: int = MAX_SUBJECTS) -> tuple[list[str], int]:
  """Subjects of the commits in new that old doesn't have and that change more than the settings file (phone saves
  are left out), newest first, and how many there are."""
  out = git(repo, "log", "--no-merges", f"-n{limit}", "--format=%s", new, "--not", old, "--", *CODE_PATHSPEC)
  count = int(git(repo, "rev-list", "--no-merges", "--count", new, "--not", old, "--", *CODE_PATHSPEC).strip() or 0)
  return [s.strip() for s in out.splitlines() if s.strip()], count


def code_head(repo: str, old: str, new: str) -> str:
  """Newest commit in new (not in old) that changes more than the settings file; "" when there's none."""
  return git(repo, "log", "-1", "--format=%H", new, "--not", old, "--", *CODE_PATHSPEC).strip()


def settings_only(repo: str, old: str, new: str) -> bool:
  """old -> new changes nothing but the settings file (or nothing at all)."""
  return all(p in SETTINGS_ONLY_FILES for p in changed_paths(repo, old, new))


def git_common_dir(repo: str) -> Path:
  return Path(git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir").strip())


# ---------------- submodules ----------------

@dataclass
class Submodule:
  path: str
  sha: str
  url: str = ""
  branch: str = ""
  shallow: bool = False


def submodules_at(repo: str, commit: str) -> list[Submodule]:
  """Every submodule (gitlink) in commit, with its url/branch from that commit's .gitmodules."""
  gitlinks: dict[str, str] = {}
  for entry in git_bytes(repo, "ls-tree", "-r", "-z", commit).split(b"\0"):
    if not entry:
      continue
    meta, _, raw_path = entry.partition(b"\t")
    mode, kind, raw_sha = meta.split()
    if mode == b"160000" and kind == b"commit":
      gitlinks[raw_path.decode("utf-8", "surrogateescape")] = raw_sha.decode()
  if not gitlinks:
    return []
  fields: dict[str, dict[str, str]] = {}
  cfg = git_bytes(repo, "config", "--blob", f"{commit}:.gitmodules", "-z", "--get-regexp", r"^submodule\.", check=False)
  for item in cfg.split(b"\0"):
    if not item:
      continue
    key, _, value = item.decode("utf-8", "replace").partition("\n")
    name, _, prop = key[len("submodule."):].rpartition(".")
    fields.setdefault(name, {})[prop] = value
  by_path = {f.get("path", ""): f for f in fields.values()}
  subs = []
  for path, sha in sorted(gitlinks.items()):
    f = by_path.get(path, {})
    subs.append(Submodule(path, sha, f.get("url", ""), f.get("branch", ""), f.get("shallow", "").lower() == "true"))
  return subs


def sub_ready(subdir: str) -> bool:
  return os.path.exists(os.path.join(subdir, ".git")) and \
    subprocess.run(["git", "rev-parse", "--git-dir"], cwd=subdir, capture_output=True, env=_env(), timeout=30).returncode == 0


def _sub_has(subdir: str, sha: str) -> bool:
  return subprocess.run(["git", "cat-file", "-e", f"{sha}^{{commit}}"], cwd=subdir, capture_output=True, env=_env(),
                        timeout=60).returncode == 0


def _resolve_url(repo: str, url: str) -> str:
  if url.startswith(("./", "../")):
    base = git(repo, "config", "--get", f"remote.{REMOTE}.url").strip().rstrip("/")
    for part in url.split("/"):
      if part == "..":
        base = base.rsplit("/", 1)[0]
      elif part not in (".", ""):
        base = f"{base}/{part}"
    return base
  return url


def prefetch_submodules(repo: str, commit: str, depth: int = 0) -> bool:
  """Fetches every submodule commit that commit needs and the comma doesn't have. Returns True when some submodule
  isn't set up on the comma yet (it can only be cloned at install time, with internet)."""
  needs_network = False
  for sub in submodules_at(repo, commit):
    subdir = os.path.join(repo, sub.path)
    if not sub_ready(subdir):
      needs_network = True
      continue
    if not _sub_has(subdir, sub.sha):
      url = _resolve_url(repo, sub.url) if sub.url else REMOTE
      tries = ([sub.branch] if sub.branch else []) + [sub.sha]
      for source in tries:
        args = [*NET, "fetch", "--no-tags", "--no-recurse-submodules"] + (["--depth", "1"] if sub.shallow else [])
        try:
          git(subdir, *args, url, f"+{source}:{KEEP_REF}", timeout=FETCH_TIMEOUT)
        except GitError as e:
          if str(e) == "no internet":
            raise
        if _sub_has(subdir, sub.sha):
          break
      if not _sub_has(subdir, sub.sha):
        raise UpdateError(f"{sub.path} commit {sub.sha[:7]} not found on GitHub")
    if depth < 2:
      needs_network = prefetch_submodules(subdir, sub.sha, depth + 1) or needs_network
  return needs_network


def missing_submodule_commits(repo: str, commit: str, depth: int = 0) -> list[str]:
  """Submodule commits that an install of commit would still have to download."""
  missing = []
  for sub in submodules_at(repo, commit):
    subdir = os.path.join(repo, sub.path)
    if not sub_ready(subdir) or not _sub_has(subdir, sub.sha):
      missing.append(f"{sub.path} {sub.sha[:7]}")
    elif depth < 2:
      missing += missing_submodule_commits(subdir, sub.sha, depth + 1)
  return missing


# ---------------- LFS files ----------------

@dataclass(frozen=True)
class LfsFile:
  path: str
  oid: str
  size: int


def parse_pointer(data: bytes) -> tuple[str, int] | None:
  m = POINTER_RE.match(data)
  return (m[1].decode(), int(m[2])) if m else None


def changed_paths(repo: str, old: str, new: str) -> list[str]:
  out = git_bytes(repo, "diff", "--name-only", "--no-renames", "-z", old, new, "--")
  return [p.decode("utf-8", "surrogateescape") for p in out.split(b"\0") if p]


def lfs_changes(repo: str, old: str, new: str) -> list[LfsFile]:
  """Files new changes (or adds) that are LFS pointers there."""
  paths = changed_paths(repo, old, new)
  blobs: dict[str, list[str]] = {}
  for i in range(0, len(paths), 200):
    out = git_bytes(repo, "ls-tree", "-z", new, "--", *paths[i:i + 200])
    for entry in out.split(b"\0"):
      if not entry:
        continue
      meta, _, raw_path = entry.partition(b"\t")
      _mode, kind, raw_sha = meta.split()
      if kind == b"blob":
        blobs.setdefault(raw_sha.decode(), []).append(raw_path.decode("utf-8", "surrogateescape"))
  if not blobs:
    return []
  checks = git(repo, "cat-file", "--batch-check=%(objectname) %(objectsize)", data="\n".join(blobs).encode() + b"\n")
  small = [line.split()[0] for line in checks.splitlines() if len(line.split()) == 2 and int(line.split()[1]) <= POINTER_MAX]
  found = []
  for sha in small:
    pointer = parse_pointer(git_bytes(repo, "cat-file", "blob", sha))
    if pointer:
      for path in blobs[sha]:
        found.append(LfsFile(path, pointer[0], pointer[1]))
  return sorted(found, key=lambda f: f.path)


def lfs_object(repo: str, oid: str) -> Path:
  return git_common_dir(repo) / "lfs" / "objects" / oid[:2] / oid[2:4] / oid


def lfs_missing(repo: str, files: list[LfsFile]) -> list[LfsFile]:
  out = []
  for f in files:
    p = lfs_object(repo, f.oid)
    if not (p.is_file() and p.stat().st_size == f.size):
      out.append(f)
  return out


def keep_worktree_lfs(repo: str, files: list[LfsFile]) -> None:
  """Copies filled-in LFS files of the running build into the LFS store when their sha256 matches the pointer."""
  import hashlib
  import shutil
  for f in lfs_missing(repo, files):
    src = Path(repo) / f.path
    try:
      if src.stat().st_size != f.size:
        continue
      h = hashlib.sha256()
      with open(src, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
          h.update(chunk)
      if h.hexdigest() != f.oid:
        continue
      dst = lfs_object(repo, f.oid)
      dst.parent.mkdir(parents=True, exist_ok=True)
      tmp = dst.with_name(dst.name + ".tmp")
      shutil.copyfile(src, tmp)
      os.replace(tmp, dst)
    except OSError:
      continue


_DOWNLOAD = """
import importlib.util, sys
spec = importlib.util.spec_from_file_location('fork_update_lfs', sys.argv[1])
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
args = sys.argv[2:]
m.parallel(m.download_one, [(args[i], int(args[i + 1])) for i in range(0, len(args), 2)])
"""


def lfs_prefetch(repo: str, new: str, files: list[LfsFile]) -> None:
  """Downloads LFS objects with the new build's own lfs.py (same store, .git/lfs/objects)."""
  todo = lfs_missing(repo, files)
  if not todo:
    return
  script = git_bytes(repo, "show", f"{new}:lfs.py", check=False)
  if not script:
    raise UpdateError("the new build has no lfs.py to download its model files")
  os.makedirs(WORK_DIR, exist_ok=True)
  path = os.path.join(WORK_DIR, "lfs_new.py")
  with open(path, "wb") as f:
    f.write(script)
  args = []
  for f_ in {(x.oid, x.size) for x in todo}:
    args += [f_[0], str(f_[1])]
  try:
    p = subprocess.run([sys.executable, "-I", "-c", _DOWNLOAD, path, *args], cwd=repo, capture_output=True,
                       timeout=LFS_TIMEOUT, env=_env())
  except subprocess.TimeoutExpired as e:
    raise UpdateError("model files took too long to download") from e
  if p.returncode != 0 or lfs_missing(repo, todo):
    err = p.stderr.decode("utf-8", "replace").strip().splitlines()
    low = " ".join(err).lower()
    raise UpdateError("no internet" if ("urlopen" in low or "name resolution" in low or "timed out" in low)
                      else f"model files didn't download ({err[-1][:120] if err else 'no message'})")


# ---------------- local edits ----------------

def refresh_index(repo: str) -> None:
  """Lets git record up-to-date file times, with the comma's own LFS client (login PATH), so files git would otherwise
  look at again (just written, same second as the index) don't count as edited. Harmless when it can't."""
  try:
    git(repo, "update-index", "-q", "--refresh", check=False, timeout=LOCAL_TIMEOUT)
  except GitError:
    pass


def _same_as_pointer(repo: str, path: str) -> bool:
  """A filled-in LFS file is unchanged when its sha256 and size match the pointer in HEAD (what the LFS client checks)."""
  try:
    pointer = parse_pointer(git_bytes(repo, "cat-file", "blob", f"HEAD:{path}", check=False)[:POINTER_MAX + 1])
    if not pointer:
      return False
    import hashlib
    p = Path(repo) / path
    if p.stat().st_size != pointer[1]:
      return False
    h = hashlib.sha256()
    with open(p, "rb") as f:
      for chunk in iter(lambda: f.read(1 << 20), b""):
        h.update(chunk)
    return h.hexdigest() == pointer[0]
  except (OSError, UpdateError):
    return False


def modified_files(repo: str) -> list[str]:
  refresh_index(repo)
  out = git_bytes(repo, *NO_LFS, "status", "--porcelain=v1", "-z", "--untracked-files=no", "--ignore-submodules=all")
  files = []
  for entry in out.split(b"\0"):
    if len(entry) > 3:
      path = entry[3:].decode("utf-8", "surrogateescape")
      if entry[:2] in (b" M", b"M ", b"MM") and _same_as_pointer(repo, path):
        continue
      files.append(path)
  return files


def local_conflicts(repo: str, old: str, new: str) -> list[str]:
  changed = set(changed_paths(repo, old, new))
  return sorted(f for f in modified_files(repo) if f in changed)


# ---------------- download ----------------

@dataclass
class Prepared:
  status: str                 # up_to_date | ahead | settings_only | ready | blocked
  current: str
  target: str = ""
  subjects: list[str] = field(default_factory=list)
  count: int = 0
  needs_network: bool = False
  blocked: list[str] = field(default_factory=list)
  lfs: int = 0
  code_head: str = ""         # newest commit that changes more than the settings file


def check_branch(repo: str) -> None:
  b = current_branch(repo)
  if b != BRANCH:
    raise UpdateError(f"the comma is on {b}, not {BRANCH}")


def prepare(repo: str, remote_sha: str | None = None) -> Prepared:
  """Looks for a newer build and downloads all of it. Raises UpdateError (e.g. "no internet")."""
  check_branch(repo)
  cur = head(repo)
  target = remote_sha or remote_head(repo)
  if target == cur:
    return Prepared("up_to_date", cur)
  if not has_commit(repo, target):
    fetch_branch(repo)
    if not has_commit(repo, target):
      raise UpdateError(f"commit {target[:7]} didn't download")
  if is_ancestor(repo, target, cur):
    return Prepared("ahead", cur)
  if settings_only(repo, cur, target):  # phone saves only: applied live by remote_settingsd, nothing to install
    return Prepared("settings_only", cur, target)
  subs, count = subjects(repo, cur, target)
  needs_network = prefetch_submodules(repo, target)
  files = lfs_changes(repo, cur, target)
  lfs_prefetch(repo, target, files)
  # the running build's model files must be in the store too, so going back never needs internet: copy the filled-in
  # files in when they match, download the rest
  old_files = lfs_changes(repo, target, cur)
  keep_worktree_lfs(repo, old_files)
  lfs_prefetch(repo, cur, old_files)
  blocked = local_conflicts(repo, cur, target)
  return Prepared("blocked" if blocked else "ready", cur, target, subs, count, needs_network, blocked, len(files),
                  code_head(repo, cur, target))


# ---------------- install ----------------

def _write_json(name: str, data: dict) -> None:
  os.makedirs(WORK_DIR, exist_ok=True)
  path = os.path.join(WORK_DIR, name)
  tmp = path + ".tmp"
  with open(tmp, "w") as f:
    json.dump(data, f)
    f.flush()
    os.fsync(f.fileno())
  os.replace(tmp, path)


def read_json(name: str) -> dict | None:
  try:
    with open(os.path.join(WORK_DIR, name)) as f:
      data = json.load(f)
    return data if isinstance(data, dict) else None
  except (OSError, ValueError):
    return None


def remove_file(name: str) -> None:
  try:
    os.unlink(os.path.join(WORK_DIR, name))
  except FileNotFoundError:
    pass


def write_request(target: str, old: str, needs_network: bool = False) -> None:
  _write_json(REQUEST_NAME, {"target": target, "old": old, "needs_network": needs_network, "at": round(time.time())})  # noqa: TID251


def _submodules_match(repo: str) -> list[str]:
  bad = []
  for line in git(repo, "submodule", "status", "--recursive").splitlines():
    if line[:1] in ("+", "U", "-"):
      bad.append(line[1:].split()[1] if len(line[1:].split()) > 1 else line)
  return bad


def _lfs_pull(repo: str) -> None:
  lfs = os.path.join(repo, "lfs.py")
  if not os.path.isfile(lfs):
    raise UpdateError("no lfs.py in the new build")
  try:
    p = subprocess.run([sys.executable, lfs, "pull"], cwd=repo, capture_output=True, timeout=LFS_TIMEOUT, env=_env())
  except subprocess.TimeoutExpired as e:
    raise UpdateError("model files took too long") from e
  if p.returncode != 0:
    err = p.stderr.decode("utf-8", "replace").strip().splitlines()
    raise UpdateError(f"model files didn't go in ({err[-1][:120] if err else 'no message'})")


def _pointers_left(repo: str, files: list[LfsFile]) -> list[str]:
  left = []
  for f in files:
    p = Path(repo) / f.path
    try:
      if p.stat().st_size <= POINTER_MAX and parse_pointer(p.read_bytes()):
        left.append(f.path)
    except OSError:
      left.append(f.path)
  return left


# ---------------- the build after an install ----------------
# SConstruct decides with Decider('MD5-timestamp'): a source whose time stamp equals the recorded one counts as unchanged
# without being read. The comma's clock reads the same time at every start until it syncs, so a file written by a
# start-up install can get exactly the time stamp scons recorded for the old file, and the old library stays (24 Dec
# 2026: params_keys.h changed, libparams not rebuilt, the UI died on an unknown key). So after any install, and at
# start whenever the checkout isn't the one that last built cleanly, scons's record is dropped: it then reads every
# source, and CacheDir (/data/scons_cache) gives back unchanged results instead of compiling them again.

def sconsign_files(repo: str) -> list[Path]:
  return sorted(Path(repo).glob(".sconsign*"))


def invalidate_build(repo: str) -> None:
  """After an install, rollback or recovery: the next build reads file contents, not time stamps."""
  for f in sconsign_files(repo):
    try:
      f.unlink()
    except OSError:
      pass
  remove_file(BUILT_NAME)
  try:
    os.sync()
  except OSError:
    pass


def prebuild(repo: str = REPO_DIR) -> bool:
  """At start, before the build: True (and the record dropped) when the checkout isn't the last clean build's."""
  try:
    cur = head(repo)
  except UpdateError:
    cur = ""
  built = ""
  try:
    with open(os.path.join(WORK_DIR, BUILT_NAME)) as fh:
      built = fh.read().strip()
  except OSError:
    pass
  if cur and cur == built:
    return False
  for f in sconsign_files(repo):
    try:
      f.unlink()
    except OSError:
      pass
  run_log(f"build check: {cur[:7] or '?'} isn't the last clean build ({built[:7] or 'none'}), scons reads contents")
  try:
    os.sync()
  except OSError:
    pass
  return True


def mark_built(repo: str = REPO_DIR) -> None:
  """After a build that finished cleanly (an interrupted or failed one never gets here)."""
  try:
    _write_text(BUILT_NAME, head(repo))
  except (OSError, UpdateError):
    pass


def _write_text(name: str, text: str) -> None:
  os.makedirs(WORK_DIR, exist_ok=True)
  path = os.path.join(WORK_DIR, name)
  with open(path + ".tmp", "w") as f:
    f.write(text + "\n")
    f.flush()
    os.fsync(f.fileno())
  os.replace(path + ".tmp", path)


def _move_to(repo: str, commit: str, files: list[LfsFile], hard: bool = False) -> None:
  """Checks out commit with its submodules and LFS files. Raises on any failure."""
  try:
    _checkout(repo, commit, files, hard)
  finally:
    invalidate_build(repo)  # whatever changed, the next build reads contents


def _checkout(repo: str, commit: str, files: list[LfsFile], hard: bool = False) -> None:
  mode = "--hard" if hard else "--keep"
  refresh_index(repo)
  try:
    git(repo, *NO_LFS, "reset", mode, commit)
  except GitError as e:
    # a filled-in LFS file git wants to look at again can only be compared with the LFS client: try once with it
    run_log(f"reset {mode} without the LFS client refused ({e}), trying with it")
    git(repo, "reset", mode, commit)
  git(repo, "submodule", "sync", "--recursive")
  git(repo, *NET, "submodule", "update", "--init", "--recursive", *(["--force"] if hard else []), timeout=FETCH_TIMEOUT)
  if files:
    _lfs_pull(repo)
  if head(repo) != commit:
    raise UpdateError("the new commit didn't check out")
  bad = _submodules_match(repo)
  if bad:
    raise UpdateError(f"submodule not at the new commit: {', '.join(bad)[:120]}")
  left = _pointers_left(repo, files)
  if left:
    raise UpdateError(f"model file not filled in: {left[0]}")


def install(repo: str, target: str, allow_network: bool = False) -> dict:
  """Installs target. Returns {"ok", "from", "to", "why", "rolled_back", "retry", "at"}; never raises."""
  result = {"ok": False, "from": "", "to": target, "why": "", "rolled_back": False, "retry": False,
            "at": round(time.time())}  # noqa: TID251
  try:
    check_branch(repo)
    old = head(repo)
    result["from"] = old
    if old == target:
      result["ok"] = True
      return result
    if not has_commit(repo, target):
      raise UpdateError("the new build isn't downloaded")
    missing = missing_submodule_commits(repo, target)
    if missing and not allow_network:
      raise UpdateError(f"not downloaded yet: {missing[0]}")
    files = lfs_changes(repo, old, target)
    if lfs_missing(repo, files):
      raise UpdateError("model files aren't downloaded yet")
    old_files = lfs_changes(repo, target, old)  # going back fills these in again, without internet
    keep_worktree_lfs(repo, old_files)
    if lfs_missing(repo, old_files):
      raise UpdateError("model files aren't downloaded yet (the running build's, needed to go back)")
    conflicts = local_conflicts(repo, old, target)
    if conflicts:
      raise UpdateError(f"local edits on the comma would be lost: {', '.join(conflicts)[:120]}")
  except UpdateError as e:
    result["why"] = str(e)
    result["retry"] = str(e).startswith(("not downloaded", "model files aren't", "the new build isn't", "no internet"))
    run_log(f"install of {target[:7]} not started: {e}")
    return result

  _write_json(INPROGRESS_NAME, {"target": target, "old": old, "at": result["at"]})
  run_log(f"installing {target[:7]} over {old[:7]}")
  try:
    _move_to(repo, target, files)
    result["ok"] = True
    run_log(f"installed {target[:7]}")
  except Exception as e:
    result["why"] = str(e) or type(e).__name__
    result["retry"] = result["why"] == "no internet"
    run_log(f"install of {target[:7]} failed ({result['why']}), going back to {old[:7]}")
    result["rolled_back"] = rollback(repo, old, old_files)
  finally:
    remove_file(INPROGRESS_NAME)
  return result


def rollback(repo: str, old: str, files: list[LfsFile]) -> bool:
  for hard in (False, True):
    try:
      _move_to(repo, old, files, hard=hard)
      run_log(f"back on {old[:7]}")
      return True
    except Exception as e:
      run_log(f"going back to {old[:7]} ({'hard' if hard else 'keep'}) failed: {e}")
  return False


def recover(repo: str, info: dict) -> dict:
  """An install was cut off (power off). Finish it with a hard reset to its target, or go back to the old commit."""
  target, old = str(info.get("target", "")), str(info.get("old", ""))
  result = {"ok": False, "from": old, "to": target, "why": "", "rolled_back": False, "retry": False,
            "at": round(time.time()), "recovered": True}  # noqa: TID251
  run_log(f"an install of {target[:7]} was cut off, finishing it")
  try:
    files = lfs_changes(repo, old, target) if has_commit(repo, old) and has_commit(repo, target) else []
  except UpdateError:
    files = []
  for commit, ok in ((target, True), (old, False)):
    if not commit or not has_commit(repo, commit):
      continue
    try:
      _move_to(repo, commit, files, hard=True)
      result["ok"] = ok
      result["rolled_back"] = not ok
      result["why"] = "" if ok else "an install was cut off and couldn't be finished"
      run_log(f"now on {commit[:7]}")
      break
    except Exception as e:
      result["why"] = str(e)
      run_log(f"finishing on {commit[:7]} failed: {e}")
  remove_file(INPROGRESS_NAME)
  return result


def toggle_on(params_dir: str | None = None) -> bool:
  try:
    with open(os.path.join(params_dir or PARAMS_DIR, TOGGLE_PARAM)) as f:
      return f.read().strip() != "0"
  except OSError:
    return True  # default on


def boot(repo: str = REPO_DIR) -> int:
  """At start (launch_chffrplus.sh, before openpilot starts). 0 when the checkout changed (the launcher restarts itself)."""
  try:
    before = head(repo)
  except UpdateError:
    before = ""
  inprogress = read_json(INPROGRESS_NAME)
  request = read_json(REQUEST_NAME)
  remove_file(REQUEST_NAME)
  if inprogress:
    result = recover(repo, inprogress)
  elif request and toggle_on():
    target = str(request.get("target", ""))
    if not SHA_RE.match(target):
      return 1
    result = install(repo, target, allow_network=bool(request.get("needs_network")))
    result["at_start"] = True
  else:
    return 1
  try:
    _write_json(RESULT_NAME, result)
  except OSError:
    pass
  try:
    after = head(repo)
  except UpdateError:
    after = before
  return 0 if after != before else 1


# ---------------- what the screen and the page show (code_updated keeps this state in a param) ----------------

NOW, AT_START, LATER = "now", "start", "later"   # later: the card's X, asks again on the next drive


def short_subject(s: str) -> str:
  s = s.strip()
  for prefix in ("fork: ", "fork:"):
    if s.lower().startswith(prefix):
      s = s[len(prefix):]
  return s[:1].upper() + s[1:] if s else s


def installing(state: dict, boot_id: str | None = None) -> bool:
  """The "installing" card: only in the start it was set in (the restart ends it). No clock involved: the comma's
  clock can read the same time at every start until it syncs."""
  if state.get("phase") != "installing":
    return False
  return boot_id is None or not state.get("phase_boot") or state.get("phase_boot") == boot_id


NOTICE_TIME = 30.  # s (code_updated's own monotonic clock) a failed install's card shows; a tap hides it sooner


def notice(state: dict) -> tuple[int, str, list[str]] | None:
  """(id, title, lines) of a failed install, while code_updated keeps it (30 s, once). A good install shows nothing:
  user, 24 Dec 2026, "get rid of the update summary on every startup"."""
  n = state.get("notice") or {}
  if not n or n.get("ok"):
    return None
  to = str(n.get("to") or "")[:7]
  return int(n.get("id") or 0), f"fork update {to} not installed", [
    str(n.get("why") or "unknown reason"), "the old build is still on" if n.get("kept_old", True) else "see the camry fork page"]


def prompt_offer(state: dict) -> int | None:
  if state.get("pending") and state.get("decision") is None and state.get("phase") != "installing" and \
     state.get("dismissed_boot") is None:
    return int(state.get("offer") or 0)
  return None


def prompt_title(state: dict) -> str:
  return f"fork update {str(state.get('target') or '')[:7]}".strip()


PARKED_HINT = "once parked = Park, cruise off"


def prompt_lines(state: dict, limit: int = 3) -> list[str]:
  """The new build's commits, then one line on what "once parked" waits for."""
  subs = [short_subject(s) for s in (state.get("subjects") or [])]
  count = max(int(state.get("count") or 0), len(subs))
  room = max(limit - 1, 1)
  if not subs:
    lines = ["new build on GitHub"]
  elif count > room:
    lines = subs[:room - 1] + [f"+{count - room + 1} more"] if room > 1 else [f"{count} new commits"]
  else:
    lines = subs[:room]
  return lines + [PARKED_HINT] if limit > 1 else lines


def _ago(seconds: float) -> str:
  if seconds < 90:
    return "just now"
  if seconds < 3600:
    return f"{round(seconds / 60)} min ago"
  if seconds < 86400:
    return f"{round(seconds / 3600)} h ago"
  return f"{round(seconds / 86400)} days ago"


def status_lines(state: dict, now: float, enabled: bool = True) -> tuple[str, str]:
  """Two short lines for the camry fork page."""
  if not enabled:
    return "turned off", "toggle is below"
  current = str(state.get("current") or "")[:7]
  checked = float(state.get("checked") or 0)
  if checked <= 0:
    main = "waiting for internet" if state.get("error") else "not checked yet"
  elif now - checked < -60:
    main = "checked"
  else:
    main = f"checked {_ago(max(now - checked, 0))}"
  if current:
    main = f"{current}, {main}"
  if state.get("error") and checked > 0 and not state.get("blocked"):
    main += f", now {state['error']}"
  target = str(state.get("target") or "")[:7]
  decision = state.get("decision")
  last = state.get("last") or {}
  if installing(state):
    detail = f"installing {target}, the comma restarts"
  elif state.get("phase") == "downloading":
    detail = "downloading a new build"
  elif state.get("blocked"):
    detail = f"{target} blocked by local edits: {state['blocked'][0]}"
  elif state.get("pending") and decision is None and state.get("dismissed_boot") is not None:
    detail = f"{target} ready: card closed, back next drive"
  elif state.get("pending") and decision is None:
    detail = f"{target} ready: answer on the driving screen"
  elif state.get("pending") and decision == AT_START:
    detail = f"{target} installs at next start"
  elif state.get("pending") and decision == NOW:
    detail = f"{target} installs in Park, cruise off"
  elif last and not last.get("ok"):
    back = ", back on the old build" if last.get("rolled_back") else ""
    detail = f"{str(last.get('to') or '')[:7]} didn't install: {last.get('why') or 'unknown'}{back}"
  elif last and last.get("ok") and str(last.get("to") or "")[:7] == current:
    detail = "up to date, last update installed"
  else:
    detail = "up to date"
  return main, detail


def main(argv: list[str]) -> int:
  if len(argv) > 1 and argv[1] == "boot":
    try:
      return boot()
    except Exception as e:  # never stop the comma from starting
      run_log(f"start-up install crashed: {e}")
      return 1
  if len(argv) > 1 and argv[1] in ("prebuild", "built"):
    try:
      if argv[1] == "prebuild":
        prebuild()
      else:
        mark_built()
    except Exception as e:  # never stop the comma from starting
      run_log(f"{argv[1]} crashed: {e}")
    return 0
  if len(argv) > 1 and argv[1] == "check":
    p = prepare(REPO_DIR)
    print(json.dumps(p.__dict__, indent=1))
    return 0
  print("usage: code_update.py boot|prebuild|built|check")
  return 2


if __name__ == "__main__":
  sys.exit(main(sys.argv))
