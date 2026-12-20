"""
Camry fork: distance to the car ahead from the car's own radar only (param ForkRadarDistance).

radarState.leadOne carries `radar` = true only while the lead is a radar track; on the Camry, radard then copies
the track's distance straight from the radar's own message (toyota_tss2_adas LONG_DIST, 1 cm steps, from the
front of the car). A camera-only lead (radar false) has a vision estimate in dRel, so it is never used here.
"""
NO_RADAR = "--"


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
