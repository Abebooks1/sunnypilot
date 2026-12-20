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


def test_left_column_fits_bars_and_lead_speed():
  import itertools
  # compact following distance bars (mici long_indicator.py icon sizes x scale) sit between the driver icon and the
  # car-ahead speed caption, in order and without overlapping
  from openpilot.sunnypilot.fork.radar_gap import LEAD_CAPTION_Y, LEAD_VALUE_Y, BARS_COMPACT_SCALE, BARS_COMPACT_Y, \
    BARS_COMPACT_DIAL_Y
  heights = (31, 8, 9, 10)                      # car, distance_1, distance_2, distance_3
  spans = [(y - h * BARS_COMPACT_SCALE / 2, y + h * BARS_COMPACT_SCALE / 2) for y, h in zip(BARS_COMPACT_Y, heights, strict=True)]
  assert spans[0][0] >= 64                      # below the driver icon (ends y 62)
  for (_, bottom), (top, _) in itertools.pairwise(spans):
    assert top - bottom >= 3                    # a gap between icons
  assert spans[-1][1] <= LEAD_CAPTION_Y - 4     # above the lead speed caption
  dial = 48 * BARS_COMPACT_SCALE
  assert BARS_COMPACT_DIAL_Y - dial / 2 >= 64 and BARS_COMPACT_DIAL_Y + dial / 2 <= LEAD_CAPTION_Y - 4
  assert LEAD_VALUE_Y + 26 <= 178               # value (26 px) ends above the steering wheel


def test_left_column_keeps_the_distance_bars():
  from pathlib import Path
  src = (Path(__file__).resolve().parents[3] / "selfdrive/ui/mici/onroad/augmented_road_view.py").read_text()
  start = src.index("def _render_left_panel")
  body = src[start:src.index("\n  def ", start + 10)]
  assert "self._long_indicator.render(left_rect)" in body and "set_compact(lead_on)" in body
  assert "gap.render_slot(left_rect)" in body and "if gap_on:" in body   # time gap replaces the bars when on
  assert "sign" not in body.lower().replace("design", "")


def test_lead_speed_widget_reads_only_the_radar_helper():
  from pathlib import Path
  ui = Path(__file__).resolve().parents[3] / "selfdrive/ui/sunnypilot/mici/onroad/lead_speed.py"
  src = ui.read_text()
  assert "from openpilot.sunnypilot.fork.radar_gap import" in src and "vLead" not in src


def test_time_gap_from_radar_only():
  from openpilot.sunnypilot.fork.radar_gap import radar_time_gap, format_time_gap
  rs = NS(leadOne=NS(present=True, radar=True, dRel=36., vLead=20.))
  assert radar_time_gap(rs, 20.) == 1.8 and format_time_gap(1.8) == "1.8 s"
  assert radar_time_gap(NS(leadOne=NS(present=True, radar=False, dRel=36., vLead=20.)), 20.) is None   # camera only
  assert radar_time_gap(NS(leadOne=NS(present=False, radar=False, dRel=0., vLead=0.)), 20.) is None
  assert radar_time_gap(rs, 0.5) is None                     # stopped or creeping: no gap in seconds
  assert format_time_gap(None) == "--"
  assert format_time_gap(12.3) == ">10 s" and format_time_gap(9.9) == "9.9 s"


def test_time_gap_fits_above_lead_speed():
  from openpilot.sunnypilot.fork.radar_gap import TIME_GAP_CAPTION_Y, TIME_GAP_VALUE_Y, LEAD_CAPTION_Y
  assert TIME_GAP_CAPTION_Y >= 64                            # below the driver icon (ends y 62)
  assert TIME_GAP_VALUE_Y >= TIME_GAP_CAPTION_Y + 15         # caption is 15 px
  assert TIME_GAP_VALUE_Y + 26 <= LEAD_CAPTION_Y - 8         # value (26 px) clears the "lead" caption


def test_time_gap_widget_reads_only_the_radar_helper():
  from pathlib import Path
  ui = Path(__file__).resolve().parents[3] / "selfdrive/ui/sunnypilot/mici/onroad/time_gap.py"
  src = ui.read_text()
  assert "from openpilot.sunnypilot.fork.radar_gap import" in src and "dRel" not in src
