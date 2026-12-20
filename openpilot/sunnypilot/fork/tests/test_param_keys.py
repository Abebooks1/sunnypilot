"""Every Params key the fork reads or writes must exist in params_keys.h.

Params raises UnknownKeyName on the device for a key it doesn't know, which the test stubs hide: the sign reader check
used IsOnroad (not an openpilot param; IsOffroad is) and crashed on the car, and the footage page's onroad guard used it
too and silently always read "parked".
"""
import re
from pathlib import Path

FORK = Path(__file__).resolve().parents[1]
OPENPILOT = FORK.parents[1]
REPO = OPENPILOT.parent
OWNER = r'\b(?:params|p|self\.params|self\._params|Params\(\))\.'
METHOD = r'(?:get_bool|get|put_bool|put|put_nonblocking|put_bool_nonblocking|remove)'
KEY_USE = re.compile(OWNER + METHOD + r'\(\s*["\'](\w+)["\']')


def test_fork_param_keys_exist():
  keys = set(re.findall(r'\{"(\w+)", \{', (OPENPILOT / "common" / "params_keys.h").read_text()))
  files = [*FORK.rglob("*.py"), *(REPO / "tools" / "fork").glob("*.py"), *(OPENPILOT / "selfdrive/ui/sunnypilot").rglob("*.py"),
           OPENPILOT / "system/manager/manager.py", OPENPILOT / "common/gps.py"]
  used: dict[str, set[str]] = {}
  for f in files:
    if "/tests/" in str(f):
      continue
    for key in KEY_USE.findall(f.read_text()):
      used.setdefault(key, set()).add(str(f.relative_to(REPO)))
  assert len(used) > 50
  missing = {k: sorted(v) for k, v in used.items() if k not in keys}
  assert not missing, f"Params keys that don't exist in params_keys.h: {missing}"
