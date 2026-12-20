"""Static check of cereal field reads in the fork's code (test helper).

Follows message values through the code without running it: sm['service'] (any SubMaster), plain assignments, loops,
list indexing and getattr(), plus function parameters with the fork's usual names (lead, model, CS, ...). Every field
read on such a value has to exist in the schema (strict_capnp), so a renamed field shows up here instead of as a
crashed process on the car. Values it can't follow are skipped, so it finds real misses and never invents them.
"""
import ast

from openpilot.sunnypilot.fork.tests import strict_capnp as sc

# parameter names the fork uses for messages, and what they hold
PARAM_TYPES = {
  "lead": "log.RadarState.LeadData", "lead_one": "log.RadarState.LeadData", "lead_two": "log.RadarState.LeadData",
  "radar_state": "log.RadarState", "radarstate": "log.RadarState", "model": "log.ModelDataV2", "modelV2": "log.ModelDataV2",
  "CS": "car.CarState", "car_state": "car.CarState", "device_state": "log.DeviceState", "car_state_sp": "custom.CarStateSP",
  "xyzt": "log.XYZTData",
}
CHECKED_TYPES = (sc.Schema,)


def _resolve(type_text: str, scope: str):
  if type_text.startswith("@group:"):
    return sc.registry()[type_text[7:]]
  if type_text.startswith("List(") or type_text in sc.PRIMITIVE_DEFAULTS:
    return type_text
  try:
    return sc.find(type_text, scope)
  except KeyError:
    return None


class _Checker(ast.NodeVisitor):
  def __init__(self, filename: str):
    self.filename = filename
    self.problems: list[str] = []
    self.env_stack: list[dict] = [{}]

  # ---- types of expressions ----
  def type_of(self, node):
    """A Schema, a 'List(...)' text with its scope, or None when unknown."""
    if isinstance(node, ast.Subscript):
      base = node.value
      key = node.slice
      if isinstance(key, ast.Constant) and isinstance(key.value, str) and self._is_sm(base):
        if key.value in sc.registry()["log.Event"].fields:
          return _resolve(sc.event_type(key.value), "log")
        return None
      inner = self.type_of(base)
      if isinstance(inner, tuple) and inner[0].startswith("List("):
        return self._elem(inner)
      return None
    if isinstance(node, ast.Attribute):
      base = self.type_of(node.value)
      if isinstance(base, sc.Schema):
        return self._field(base, node.attr, node)
      return None
    if isinstance(node, ast.Name):
      return self.env_stack[-1].get(node.id)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "getattr" and len(node.args) >= 2:
      base = self.type_of(node.args[0])
      if isinstance(base, sc.Schema) and isinstance(node.args[1], ast.Constant):
        return self._field(base, node.args[1].value, node)
    return None

  @staticmethod
  def _is_sm(node) -> bool:
    return (isinstance(node, ast.Name) and node.id == "sm") or (isinstance(node, ast.Attribute) and node.attr == "sm")

  def _field(self, schema, field, node):
    if field in ("which", "to_dict", "as_builder", "as_reader", "init", "schema", "copy", "total_size", "to_bytes"):
      return None
    if field not in schema.fields:
      self.problems.append(f"{self.filename}:{node.lineno} {schema.name} has no field '{field}'")
      return None
    type_text, _ = schema.fields[field]
    t = _resolve(type_text, schema.name)
    if isinstance(t, str) and t.startswith("List("):
      return (t, schema.name)
    return t if isinstance(t, sc.Schema) else None

  @staticmethod
  def _elem(list_type):
    text, scope = list_type
    inner = text[5:-1]
    t = _resolve(inner, scope)
    if isinstance(t, str) and t.startswith("List("):
      return (t, scope)
    return t if isinstance(t, sc.Schema) else None

  # ---- scopes ----
  def visit_FunctionDef(self, node):
    env = {}
    for a in [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]:
      if a.arg in PARAM_TYPES:
        env[a.arg] = sc.registry()[PARAM_TYPES[a.arg]]
    self.env_stack.append(env)
    self.generic_visit(node)
    self.env_stack.pop()

  visit_AsyncFunctionDef = visit_FunctionDef

  def visit_Assign(self, node):
    self.visit(node.value)
    t = self.type_of(node.value)
    for target in node.targets:
      self._bind(target, node.value, t)

  def _bind(self, target, value, t):
    env = self.env_stack[-1]
    if isinstance(target, ast.Name):
      if t is not None:
        env[target.id] = t
      else:
        env.pop(target.id, None)
    elif isinstance(target, ast.Tuple) and isinstance(value, ast.Tuple) and len(target.elts) == len(value.elts):
      for tg, v in zip(target.elts, value.elts, strict=True):
        self._bind(tg, v, self.type_of(v))

  def visit_For(self, node):
    self.visit(node.iter)
    it = self.type_of(node.iter)
    if isinstance(node.target, ast.Name) and isinstance(it, tuple):
      elem = self._elem(it)
      if elem is not None:
        self.env_stack[-1][node.target.id] = elem
    for n in node.body + node.orelse:
      self.visit(n)

  def visit_Attribute(self, node):
    self.type_of(node)   # reports unknown fields on the way
    self.generic_visit(node)

  def visit_Call(self, node):
    if isinstance(node.func, ast.Name) and node.func.id == "getattr":
      self.type_of(node)
    self.generic_visit(node)


def check_source(source: str, filename: str) -> list[str]:
  checker = _Checker(filename)
  checker.visit(ast.parse(source))
  # one report per line and field
  return sorted(set(checker.problems))
