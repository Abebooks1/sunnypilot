"""Every camry fork feature starts switched on after a fresh install (manager writes these defaults)."""
import re
from pathlib import Path

PARAMS_KEYS = Path(__file__).resolve().parents[3] / "common" / "params_keys.h"
STATE_KEYS = {"ForkCruiseClassic", "ForkCruiseModeTap"}  # remembered state, not a setting: starts off, not on the settings page
# the user asked for the first one to start off; the others change what the door locks did when they liked it
OFF_BY_DEFAULT = {"ForkClassicMinSpeedOn", "ForkDoorUnlockBrake", "ForkDoorUnlockBelt", "ForkDoorUnlockStop"}
FORK_KEY = re.compile(r'\{"(Fork\w+)", \{[^,]+, (BOOL|INT|FLOAT), "([^"]*)"\}\}')


def _fork_defaults() -> dict[str, tuple[str, str]]:
  return {key: (kind, default) for key, kind, default in FORK_KEY.findall(PARAMS_KEYS.read_text()) if key not in STATE_KEYS}


def test_every_fork_toggle_defaults_on():
  defaults = _fork_defaults()
  assert len(defaults) >= 11
  for key, (kind, default) in defaults.items():
    if kind == "BOOL":
      assert default == ("0" if key in OFF_BY_DEFAULT else "1"), key


def test_accel_profile_defaults_to_normal():
  from openpilot.sunnypilot.fork.longitudinal import ACCEL_PROFILE_NORMAL
  assert _fork_defaults()["ForkAccelProfile"] == ("INT", str(ACCEL_PROFILE_NORMAL))


def test_settings_page_lists_every_fork_param():
  page = (PARAMS_KEYS.parents[1] / "selfdrive/ui/sunnypilot/mici/layouts/fork.py").read_text()
  for key in _fork_defaults():
    assert f'"{key}"' in page, key


def test_remembered_cruise_mode_starts_smart():
  found = {k: (t, d) for k, t, d in FORK_KEY.findall(PARAMS_KEYS.read_text())}
  assert found["ForkCruiseClassic"] == ("BOOL", "0")


def test_footage_info_sits_right_above_the_footage_toggle():
  # the settings page places widgets by list position; keep the footage address/PIN panel next to its toggle
  import re
  page = (PARAMS_KEYS.parents[1] / "selfdrive/ui/sunnypilot/mici/layouts/fork.py").read_text()
  toggles = page[page.index("self._toggles: list[BigParamControl] = ["):page.index("    ]\n", page.index("self._toggles: list"))]
  keys = re.findall(r'toggle\("[^"]+", "(Fork\w+)"', toggles)
  idx = keys.index("ForkFootagePage")
  assert f"self._footage_info, self._toggles[{idx}], self._new_pin" in page
