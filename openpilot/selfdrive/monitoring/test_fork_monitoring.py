from openpilot.common.realtime import DT_DMON
from openpilot.selfdrive.monitoring.policy import AlertLevel, DriverMonitoring, FORK_VISION_ALERT_TIMEOUTS, MonitoringPolicy
from openpilot.selfdrive.monitoring.test_monitoring import msg_DISTRACTED, msg_NO_FACE_DETECTED


ALERT_1, ALERT_2, ALERT_3 = FORK_VISION_ALERT_TIMEOUTS
RUN_SECONDS = ALERT_3 + 10.  # long enough to reach the red alert


def _first_alert_times(msg, seconds=RUN_SECONDS, touch_at=None):
  DM = DriverMonitoring(fork_staged=True)
  first = {}
  for i in range(int(seconds / DT_DMON)):
    DM._update_states(msg, [0, 0, 0], 20, True, False)
    touch = touch_at is not None and abs(i * DT_DMON - touch_at) < DT_DMON / 2
    DM._update_events(touch, True, False, False)
    first.setdefault(DM.alert_level, i * DT_DMON)
  return first, DM


class TestForkStagedMonitoring:
  def test_distracted_timers(self):
    first, _ = _first_alert_times(msg_DISTRACTED)
    for lvl, t in zip((AlertLevel.one, AlertLevel.two, AlertLevel.three), FORK_VISION_ALERT_TIMEOUTS, strict=True):
      assert abs(first[lvl] - t) < 0.5

  def test_no_face_counts_to_red_without_wheeltouch(self):
    first, DM = _first_alert_times(msg_NO_FACE_DETECTED)
    assert DM.active_policy == MonitoringPolicy.vision
    assert abs(first[AlertLevel.three] - FORK_VISION_ALERT_TIMEOUTS[2]) < 0.5

  def test_steering_press_clears_before_red(self):
    # press between the first and second alert; without it the red alert would come within the run
    touch = (ALERT_1 + ALERT_2) / 2
    first, _ = _first_alert_times(msg_NO_FACE_DETECTED, touch_at=touch)
    assert first[AlertLevel.one] < touch
    assert AlertLevel.three not in first  # the timer started again from the press
