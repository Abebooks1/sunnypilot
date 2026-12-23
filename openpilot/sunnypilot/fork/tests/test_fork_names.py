"""Every name the fork borrows from this openpilot 1.0 base must exist here, checked against the real source.

Each crash on the car so far came from a name that existed in older openpilot, FrogPilot or the test stubs but not in this
base: radarState leadOne.status (now present), Params.put_bool_nonblocking, the IsOnroad param, VisionStreamType in
msgq.visionipc. The unit tests' stand-ins accept any name, so these checks read the real files instead:
  * every `from X import Y` in every file the fork adds or changes resolves (openpilot, msgq, opendbc, teleoprtc),
  * every cereal field the fork reads exists in the .capnp schemas (schema_reads),
  * every Params key exists in params_keys.h, every Params method exists, and Params.put() gets the key's type,
  * every SubMaster/PubMaster service exists in cereal/services.py.
"""
import ast
import re
from pathlib import Path

from openpilot.sunnypilot.fork.tests import strict_capnp as sc
from openpilot.sunnypilot.fork.tests.schema_reads import check_source

FORK = Path(__file__).resolve().parents[1]
OPENPILOT = FORK.parents[1]
REPO = OPENPILOT.parent

# stock files the fork changes (the fork's own files are found by folder)
CHANGED_STOCK_FILES = [
  "selfdrive/car/car_events.py", "selfdrive/car/card.py", "selfdrive/controls/controlsd.py",
  "selfdrive/controls/lib/longitudinal_mpc_lib/long_mpc.py", "selfdrive/controls/lib/longitudinal_planner.py",
  "selfdrive/monitoring/dmonitoringd.py", "selfdrive/monitoring/policy.py", "selfdrive/selfdrived/events.py",
  "selfdrive/selfdrived/selfdrived.py",
  "selfdrive/ui/mici/onroad/augmented_road_view.py", "selfdrive/ui/sunnypilot/mici/layouts/settings.py",
  "selfdrive/ui/sunnypilot/mici/onroad/hud_renderer.py", "selfdrive/ui/sunnypilot/ui_state.py",
  "sunnypilot/selfdrive/controls/controlsd_ext.py", "sunnypilot/selfdrive/controls/lib/longitudinal_planner.py",
  "sunnypilot/selfdrive/selfdrived/events.py", "sunnypilot/sunnylink/uploader.py", "system/athena/athenad.py",
  "system/loggerd/deleter.py", "system/loggerd/uploader.py", "system/manager/manager.py",
  "system/manager/process_config.py", "system/webrtc/webrtcd.py",
]
FORK_UI_FILES = ["fork.py", "brake_glow.py", "cruise_mode_indicator.py", "lead_speed.py", "radar_distance.py", "time_gap.py"]


def fork_files() -> list[Path]:
  files = [p for p in FORK.rglob("*.py") if "tests" not in p.parts]
  files += [OPENPILOT / f for f in CHANGED_STOCK_FILES]
  ui = OPENPILOT / "selfdrive" / "ui" / "sunnypilot" / "mici"
  files += [p for p in ui.rglob("*.py") if p.name in FORK_UI_FILES]
  files += list((REPO / "tools" / "fork").glob("*.py"))
  assert all(f.exists() for f in files), [str(f) for f in files if not f.exists()]
  return files


# ---------------------------------------------------------------- imports
def _module_source(mod: str):
  parts = mod.split(".")
  roots = {"openpilot": OPENPILOT.joinpath(*parts[1:]), "msgq": REPO.joinpath("msgq_repo", *parts),
           "opendbc": REPO.joinpath("opendbc_repo", *parts), "teleoprtc": REPO.joinpath("teleoprtc_repo", *parts)}
  base = roots.get(parts[0])
  if base is None:
    return None   # stdlib / third party
  for cand in (base.with_suffix(".py"), base / "__init__.py", base.with_suffix(".pyx"), base.with_suffix(".pyi")):
    if cand.exists():
      return cand
  return base if base.exists() else "missing"


def _defined_names(src: Path) -> set[str]:
  if src.is_dir():
    return {p.stem for p in src.iterdir()}
  text = src.read_text()
  if src.suffix == ".pyx":
    return set(re.findall(r"(?:def|class|cdef class|cpdef)\s+(\w+)", text)) | set(re.findall(r"^(\w+)\s*=", text, re.M))
  names = set()
  for node in ast.walk(ast.parse(text)):
    if isinstance(node, (ast.FunctionDef, ast.ClassDef, ast.AsyncFunctionDef)):
      names.add(node.name)
    elif isinstance(node, ast.Assign):
      for t in node.targets:
        if isinstance(t, ast.Name):
          names.add(t.id)
        elif isinstance(t, ast.Tuple):
          names |= {e.id for e in t.elts if isinstance(e, ast.Name)}
    elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
      names.add(node.target.id)
    elif isinstance(node, (ast.Import, ast.ImportFrom)):
      names |= {(a.asname or a.name).split(".")[0] for a in node.names}
  if src.name == "__init__.py":
    names |= {p.stem for p in src.parent.iterdir()}
  return names


def test_every_import_resolves():
  problems = []
  for f in fork_files():
    for node in ast.walk(ast.parse(f.read_text())):
      if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
        src = _module_source(node.module)
        if src == "missing":
          problems.append(f"{f.relative_to(REPO)}: no module {node.module}")
        elif src is not None:
          missing = [a.name for a in node.names if a.name != "*" and a.name not in _defined_names(src)]
          if missing:
            problems.append(f"{f.relative_to(REPO)}: {node.module} has no {missing}")
      elif isinstance(node, ast.Import):
        problems += [f"{f.relative_to(REPO)}: no module {a.name}" for a in node.names if _module_source(a.name) == "missing"]
  assert not problems, "\n".join(problems)


# ---------------------------------------------------------------- cereal
def test_every_cereal_field_read_exists():
  problems = []
  for f in fork_files():
    problems += check_source(f.read_text(), str(f.relative_to(REPO)))
  assert not problems, "\n".join(problems)


def test_schema_check_catches_renames():
  # the plannerd crash of 20 Dec 2026, and a few more shapes of the same mistake
  src = "\n".join(["def f(lead, sm):", "  a = lead.status", "  x = sm['radarState'].leadOne", "  b = x.statuss",
                   "  for e in sm['carState'].buttonEvents:", "    e.kind", "  c = getattr(sm['modelV2'], 'laneLinez', None)"])
  assert len(check_source(src, "t")) == 4


SERVICE_LIST = re.compile(r"(?:SubMaster|PubMaster)\(\s*\[([^\]]*)\]")


def test_services_exist():
  known = sc.service_names()
  problems = []
  for f in fork_files():
    for group in SERVICE_LIST.findall(f.read_text()):
      for name in re.findall(r"['\"](\w+)['\"]", group):
        if name not in known:
          problems.append(f"{f.relative_to(REPO)}: service {name}")
  assert not problems, problems


# ---------------------------------------------------------------- params
PARAMS_H = OPENPILOT / "common" / "params_keys.h"
TYPE_OF = {"STRING": str, "BOOL": bool, "INT": int, "FLOAT": float, "JSON": (dict, list), "BYTES": bytes}


def param_types() -> dict[str, str]:
  return dict(re.findall(r'\{"(\w+)", \{[^,}]+,\s*(\w+)', PARAMS_H.read_text()))


def _params_methods() -> set[str]:
  tree = ast.parse((OPENPILOT / "common" / "params.py").read_text())
  cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Params")
  return {n.name for n in cls.body if isinstance(n, ast.FunctionDef)}


PARAMS_OWNER = re.compile(r"\b(?:params|_params|self\.params|self\._params|Params\(\)|ui_state\.params|self\.params_)\.(\w+)\(")
KEY_CALL = re.compile(r"\.(?:get_bool|get|put_bool|put|remove|get_default_value|check_key|get_type)\(\s*[\"'](\w+)[\"']")
FORK_LITERAL = re.compile(r"[\"'](Fork[A-Z]\w+)[\"']")


def test_params_keys_and_methods_exist():
  keys = param_types()
  methods = _params_methods()
  problems = []
  for f in fork_files():
    text = f.read_text()
    rel = f.relative_to(REPO)
    uses_params = "Params" in text or "ui_state" in text   # a file without them only has dicts called params
    if uses_params:
      problems += [f"{rel}: Params has no method {m}" for m in PARAMS_OWNER.findall(text) if m not in methods]
    for m in KEY_CALL.finditer(text):
      owner = text[max(m.start() - 30, 0):m.start()].split()[-1:] or [""]   # e.g. self.params, Params(), ui_state.params
      if "param" in owner[0].lower() and m.group(1) not in keys:
        problems.append(f"{rel}: Params key {m.group(1)}")
    problems += [f"{rel}: Params key {k}" for k in FORK_LITERAL.findall(text) if k not in keys]
  yaml = OPENPILOT / "sunnypilot" / "sunnylink" / "settings_ui_src" / "pages" / "toggles.yaml"
  problems += [f"toggles.yaml: Params key {k}" for k in set(re.findall(r"\b(Fork[A-Z]\w+)", yaml.read_text())) if k not in keys]
  assert not problems, "\n".join(problems)


def test_params_put_gets_the_keys_type():
  """Params.put() raises TypeError when the value's type isn't the key's (e.g. a str for an INT key).
  Checks the fork's put() calls whose value type can be told from the code."""
  keys = param_types()
  problems = []
  for f in fork_files():
    for node in ast.walk(ast.parse(f.read_text())):
      if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "put" and len(node.args) >= 2):
        continue
      key, value = node.args[0], node.args[1]
      if not (isinstance(key, ast.Constant) and isinstance(key.value, str) and key.value in keys):
        continue
      want = TYPE_OF.get(keys[key.value])
      got = None
      if isinstance(value, ast.Constant):
        got = type(value.value)
      elif isinstance(value, ast.JoinedStr):
        got = str
      elif isinstance(value, ast.Call) and isinstance(value.func, ast.Name) and value.func.id in ("str", "int", "bool", "float"):
        got = {"str": str, "int": int, "bool": bool, "float": float}[value.func.id]
      if got is not None and want is not None and not (got is want or (isinstance(want, tuple) and got in want)):
        problems.append(f"{f.relative_to(REPO)}:{node.lineno} put({key.value!r}, {got.__name__}) but the key is {keys[key.value]}")
  assert not problems, problems


def test_fork_params_types():
  """The fork's own params read with get_bool must be BOOL, whole numbers INT, and the tenths-of-a-second times FLOAT."""
  keys = param_types()
  from openpilot.sunnypilot.fork.longitudinal import ForkLongitudinal
  for k in ForkLongitudinal.BOOL_KEYS:
    assert keys[k] == "BOOL", k
  for k in ForkLongitudinal.INT_KEYS:
    assert keys[k] == "INT", k
  for k in ForkLongitudinal.FLOAT_KEYS:
    assert keys[k] == "FLOAT", k
  for k in ("ForkNudgePoint", "ForkNudgeStrength", "ForkClassicMinSpeed", "ForkCruiseModeTap"):
    assert keys[k] == "INT", k
  for k in ("ForkCoastLeadTime", "ForkComfortTtc"):
    assert keys[k] == "FLOAT", k
  assert keys["ForkFootagePin"] == "STRING"
