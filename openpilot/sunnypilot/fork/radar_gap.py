"""
Camry fork: distance to the car ahead from the car's own radar only (param ForkRadarDistance).

radarState.leadOne carries `radar` = true only while the lead is a radar track; on the Camry, radard then copies
the track's distance straight from the radar's own message (toyota_tss2_adas LONG_DIST, 1 cm steps, from the
front of the car). A camera-only lead (radar false) has a vision estimate in dRel, so it is never used here.
"""
NO_RADAR = "--"
MS_TO_KPH = 3.6
MS_TO_MPH = 2.2369363

# left column slot for the car-ahead speed (ForkLeadSpeed), below the following distance bars, above the steering wheel
# (starts y 178)
LEAD_CAPTION_Y = 134
LEAD_VALUE_Y = 150

# While the car-ahead speed shows, the stock following distance indicator (car + 3 bars, mici long_indicator.py) is drawn
# smaller and higher so both fit between the driver icon (ends y 62) and the car-ahead speed caption.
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


def radar_lead_speed(radar_state) -> float | None:
  """m/s of the car ahead from the radar track (radard: the radar's own relative speed plus ours), or None."""
  lead = radar_state.leadOne
  if not (lead.present and lead.radar):
    return None
  return max(float(lead.vLead), 0.)


def format_lead_speed(v: float | None, metric: bool) -> str:
  if v is None:
    return NO_RADAR
  return f"{round(v * (MS_TO_KPH if metric else MS_TO_MPH))}"
