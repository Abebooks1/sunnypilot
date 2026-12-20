"""The sign reader's imports must match this openpilot 1.0 base, not FrogPilot's or older openpilot's.

The test stubs stand in for msgq and capnp, so a wrong import name only failed on the car: the reader imported
VisionStreamType from msgq.visionipc (it moved to openpilot.cereal.visionipc, and VISION_STREAM_ROAD is now
VISION_STREAM_NARROW_ROAD) and exited with code 1 at start-up. This checks every `from X import a` in the reader files
against the real source in the repo (msgq_repo for msgq).
"""
import ast
import re
from pathlib import Path

FORK = Path(__file__).resolve().parents[1]
OPENPILOT = FORK.parents[1]
REPO = OPENPILOT.parent
FILES = [
  *(FORK / "sign_reader").glob("*.py"),
  REPO / "tools" / "fork" / "sign_reader_check.py",
  OPENPILOT / "selfdrive" / "ui" / "sunnypilot" / "mici" / "onroad" / "sign_display.py",
]


def module_source(mod: str) -> Path | None:
  parts = mod.split(".")
  if parts[0] == "openpilot":
    base = OPENPILOT.joinpath(*parts[1:])
  elif parts[0] == "msgq":
    base = REPO.joinpath("msgq_repo", *parts)
  else:
    return None  # stdlib / third party
  for cand in (base.with_suffix(".py"), base / "__init__.py"):
    if cand.exists():
      return cand
  return base if base.exists() else None


def defined_names(src: Path) -> set[str]:
  if src.is_dir():
    return {p.stem for p in src.iterdir()}
  tree = ast.parse(src.read_text())
  names = set()
  for node in ast.walk(tree):
    if isinstance(node, (ast.FunctionDef, ast.ClassDef, ast.AsyncFunctionDef)):
      names.add(node.name)
    elif isinstance(node, ast.Assign):
      names |= {t.id for t in node.targets if isinstance(t, ast.Name)}
    elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
      names.add(node.target.id)
    elif isinstance(node, (ast.Import, ast.ImportFrom)):
      names |= {(a.asname or a.name).split(".")[0] for a in node.names}
  if src.name == "__init__.py":
    names |= {p.stem for p in src.parent.iterdir()}
  return names


def test_every_from_import_resolves():
  problems = []
  for f in FILES:
    for node in ast.walk(ast.parse(f.read_text())):
      if isinstance(node, ast.ImportFrom) and node.module:
        src = module_source(node.module)
        if src is None:
          if node.module.split(".")[0] in ("openpilot", "msgq"):
            problems.append(f"{f.name}: module {node.module} not found")
          continue
        missing = [a.name for a in node.names if a.name != "*" and a.name not in defined_names(src)]
        if missing:
          problems.append(f"{f.name}: {node.module} has no {missing}")
  assert not problems, problems


def test_stream_names_exist():
  members = set(re.findall(r"^\s+(VISION_STREAM_\w+) =", (OPENPILOT / "cereal" / "visionipc.py").read_text(), re.M))
  assert "VISION_STREAM_NARROW_ROAD" in members
  for f in FILES:
    used = set(re.findall(r"VisionStreamType\.(\w+)", f.read_text()))
    assert used <= members, (f.name, used - members)
