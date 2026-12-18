"""Every camry fork feature starts switched on after a fresh install (manager writes these defaults)."""
import re
from pathlib import Path

PARAMS_KEYS = Path(__file__).resolve().parents[3] / "common" / "params_keys.h"
FORK_KEY = re.compile(r'\{"(Fork\w+)", \{[^,]+, (BOOL|INT), "([^"]*)"\}\}')


def _fork_defaults() -> dict[str, tuple[str, str]]:
  return {key: (kind, default) for key, kind, default in FORK_KEY.findall(PARAMS_KEYS.read_text())}


def test_every_fork_toggle_defaults_on():
  defaults = _fork_defaults()
  assert len(defaults) >= 11
  for key, (kind, default) in defaults.items():
    if kind == "BOOL":
      assert default == "1", key


def test_accel_profile_defaults_to_normal():
  from openpilot.sunnypilot.fork.longitudinal import ACCEL_PROFILE_NORMAL
  assert _fork_defaults()["ForkAccelProfile"] == ("INT", str(ACCEL_PROFILE_NORMAL))


def test_settings_page_lists_every_fork_param():
  page = (PARAMS_KEYS.parents[1] / "selfdrive/ui/sunnypilot/mici/layouts/fork.py").read_text()
  for key in _fork_defaults():
    assert f'"{key}"' in page, key
