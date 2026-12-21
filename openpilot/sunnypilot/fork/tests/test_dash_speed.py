"""Car-ahead speed on the dash's scale (sunnypilot/fork/dash_speed.py). Display only."""
from pathlib import Path
from types import SimpleNamespace as NS

from opendbc.car import Bus
from openpilot.sunnypilot.fork.dash_speed import DashScale, LEARN_MIN_SPEED, SCALE_MAX, cluster_scale, dash_speed, \
  display_scale
from openpilot.sunnypilot.fork.radar_gap import format_lead_speed, radar_lead_speed

FORK = Path(__file__).resolve().parents[1]
OPENPILOT = FORK.parents[1]
TOYOTA = NS(brand="toyota")


class _AddingVL(dict):
  """Like opendbc's VLDict: a missing [] lookup would add the message."""
  def __getitem__(self, key):
    raise AssertionError(f"must not add {key} to the parser")


def _parsers(**msgs):
  vl = _AddingVL()
  for name, sigs in msgs.items():
    dict.__setitem__(vl, name, sigs)
  return {Bus.pt: NS(vl=vl)}


def test_dash_speed_km():
  v = dash_speed(TOYOTA, _parsers(BODY_CONTROL_STATE_2={"UI_SPEED": 108., "UNITS": 1.}))
  assert abs(v * 3.6 - 108.) < 1e-6


def test_dash_speed_miles():
  v = dash_speed(TOYOTA, _parsers(BODY_CONTROL_STATE_2={"UI_SPEED": 60., "UNITS": 3.}))
  assert abs(v - 60 * 0.44704) < 1e-6


def test_dash_speed_unknown():
  assert dash_speed(TOYOTA, _parsers()) == 0.   # message missing: not added to the parser
  assert dash_speed(TOYOTA, _parsers(BODY_CONTROL_STATE_2={"UI_SPEED": 0., "UNITS": 1.})) == 0.
  assert dash_speed(TOYOTA, _parsers(BODY_CONTROL_STATE_2={"UI_SPEED": 80., "UNITS": 0.})) == 0.
  assert dash_speed(NS(brand="honda"), _parsers(BODY_CONTROL_STATE_2={"UI_SPEED": 80., "UNITS": 1.})) == 0.
  assert dash_speed(TOYOTA, {}) == 0.


def _drive(scale_obj, true_kph, dash_ratio, seconds, rounding=round):
  out = 0.
  for i in range(int(seconds * 100)):
    true_kph_i = true_kph + 5 * ((i // 300) % 2)   # speed wanders a little, like real driving
    dash_kph = rounding(true_kph_i * dash_ratio)
    out = scale_obj.update(dash_kph / 3.6, true_kph_i / 3.6)
  return out


def test_learns_dash_ratio():
  s = DashScale()
  assert s.update(0., 25.) == 0.   # nothing learned yet
  got = _drive(s, 100., 1.06, 60.)
  assert abs(got - 1.06) < 0.006


def test_ignores_slow_driving_and_bad_readings():
  s = DashScale()
  assert s.update(20 / 3.6, LEARN_MIN_SPEED - 0.5) == 0.   # too slow to learn from
  assert s.update(200 / 3.6, 100 / 3.6) == 0.               # 2x: wrong unit or stale message, ignored
  _drive(s, 90., 1.04, 30.)
  held = s.update(0., 25.)                                  # signal drops out: keeps what it learned
  assert abs(held - 1.04) < 0.006
  assert s.update(300 / 3.6, 100 / 3.6) == held


def test_scale_is_clamped():
  assert display_scale(NS(forkDashScale=1.5), NS(vEgo=30., vEgoCluster=30.)) == SCALE_MAX
  assert display_scale(NS(forkDashScale=0.9), NS(vEgo=30., vEgoCluster=30.)) == 1.0


def test_falls_back_to_comma_screen_ratio():
  cs = NS(vEgo=30., vEgoCluster=30. * 1.015)
  assert abs(display_scale(NS(forkDashScale=0.), cs) - 1.015) < 1e-6
  assert abs(display_scale(None, cs) - 1.015) < 1e-6    # carStateSP not valid
  assert cluster_scale(0., 0.) == 1.


def test_followed_car_reads_like_our_dash():
  """The reported case: following at a steady gap, the radar says the car ahead goes our true speed (100 km/h). The
  dash reads 106, so the readout must say 106, not 100."""
  rs = NS(leadOne=NS(present=True, radar=True, dRel=40., vLead=100 / 3.6))
  scale = display_scale(NS(forkDashScale=1.06), NS(vEgo=100 / 3.6, vEgoCluster=101.5 / 3.6))
  assert format_lead_speed(radar_lead_speed(rs, scale), True) == "106"
  assert format_lead_speed(radar_lead_speed(rs), True) == "100"   # old figure (true speed)
  assert radar_lead_speed(NS(leadOne=NS(present=True, radar=False, dRel=40., vLead=27.)), scale) is None  # camera only


def test_wiring():
  card = (OPENPILOT / "selfdrive/car/card.py").read_text()
  assert "CS_SP.forkDashScale = self.fork_dash_scale.update(dash_speed(self.CP, self.CI.can_parsers), CS.vEgo)" in card
  assert "forkDashScale @2 :Float32" in (OPENPILOT / "cereal/custom.capnp").read_text()
  ui = (OPENPILOT / "selfdrive/ui/sunnypilot/mici/onroad/lead_speed.py").read_text()
  assert "display_scale(car_state_sp, sm['carState'])" in ui and "radar_lead_speed(sm['radarState'], scale)" in ui


def test_never_used_for_control():
  """Only the screen readout and card's publishing touch it; planner, controls and radard do not."""
  for path in ("selfdrive/controls", "sunnypilot/selfdrive/controls"):
    for f in (OPENPILOT / path).rglob("*.py"):
      src = f.read_text()
      assert "forkDashScale" not in src and "dash_speed" not in src, f
  for f in FORK.glob("*.py"):
    if f.name not in ("dash_speed.py", "radar_gap.py"):
      assert "forkDashScale" not in f.read_text() and "dash_speed" not in f.read_text(), f
