"""Guards against capnp field renames that the unit tests' stand-in messages would hide.

openpilot 1.0 renamed radarState LeadData `status` to `present`; the fork kept reading `status`, which only
fails on the device (pycapnp raises on unknown fields) and took plannerd down on the first drive.
"""
import re
from pathlib import Path

FORK = Path(__file__).resolve().parents[1]
LOG_CAPNP = FORK.parents[1] / "cereal" / "log.capnp"


def _struct_fields(text: str, struct: str) -> set[str]:
  start = text.index(f"struct {struct} ")
  depth, body = 0, []
  for line in text[start:].splitlines():
    depth += line.count("{") - line.count("}")
    body.append(line)
    if depth == 0 and len(body) > 1:
      break
  return set(re.findall(r"^\s*(\w+)\s*@\d+\s*:", "\n".join(body), re.MULTILINE))


def test_lead_fields_exist():
  lead_fields = _struct_fields(LOG_CAPNP.read_text(), "LeadData")
  assert "present" in lead_fields
  src = (FORK / "longitudinal.py").read_text()
  used = set(re.findall(r"\blead\.(\w+)", src))
  assert used, "expected the fork planner code to read lead fields"
  missing = used - lead_fields
  assert not missing, f"fork reads radarState lead fields that the schema doesn't have: {missing}"
