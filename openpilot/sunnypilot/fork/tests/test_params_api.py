"""Every Params call in the fork's code must exist on the real Params class (openpilot/common/params.py).

selfdrived called params.put_bool_nonblocking(), which this openpilot no longer has (non-blocking writes are
put()/put_bool() with block=False). The test stubs had the old method, so tests passed, and on the car selfdrived
crashed the moment the cruise mode switched ("selfdriveState unresponsive").
"""
import ast
import re
from pathlib import Path

OPENPILOT = Path(__file__).resolve().parents[3]
CALL = re.compile(r"\b(?:self\.params|self\._params|Params\(\)|ui_state\.params|self\.params_)\.(\w+)\(")
SCAN = ("selfdrive", "sunnypilot", "system")


def _real_methods() -> set[str]:
  tree = ast.parse((OPENPILOT / "common" / "params.py").read_text())
  cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Params")
  return {n.name for n in cls.body if isinstance(n, ast.FunctionDef)}


def test_params_calls_exist():
  methods = _real_methods()
  assert "put_bool" in methods and "put_bool_nonblocking" not in methods
  bad = []
  for top in SCAN:
    for f in (OPENPILOT / top).rglob("*.py"):
      if "/tests/" in str(f) or f.name.startswith("test_"):
        continue
      for i, line in enumerate(f.read_text(errors="ignore").splitlines(), 1):
        bad += [f"{f.relative_to(OPENPILOT)}:{i} {m}" for m in CALL.findall(line) if m not in methods]
  assert not bad, "Params methods that don't exist on the device:\n" + "\n".join(bad)
