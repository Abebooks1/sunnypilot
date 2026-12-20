from types import SimpleNamespace as NS

from openpilot.sunnypilot.fork.radar_gap import radar_gap, format_gap, NO_RADAR


def _rs(present=True, radar=True, d=23.47):
  return NS(leadOne=NS(present=present, radar=radar, dRel=d))


def test_radar_lead_shows_its_distance():
  assert radar_gap(_rs()) == 23.47
  assert format_gap(radar_gap(_rs())) == "23.5 m"


def test_camera_only_lead_is_never_shown():
  assert radar_gap(_rs(radar=False)) is None
  assert format_gap(radar_gap(_rs(radar=False))) == NO_RADAR


def test_no_lead():
  assert radar_gap(_rs(present=False)) is None
  assert radar_gap(_rs(present=False, radar=False)) is None


def test_reads_only_real_lead_fields():
  import re
  from pathlib import Path
  fork = Path(__file__).resolve().parents[1]
  src = (fork / "radar_gap.py").read_text()
  log = (fork.parents[1] / "cereal" / "log.capnp").read_text()
  start = log.index("struct LeadData {")
  body = log[start:log.index("deprecated :group", start)]
  fields = set(re.findall(r"^\s*(\w+)\s*@\d+", body, re.MULTILINE))
  used = set(re.findall(r"\blead\.(\w+)", src))
  assert used == {"present", "radar", "dRel", "vLead"}
  assert used <= fields


def test_driving_screen_uses_the_radar_only_helper():
  from pathlib import Path
  ui = Path(__file__).resolve().parents[3] / "selfdrive/ui/sunnypilot/mici/onroad/radar_distance.py"
  src = ui.read_text()
  assert "from openpilot.sunnypilot.fork.radar_gap import" in src
  assert "dRel" not in src  # the screen never reads a distance itself


def test_lead_speed_from_radar_only():
  from openpilot.sunnypilot.fork.radar_gap import radar_lead_speed, format_lead_speed
  rs = NS(leadOne=NS(present=True, radar=True, dRel=30., vLead=20.))
  assert radar_lead_speed(rs) == 20. and format_lead_speed(20., True) == "72"
  assert format_lead_speed(20., False) == "45"
  assert radar_lead_speed(NS(leadOne=NS(present=True, radar=False, dRel=30., vLead=20.))) is None   # camera only
  assert radar_lead_speed(NS(leadOne=NS(present=False, radar=False, dRel=0., vLead=0.))) is None
  assert format_lead_speed(None, True) == "--"
  assert radar_lead_speed(NS(leadOne=NS(present=True, radar=True, dRel=5., vLead=-0.3))) == 0.


def test_left_column_fits_sign_and_lead_speed():
  from openpilot.sunnypilot.fork.radar_gap import LEAD_CAPTION_Y, LEAD_VALUE_Y
  from openpilot.sunnypilot.fork.sign_reader import display as sd
  for width in (72, 92):
    _cx, cy, d = sd.slot_geometry(0., 0., width, compact=True)
    assert cy - d / 2 >= 66                     # below the driver icon
    assert cy + d / 2 <= LEAD_CAPTION_Y - 2     # above the lead speed caption
  assert LEAD_VALUE_Y + 26 <= 178               # value (26 px) ends above the steering wheel


def test_lead_speed_widget_reads_only_the_radar_helper():
  from pathlib import Path
  ui = Path(__file__).resolve().parents[3] / "selfdrive/ui/sunnypilot/mici/onroad/lead_speed.py"
  src = ui.read_text()
  assert "from openpilot.sunnypilot.fork.radar_gap import" in src and "vLead" not in src
