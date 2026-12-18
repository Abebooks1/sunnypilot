from openpilot.sunnypilot.fork.nudge_alerts import NudgeAlerts, CHIME, DRIFTING, WINDOW, WARNING_COOLDOWN


def _nudge(a, t, length=2.0, dt=0.5):
  """One nudge starting at t; returns what was raised during it."""
  out = []
  steps = int(length / dt)
  for i in range(steps):
    out.append(a.update(True, True, t + i * dt))
  out.append(a.update(True, False, t + length))
  return [o for o in out if o]


class TestNudgeAlerts:
  def test_chime_once_per_nudge(self):
    assert _nudge(NudgeAlerts(), 0.) == [CHIME]

  def test_third_nudge_in_a_minute_warns(self):
    a = NudgeAlerts()
    assert _nudge(a, 0.) == [CHIME]
    assert _nudge(a, 20.) == [CHIME]
    assert _nudge(a, 40.) == [DRIFTING]

  def test_spread_out_nudges_only_chime(self):
    a = NudgeAlerts()
    for t in (0., WINDOW / 2 + 1, WINDOW + 2, WINDOW * 1.5 + 3):
      assert _nudge(a, t) == [CHIME]

  def test_warning_cooldown(self):
    a = NudgeAlerts()
    for t in (0., 5., 10.):
      _nudge(a, t)
    # three more right away: inside the cooldown, so only chimes
    assert [_nudge(a, t) for t in (15., 20., 25.)] == [[CHIME]] * 3
    # still drifting once the cooldown is over: warns again
    assert _nudge(a, 10. + WARNING_COOLDOWN) == [DRIFTING]

  def test_nothing_outside_nudge_mode(self):
    a = NudgeAlerts()
    assert a.update(False, True, 0.) is None
    assert a.update(False, True, 1.) is None
    # steering already on when nudge mode begins counts as a nudge start
    assert a.update(True, True, 2.) == CHIME
