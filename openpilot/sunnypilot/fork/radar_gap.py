"""
Camry fork: distance to the car ahead from the car's own radar only (param ForkRadarDistance).

radarState.leadOne carries `radar` = true only while the lead is a radar track; on the Camry, radard then copies
the track's distance straight from the radar's own message (toyota_tss2_adas LONG_DIST, 1 cm steps, from the
front of the car). A camera-only lead (radar false) has a vision estimate in dRel, so it is never used here.
"""
NO_RADAR = "--"
MS_TO_KPH = 3.6
MS_TO_MPH = 2.2369363

# left column slot for the car-ahead speed (ForkLeadSpeed), below the time gap (or the following distance bars), above
# the steering wheel (starts y 178)
LEAD_CAPTION_Y = 134
LEAD_VALUE_Y = 150

# left column slot for the time gap (ForkTimeGap), in place of the following distance bars, below the driver icon
# (ends y 62) and above the car-ahead speed
TIME_GAP_CAPTION_Y = 78
TIME_GAP_VALUE_Y = 94
TIME_GAP_MIN_SPEED = 1.0   # m/s; slower than this (stopped or creeping) a gap in seconds means nothing, so it reads --
TIME_GAP_MAX = 9.9         # s; longer gaps read ">10 s"

# With the time gap off, the stock following distance indicator (car + 3 bars, mici long_indicator.py) shows. While the
# car-ahead speed shows too, the bars are drawn smaller and higher so both fit between the driver icon and its caption.
# Icon centre y: car, bar 1, bar 2, bar 3, then the speed dial shown without openpilot longitudinal.
BARS_COMPACT_SCALE = 0.8
BARS_COMPACT_Y = (80, 100, 111, 123)
BARS_COMPACT_DIAL_Y = 97


def radar_gap(radar_state) -> float | None:
  """Metres to the car ahead from the radar, or None when there is no radar-measured lead."""
  lead = radar_state.leadOne
  if not (lead.present and lead.radar):
    return None
  d = float(lead.dRel)
  return d if d >= 0. else None


def format_gap(d: float | None) -> str:
  if d is None:
    return NO_RADAR
  return f"{d:.1f} m"


def radar_lead_speed(radar_state, scale: float = 1.0) -> float | None:
  """m/s of the car ahead from the radar track (radard: the radar's own relative speed plus ours), or None.

  radard's vLead is a true road speed, like openpilot's vEgo. scale (sunnypilot/fork/dash_speed.display_scale) puts it
  on the dash's scale, which reads higher than true speed, so a car we follow at a steady gap shows the same figure as
  our own dash. Display only."""
  lead = radar_state.leadOne
  if not (lead.present and lead.radar):
    return None
  return max(float(lead.vLead), 0.) * scale


def format_lead_speed(v: float | None, metric: bool) -> str:
  if v is None:
    return NO_RADAR
  return f"{round(v * (MS_TO_KPH if metric else MS_TO_MPH))}"


def radar_time_gap(radar_state, v_ego: float) -> float | None:
  """Seconds to the car ahead at our speed: radar distance / own speed. None with no radar lead (never a camera
  estimate) or when we're nearly stopped."""
  d = radar_gap(radar_state)
  if d is None or v_ego < TIME_GAP_MIN_SPEED:
    return None
  return d / v_ego


def format_time_gap(t: float | None) -> str:
  if t is None:
    return NO_RADAR
  if t > TIME_GAP_MAX:
    return ">10 s"
  return f"{t:.1f} s"
