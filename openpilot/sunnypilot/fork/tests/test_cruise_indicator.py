from types import SimpleNamespace as NS

from openpilot.sunnypilot.fork.cruise_indicator import cruise_indicator, indicator_from_sm, next_tap_value, SMART, CLASSIC


def test_engaged_smart_and_classic():
  assert cruise_indicator(True, True, True, False).kind == SMART
  ind = cruise_indicator(True, True, True, True)
  assert ind.kind == CLASSIC and ind.value == "CLASSIC"


def test_main_on_without_set_speed_shows_the_chosen_mode():
  assert cruise_indicator(True, False, True, False) == ("cruise ready", "SMART", SMART, False)
  assert cruise_indicator(True, False, True, True) == ("cruise ready", "CLASSIC", CLASSIC, False)


def test_main_off_shows_the_chosen_mode_dim():
  assert cruise_indicator(True, False, False, False) == ("cruise off", "SMART", SMART, True)
  assert cruise_indicator(True, False, False, True) == ("cruise off", "CLASSIC", CLASSIC, True)
  assert not cruise_indicator(True, False, True, True).dim


def test_tap_value_always_changes():
  assert next_tap_value(None) == 1 and next_tap_value(5) == 6 and next_tap_value("x") == 1
  assert next_tap_value(999_999) == 0


def test_hold_bar_with_main_off():
  from openpilot.sunnypilot.fork.cruise_indicator import CueTracker
  cues = CueTracker()
  ind = cruise_indicator(True, False, False, False)
  assert cues.update(ind, True, 0.0)[0] == 0.0
  assert cues.update(ind, True, 0.5)[0] == 0.5


def test_stock_cruise_shows_nothing():
  assert cruise_indicator(False, True, True, False) is None


class _SM(dict):
  def __init__(self, valid=True, **msgs):
    super().__init__(**msgs)
    self.valid = dict.fromkeys(msgs, valid)


def test_reads_real_message_fields():
  sm = _SM(selfdriveState=NS(enabled=True), carState=NS(cruiseState=NS(available=True)),
           selfdriveStateSP=NS(forkClassicCruise=True))
  assert indicator_from_sm(sm, True).kind == CLASSIC
  sm.valid['selfdriveStateSP'] = False
  assert indicator_from_sm(sm, True).kind == SMART


def test_field_names_in_schema():
  import re
  from pathlib import Path
  fork = Path(__file__).resolve().parents[1]
  cereal = fork.parents[1] / "cereal"
  src = (fork / "cruise_indicator.py").read_text()
  assert "forkClassicCruise" in src and re.search(r"forkClassicCruise @\d+ :Bool", (cereal / "custom.capnp").read_text())
  log = (cereal / "log.capnp").read_text()
  start = log.index("struct SelfdriveState {")
  assert re.search(r"^\s*enabled @\d+ :Bool", log[start:start + 3000], re.MULTILINE)
  car = (fork.parents[2] / "opendbc_repo/opendbc/car/car.capnp").read_text()
  assert re.search(r"^\s*cruiseState @\d+ :CruiseState", car, re.MULTILINE)
  cs = car.index("struct CruiseState {")
  assert re.search(r"^\s*available @\d+ :Bool", car[cs:cs + 1500], re.MULTILINE)


def test_gap_button_bit_matches_schema():
  import re
  from pathlib import Path
  from openpilot.sunnypilot.fork.cruise_indicator import GAP_ADJUST_CRUISE
  fork = Path(__file__).resolve().parents[1]
  car = (fork.parents[2] / "opendbc_repo/opendbc/car/car.capnp").read_text()
  assert re.search(rf"gapAdjustCruise @{GAP_ADJUST_CRUISE};", car)
  assert re.search(r"buttonsPressed @\d+ :UInt16", (fork.parents[1] / "cereal/custom.capnp").read_text())


def test_gap_button_down():
  from openpilot.sunnypilot.fork.cruise_indicator import gap_button_down
  assert gap_button_down(_SM(selfdriveStateSP=NS(buttonsPressed=1 << 11)))
  assert not gap_button_down(_SM(selfdriveStateSP=NS(buttonsPressed=1 << 3)))
  assert not gap_button_down(_SM(valid=False, selfdriveStateSP=NS(buttonsPressed=1 << 11)))


def test_hold_bar_and_switch_highlight():
  from openpilot.sunnypilot.fork.cruise_indicator import CueTracker, HIGHLIGHT_TIME
  from openpilot.sunnypilot.fork.cruise_modes import HOLD_TIME
  smart, classic = cruise_indicator(True, True, True, False), cruise_indicator(True, True, True, True)
  cues = CueTracker()
  assert cues.update(smart, False, 0.0) == (None, False)
  assert cues.update(smart, True, 0.1) == (0.0, False)
  progress, _ = cues.update(smart, True, 0.1 + HOLD_TIME / 2)
  assert abs(progress - 0.5) < 1e-6
  assert cues.update(classic, True, 0.1 + HOLD_TIME) == (1.0, True)
  assert cues.update(classic, False, 0.2 + HOLD_TIME) == (None, True)
  assert cues.update(classic, False, 0.2 + HOLD_TIME + HIGHLIGHT_TIME) == (None, False)
  # bar with the main button off too (switching works there now), and turning the main button on is not a switch
  off = cruise_indicator(True, False, False, False)
  cues = CueTracker()
  assert cues.update(off, True, 0.0) == (0.0, False)
  assert cues.update(smart, False, 0.1) == (None, False)
  # bar with the main button on but not engaged (switching works there too)
  ready = cruise_indicator(True, False, True, False)
  assert cues.update(ready, True, 0.2) == (0.0, False)


def test_nudge_cue_caption():
  assert cruise_indicator(True, False, False, False, nudge_ready=True).caption == "lane nudge"
  assert cruise_indicator(True, False, False, True, nudge_ready=True, nudging=True).caption == "nudging"
  assert cruise_indicator(True, False, True, False, nudge_ready=True, nudging=True).caption == "cruise ready"
  assert cruise_indicator(True, False, False, False).caption == "cruise off"


def test_nudge_cue_from_messages():
  def sm(main_on=False, mads=True, v=25., lat=False):
    return _SM(selfdriveState=NS(enabled=False), carState=NS(cruiseState=NS(available=main_on), vEgo=v),
               selfdriveStateSP=NS(forkClassicCruise=False, mads=NS(active=mads)), carControl=NS(latActive=lat))
  assert indicator_from_sm(sm(), True, True).caption == "lane nudge"
  assert indicator_from_sm(sm(lat=True), True, True).caption == "nudging"
  assert indicator_from_sm(sm(mads=False), True, True).caption == "cruise off"
  assert indicator_from_sm(sm(v=4.), True, True).caption == "cruise off"
  assert indicator_from_sm(sm(), True, False).caption == "cruise off"   # nudge toggle off


def test_nudge_cue_fields_in_schema():
  import re
  from pathlib import Path
  fork = Path(__file__).resolve().parents[1]
  cereal = fork.parents[1] / "cereal"
  custom = (cereal / "custom.capnp").read_text()
  start = custom.index("struct ModularAssistiveDrivingSystem")
  assert re.search(r"^\s*active @\d+ :Bool", custom[start:start + 600], re.MULTILINE)
  assert re.search(r"^\s*mads @\d+ :ModularAssistiveDrivingSystem", custom, re.MULTILINE)
  car = (fork.parents[2] / "opendbc_repo/opendbc/car/car.capnp").read_text()
  cc = car.index("struct CarControl {")
  assert re.search(r"^\s*latActive @\d+\s*:\s*Bool", car[cc:cc + 1500], re.MULTILINE)
  assert re.search(r"^\s*vEgo @\d+ :Float32", car, re.MULTILINE)
