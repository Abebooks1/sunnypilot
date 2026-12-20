"""Strict stand-ins for cereal messages, built from the repo's own .capnp files (test helper, no pycapnp needed).

On the device pycapnp raises AttributeError for a field a struct doesn't have, and enum fields have no int(). The plain
stand-ins in the unit tests (SimpleNamespace, MagicMock) accept anything, which is how renamed fields (radarState
leadOne.status -> present) and enum conversions only failed on the car. A StrictStruct only answers fields the schema
has, gives the schema's default for unset ones, and refuses unknown fields on read and on write.

Parsing covers what cereal uses: nested structs and enums, groups, named and unnamed unions, lists and `using` imports.
"""
import re
from functools import cache
from pathlib import Path

TESTS = Path(__file__).resolve().parent
OPENPILOT = TESTS.parents[2]
REPO = OPENPILOT.parent
SCHEMA_FILES = {
  "log": OPENPILOT / "cereal" / "log.capnp",
  "custom": OPENPILOT / "cereal" / "custom.capnp",
  "deprecated": OPENPILOT / "cereal" / "deprecated.capnp",
  "car": REPO / "opendbc_repo" / "opendbc" / "car" / "car.capnp",
}
PRIMITIVE_DEFAULTS = {
  "Bool": False, "Text": "", "Data": b"", "Void": None,
  **dict.fromkeys(("Int8", "Int16", "Int32", "Int64", "UInt8", "UInt16", "UInt32", "UInt64"), 0),
  **dict.fromkeys(("Float32", "Float64"), 0.0),
}

STRUCT_RE = re.compile(r"^\s*struct\s+(\w+)(?:\([^)]*\))?\s*(?:@0x[0-9a-f]+)?\s*\{")
ENUM_RE = re.compile(r"^\s*enum\s+(\w+)\s*(?:@0x[0-9a-f]+)?\s*\{")
GROUP_RE = re.compile(r"^\s*(\w+)\s*:\s*(group|union)\s*\{")
UNION_RE = re.compile(r"^\s*union\s*\{")
FIELD_RE = re.compile(r"^\s*(\w+)\s*@(\d+)\s*:\s*([\w.()\s,]+?)\s*(?:=\s*([^;$]+?))?\s*(?:\$[^;]*)?;")
ENUMERANT_RE = re.compile(r"^\s*(\w+)\s*@(\d+)\s*(?:\$[^;]*)?;")


class Schema:
  def __init__(self, name):
    self.name = name                  # qualified, e.g. log.ModelDataV2.XYZTData
    self.fields: dict[str, tuple[str, str | None]] = {}  # field -> (type text or "@group:<qualified>", default text)
    self.union_fields: list[str] = []


class EnumSchema:
  def __init__(self, name):
    self.name = name
    self.values: list[str] = []


@cache
def registry() -> dict:
  reg: dict = {}
  for file_key, path in SCHEMA_FILES.items():
    _parse(file_key, path.read_text(), reg)
  return reg


def _parse(file_key: str, text: str, reg: dict) -> None:
  stack: list = []   # (kind, obj, in_union)
  for raw in text.splitlines():
    line = raw.split("#", 1)[0]
    if not line.strip():
      continue
    opened = line.count("{")
    closed = line.count("}")
    top = stack[-1] if stack else None
    m = STRUCT_RE.match(line)
    if m:
      parent = _owner(stack)
      qual = f"{parent.name}.{m.group(1)}" if parent else f"{file_key}.{m.group(1)}"
      s = Schema(qual)
      reg[qual] = s
      stack.append(("struct", s, False))
      continue
    m = ENUM_RE.match(line)
    if m:
      parent = _owner(stack)
      qual = f"{parent.name}.{m.group(1)}" if parent else f"{file_key}.{m.group(1)}"
      e = EnumSchema(qual)
      reg[qual] = e
      stack.append(("enum", e, False))
      if closed:
        stack.pop()
      continue
    m = GROUP_RE.match(line)
    if m and top is not None:
      owner = _owner(stack)
      qual = f"{owner.name}.{m.group(1)}"
      g = Schema(qual)
      reg[qual] = g
      owner.fields[m.group(1)] = (f"@group:{qual}", None)
      if top[2]:
        owner.union_fields.append(m.group(1))
      stack.append(("struct", g, False))
      if m.group(2) == "union":
        stack[-1] = ("struct", g, True)
      continue
    if UNION_RE.match(line) and top is not None:
      stack.append(("union", top[1], True))
      continue
    if top is not None and top[0] == "enum":
      m = ENUMERANT_RE.match(line)
      if m:
        top[1].values.append(m.group(1))
    elif top is not None:
      m = FIELD_RE.match(line)
      if m:
        owner = _owner(stack)
        owner.fields[m.group(1)] = (m.group(3).replace(" ", ""), m.group(4))
        if top[2] or top[0] == "union":
          owner.union_fields.append(m.group(1))
    for _ in range(closed - opened if closed > opened else 0):
      if stack:
        stack.pop()


def _owner(stack):
  for kind, obj, _ in reversed(stack):
    if kind in ("struct", "union"):
      return obj
  return None


def find(name: str, scope: str = "log"):
  """A struct or enum by name: qualified (log.CarState), Car.X style, or a short name searched from the scope outward."""
  reg = registry()
  name = name.replace("Car.", "car.", 1).replace("Custom.", "custom.", 1).replace("Deprecated.", "deprecated.", 1)
  if name in reg:
    return reg[name]
  parts = scope.split(".")
  while parts:
    cand = ".".join(parts + [name])
    if cand in reg:
      return reg[cand]
    parts.pop()
  for file_key in SCHEMA_FILES:
    if f"{file_key}.{name}" in reg:
      return reg[f"{file_key}.{name}"]
  raise KeyError(f"no capnp type {name} (from {scope})")


class StrictEnum:
  """Like pycapnp's _DynamicEnum: compares with the enumerant's name, has .raw, and no int()."""
  def __init__(self, schema: EnumSchema, value):
    if isinstance(value, StrictEnum):
      value = str(value)
    if isinstance(value, int):
      value = schema.values[value]
    if value not in schema.values:
      raise AttributeError(f"{schema.name} has no enumerant {value}")
    self._schema, self._value = schema, value

  @property
  def raw(self) -> int:
    return self._schema.values.index(self._value)

  def __eq__(self, other):
    if isinstance(other, StrictEnum):
      return str(other) == self._value
    if isinstance(other, str):
      if other not in self._schema.values:
        raise AttributeError(f"{self._schema.name} has no enumerant {other}")
      return other == self._value
    if isinstance(other, int):
      return other == self.raw
    return NotImplemented

  def __hash__(self):
    return hash(self._value)

  def __str__(self):
    return self._value

  __repr__ = __str__


class StrictStruct:
  """A message, or part of one, that only knows the schema's fields."""
  def __init__(self, schema: Schema, **values):
    object.__setattr__(self, "_schema", schema)
    object.__setattr__(self, "_values", {})
    for k, v in values.items():
      setattr(self, k, v)

  def _type(self, field: str):
    try:
      return self._schema.fields[field]
    except KeyError:
      raise AttributeError(f"{self._schema.name} has no field '{field}'") from None

  def __getattr__(self, field: str):
    if field.startswith("__"):
      raise AttributeError(field)
    type_text, default = self._type(field)
    values = object.__getattribute__(self, "_values")
    if field not in values:
      values[field] = _default(type_text, default, self._schema.name)
    return values[field]

  def __setattr__(self, field: str, value):
    type_text, _ = self._type(field)
    object.__getattribute__(self, "_values")[field] = _convert(type_text, value, self._schema.name)

  def which(self) -> str:
    set_fields = [f for f in self._schema.union_fields if f in self._values]
    if set_fields:
      return set_fields[-1]
    if not self._schema.union_fields:
      raise AttributeError(f"{self._schema.name} has no union")
    return self._schema.union_fields[0]

  def init(self, field: str, size: int | None = None):
    type_text, _ = self._type(field)
    if size is not None:
      setattr(self, field, [None] * size if not type_text.startswith("List(") else
              [_default(type_text[5:-1], None, self._schema.name) for _ in range(size)])
    else:
      setattr(self, field, _default(type_text, None, self._schema.name))
    return getattr(self, field)

  def __repr__(self):
    return f"<{self._schema.name} {self._values}>"


def _default(type_text: str, default, scope: str):
  if type_text.startswith("@group:"):
    return StrictStruct(registry()[type_text[7:]])
  if type_text.startswith("List("):
    return []
  if type_text in PRIMITIVE_DEFAULTS:
    if default is None or type_text in ("Text", "Data", "Void"):
      return PRIMITIVE_DEFAULTS[type_text]
    if type_text == "Bool":
      return default.strip() == "true"
    return float(default) if "Float" in type_text else int(default)
  t = find(type_text, scope)
  if isinstance(t, EnumSchema):
    return StrictEnum(t, default.strip() if default else t.values[0])
  return StrictStruct(t)


def _convert(type_text: str, value, scope: str):
  if type_text.startswith("List("):
    inner = type_text[5:-1]
    return [_convert(inner, v, scope) for v in value]
  if type_text.startswith("@group:") or (type_text not in PRIMITIVE_DEFAULTS and isinstance(find(type_text, scope), Schema)):
    schema = registry()[type_text[7:]] if type_text.startswith("@group:") else find(type_text, scope)
    if isinstance(value, StrictStruct):
      if value._schema is not schema:
        raise TypeError(f"{value._schema.name} given for {schema.name}")
      return value
    if isinstance(value, dict):
      return StrictStruct(schema, **value)
    raise TypeError(f"{type(value).__name__} given for struct {schema.name}")
  if type_text in PRIMITIVE_DEFAULTS:
    return value
  return StrictEnum(find(type_text, scope), value)


def new(type_name: str, **values) -> StrictStruct:
  t = find(type_name)
  assert isinstance(t, Schema), type_name
  return StrictStruct(t, **values)


def event_type(service: str) -> str:
  """The struct type a service carries (log.Event union field)."""
  type_text, _ = registry()["log.Event"].fields[service]
  return type_text


def service_message(service: str, **values):
  type_text = event_type(service)
  if type_text.startswith("List(") or type_text in PRIMITIVE_DEFAULTS:
    assert not values, f"{service} is not a struct"
    return _default(type_text, None, "log")
  return StrictStruct(find(type_text, "log"), **values)


def service_names() -> set[str]:
  src = (OPENPILOT / "cereal" / "services.py").read_text()
  return set(re.findall(r'^\s*"(\w+)":\s*\(', src, re.M))


class StrictSubMaster:
  """sm[...] gives strict messages for subscribed services only, like the real SubMaster (KeyError otherwise)."""
  def __init__(self, services, **messages):
    unknown = set(services) - service_names()
    assert not unknown, f"not services in cereal/services.py: {unknown}"
    self.services = list(services)
    self.data = {s: service_message(s) for s in self.services}
    for s, msg in messages.items():
      self[s] = msg
    self.valid = dict.fromkeys(self.services, True)
    self.alive = dict.fromkeys(self.services, True)
    self.seen = dict.fromkeys(self.services, True)
    self.updated = dict.fromkeys(self.services, True)
    self.recv_frame = dict.fromkeys(self.services, 1)
    self.recv_time = dict.fromkeys(self.services, 0.)
    self.logMonoTime = dict.fromkeys(self.services, 0)
    self.frame = 1

  def __getitem__(self, s):
    return self.data[s]

  def __setitem__(self, s, msg):
    if s not in self.data:
      raise KeyError(s)
    if isinstance(msg, dict):
      msg = service_message(s, **msg)
    type_text = event_type(s)
    if not (type_text.startswith("List(") or type_text in PRIMITIVE_DEFAULTS):
      expected = find(type_text, "log")
      assert isinstance(msg, StrictStruct) and msg._schema is expected, f"{s} needs a strict {expected.name}"
    self.data[s] = msg

  def all_checks(self, *a, **k):
    return True
