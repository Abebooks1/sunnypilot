"""
Camry fork: longitudinal additions for the planner.

Smart and classic cruise (param ForkCruiseModes) turn off Autospeed: the driving model's own speed
request (desiredAcceleration, with its curve slowdown and accel boost) is no longer a candidate.
Smart cruise follows the set speed and the lead car. Classic cruise (picked by holding the distance
button, see cruise_modes.py) follows the set speed only; the driver handles the car ahead.

In smart cruise, red-light and stop-sign stops (param ForkRedLightStops) bring back the model's request only while
it is clearly planning to stop or slow sharply and no lead car explains it. The detection is
adapted from FrogPilot's conditional_experimental_mode.py (stop_sign_and_light) and
frogpilot_planner.py (is_lead_relevant); FrogPilot is MIT licensed, copyright (c) 2018 comma.ai.
"""
import math

import numpy as np

from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.common.realtime import DT_MDL
from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import COMFORT_BRAKE, STOP_DISTANCE
from openpilot.selfdrive.modeld.constants import ModelConstants
from openpilot.sunnypilot.fork import comfort, time_settings

# from FrogPilot
STOP_TIME = 8.0                    # s, how far ahead the model's speeds are checked
STOPPING_TIMES = [0.5, 1.5]        # s
SLOWDOWN_PERCENTAGE = 0.70         # model plans to drop below 70% of current speed
SLOWDOWN_RELEASE_PERCENTAGE = 0.75
STOPPING_SPEED = 1.0               # m/s, planned speeds below this count as stopping
CRUISING_SPEED = 5.                # m/s
LEAD_STOP_MARGIN = 4.              # m
MAX_T_FOLLOW = 3.0                 # s
PLANNER_TIME = ModelConstants.T_IDXS[-1]
THRESHOLD = 1 - 1 / math.e         # condition true for about a second
STOP_FILTER_TS = 1.5               # s


def is_lead_relevant(lead, standstill: bool, v_ego: float, model_length: float) -> bool:
  if not lead.present:
    return False
  following_speed = max(v_ego, CRUISING_SPEED)
  lead_speed = lead.vLead + min(lead.aLeadK, 0) * PLANNER_TIME / 2
  return bool(lead.dRel < (0 if standstill else model_length) + STOP_DISTANCE + LEAD_STOP_MARGIN and
              lead.dRel < STOP_DISTANCE + following_speed * MAX_T_FOLLOW + max(following_speed - lead_speed, 0) * PLANNER_TIME)


class StopLightDetector:
  def __init__(self, dt: float = DT_MDL):
    self.filter = FirstOrderFilter(0., STOP_FILTER_TS, dt)
    self.signal = False
    self.detected = False

  def reset(self) -> None:
    self.filter.x = 0.
    self.signal = False
    self.detected = False

  def update(self, model, radar_state, v_ego: float, standstill: bool) -> bool:
    model_times = np.array(model.velocity.t)
    model_velocities = np.array(model.velocity.x)
    if len(model_times) == 0 or len(model_velocities) != len(model_times):
      self.reset()
      return False

    upcoming: np.ndarray = np.append(model_velocities[model_times < STOP_TIME], np.interp(STOP_TIME, model_times, model_velocities))
    slowdown = SLOWDOWN_RELEASE_PERCENTAGE if self.detected else SLOWDOWN_PERCENTAGE
    model_slowing = upcoming.min() <= slowdown * v_ego
    model_stopping = np.interp(STOPPING_TIMES, model_times, model_velocities).max() < STOPPING_SPEED

    model_length = model.position.x[-1] if len(model.position.x) else 0.
    lead_relevant = is_lead_relevant(radar_state.leadOne, standstill, v_ego, model_length)

    self.signal = bool(model_slowing or model_stopping)
    self.filter.update(self.signal and not lead_relevant)
    self.detected = self.filter.x >= THRESHOLD
    return self.detected


# Acceleration profiles (param ForkAccelProfile), tables from FrogPilot's frogpilot_acceleration.py.
ACCEL_PROFILE_STOCK, ACCEL_PROFILE_ECO, ACCEL_PROFILE_NORMAL, ACCEL_PROFILE_SPORT = 0, 1, 2, 3
                         # km/h = 0    18   36   54   72   90  144
A_CRUISE_MAX_BP_CUSTOM =  [0.0,  5., 10., 15., 20., 25., 40.]
A_CRUISE_MAX_VALS_ECO =   [1.4, 1.3, 1.0, 0.7, 0.6, 0.5, 0.4]
A_CRUISE_MAX_VALS_SPORT = [3.0, 2.5, 2.0, 1.5, 1.0, 0.8, 0.6]
# "normal" is openpilot's classic cruise table from before 1.0
A_CRUISE_MAX_BP_NORMAL = [0., 10.0, 25., 40.]
A_CRUISE_MAX_VALS_NORMAL = [1.6, 1.2, 0.8, 0.6]


def get_profile_max_accel(profile: int, v_ego: float) -> float | None:
  if profile == ACCEL_PROFILE_ECO:
    return float(np.interp(v_ego, A_CRUISE_MAX_BP_CUSTOM, A_CRUISE_MAX_VALS_ECO))
  if profile == ACCEL_PROFILE_NORMAL:
    return float(np.interp(v_ego, A_CRUISE_MAX_BP_NORMAL, A_CRUISE_MAX_VALS_NORMAL))
  if profile == ACCEL_PROFILE_SPORT:
    return float(np.interp(v_ego, A_CRUISE_MAX_BP_CUSTOM, A_CRUISE_MAX_VALS_SPORT))
  return None  # stock: no extra cap


def ramp_off_near_set_speed(max_accel: float, v_cruise: float, v_ego: float) -> float:
  # FrogPilot "human acceleration": ease off as the car closes in on the set speed
  return float(min(np.interp(v_cruise - v_ego, [0., 1., 5.], [0., 0.5, max_accel]), max_accel))


# Human-like following (param ForkHumanFollowing), from FrogPilot's frogpilot_following.py
MIN_T_FOLLOW_SLOWER_LEAD = 1.0  # s, fork floor so a slower lead never shrinks the gap below this


def human_t_follow(t_follow: float, lead_distance: float, v_ego: float, v_lead: float) -> float:
  # natural approach to a faster lead: pull away sooner at low speed
  if v_lead > v_ego:
    distance_factor = max(lead_distance - (v_ego * t_follow), 1)
    accelerating_offset = float(np.clip(STOP_DISTANCE - v_ego, 1, distance_factor))
    t_follow /= accelerating_offset

  # natural approach to a slower lead: brake later and more gently while far away
  if v_lead < v_ego:
    distance_factor = max(lead_distance - (v_lead * t_follow), 1)
    braking_offset = float(np.clip(min(v_ego - v_lead, v_lead) - COMFORT_BRAKE, 1, distance_factor))
    if lead_distance >= 100:
      braking_offset += max(lead_distance - (v_ego * t_follow) - STOP_DISTANCE, 0)
    t_follow = max(t_follow / braking_offset, min(t_follow, MIN_T_FOLLOW_SLOWER_LEAD))

  return float(t_follow)


# Braking profiles for the set-speed law (param ForkDecelProfile), after FrogPilot's "Eco" and "Eco+"
# deceleration profiles (frogpilot_acceleration.py). They only change how hard the car slows when the set
# speed drops and nothing is ahead. Cars ahead, red lights and the forced slowdown keep stock braking.
DECEL_PROFILE_STOCK, DECEL_PROFILE_ECO, DECEL_PROFILE_ECO_PLUS = 0, 1, 2
A_CRUISE_MIN_ECO = -0.3            # m/s^2, stock is -0.5
COAST_MIN_DECEL = -0.05            # m/s^2, Eco+ always slows at least this much


def get_coast_accel(pitch: float) -> float:
  """Roughly what the car does with no gas and no brake: drag plus the hill (FrogPilot's estimate)."""
  return float(np.sin(pitch) * -5.65 - 0.3)


def get_pitch(sm) -> float:
  try:
    orientation = sm['carControl'].orientationNED
    return float(orientation[1]) if len(orientation) == 3 else 0.
  except (KeyError, AttributeError, TypeError, IndexError):
    return 0.


def cruise_min_accel(profile: int, pitch: float, stock_min: float) -> float:
  if profile == DECEL_PROFILE_ECO:
    return A_CRUISE_MIN_ECO
  if profile == DECEL_PROFILE_ECO_PLUS:
    return min(max(get_coast_accel(pitch), stock_min), COAST_MIN_DECEL)
  return stock_min


# Early coasting for traffic ahead (params ForkTrafficCoast, ForkCoastLeadTime).
#
# Stock openpilot keeps the gas on until the follow gap is nearly used up, then brakes as if the car ahead
# will hold its speed for good, and brakes again to re-open the gap after a cut-in. A driver lifts off early,
# lets the car roll, then brakes gently and evenly. Here, once the normal follow gap is less than
# ForkCoastLeadTime seconds away at the current closing speed:
#   * no more gas: the plan is capped at the car's coasting deceleration,
#   * when rolling alone is not enough, it brakes at the steady rate that matches speeds at a 0.8 s gap
#     (plus 15 % margin) instead of the MPC's late, harder stop,
#   * after a cut-in (car ahead too close but not slower), it rolls with no gas and no braking until the gap
#     is back to normal or the car ahead has pulled away, then the stock follower takes over again.
# Ideas from dragonpilot's adaptive coasting mode (acm.py) and StarPilot's lead approach buffer, written new.
#
# Stock braking always takes over, with nothing changed, whenever any of these is true:
COAST_MIN_SPEED = 20 * 0.27778     # m/s, below 20 km/h
COAST_MIN_LEAD_SPEED = 1.0         # m/s, car ahead stopped or nearly
COAST_LEAD_BRAKE_LIMIT = -1.0      # m/s^2, car ahead braking harder than this
COAST_MIN_TTC = 4.0                # s, time to collision at the current closing speed
COAST_MAX_PLANNED_DECEL = 1.0      # m/s^2, gentle braking would need more than this
COAST_CLOSE_HEADWAY = 0.8          # s, planned closest gap while still closing
COAST_MIN_GAP = 3.0                # m, plus COAST_MIN_HEADWAY * speed: hard floor on the gap
COAST_MIN_HEADWAY = 0.6            # s
COAST_BRAKE_MARGIN = 1.15
COAST_CLOSING_DEADBAND = 0.3       # m/s
COAST_LEAD_PULLING_AWAY = 1.0      # m/s, car ahead this much faster: stock resumes
COAST_LEAD_ACCEL_HORIZON = 2.0     # s, how far ahead the lead's braking is projected
COAST_ENTRY_JERK = 1.0             # m/s^3, how quickly the gas comes off (braking is never slowed)
# slider range COAST_LEAD_TIME_MIN/MAX/DEFAULT (0.1 to 10 s in 0.1 s steps, default 6) lives in time_settings.py


class TrafficCoast:
  """Works out how the lead-following plan should change for early coasting, or that stock should run."""
  def __init__(self, dt: float = DT_MDL):
    self.dt = dt
    self.active = False
    self.phase = ""

  def reset(self) -> None:
    self.active = False
    self.phase = ""

  def update(self, lead, v_ego: float, t_follow: float, lead_time: float, pitch: float, crash_cnt: float,
             prev_a_target: float) -> tuple[float, float] | None:
    """Returns (floor for the lead-following accel, cap for the whole plan), or None to leave stock alone."""
    self.reset()
    if not lead.present or crash_cnt > 0 or v_ego < COAST_MIN_SPEED or lead.aLeadK < COAST_LEAD_BRAKE_LIMIT:
      return None
    v_lead = max(lead.vLead + min(lead.aLeadK, 0.) * COAST_LEAD_ACCEL_HORIZON, 0.)
    if v_lead < COAST_MIN_LEAD_SPEED:
      return None

    d_rel = lead.dRel
    closing = v_ego - v_lead
    d_floor = COAST_MIN_GAP + COAST_MIN_HEADWAY * v_ego
    d_close = STOP_DISTANCE + COAST_CLOSE_HEADWAY * v_lead
    d_follow = STOP_DISTANCE + t_follow * v_lead
    if d_rel <= d_floor:
      return None

    coast = min(get_coast_accel(pitch), 0.)
    if closing > COAST_CLOSING_DEADBAND:
      if d_rel / closing < COAST_MIN_TTC:
        return None
      if d_rel > d_follow and (d_rel - d_follow) / closing > lead_time:
        return None  # still far: the slider decides when coasting starts
      d_aim = d_close if d_rel > d_close else d_floor
      a_req = closing ** 2 / (2 * (d_rel - d_aim))
      if a_req > COAST_MAX_PLANNED_DECEL:
        return None
      brake = -COAST_BRAKE_MARGIN * a_req
      cap = min(coast, brake)
      self.phase = "coast" if brake >= coast else "brake"
      floor = cap
    else:
      # same speed or pulling away
      if d_rel >= d_follow or v_lead > v_ego + COAST_LEAD_PULLING_AWAY:
        return None
      cap = floor = coast
      self.phase = "cut-in"

    # take the gas off smoothly; braking requests are never delayed
    cap = max(cap, prev_a_target - COAST_ENTRY_JERK * self.dt) if prev_a_target > cap else cap
    self.active = True
    return floor, cap


# Adaptive following (param ForkAdaptiveFollowing): closer gap in slow city traffic, the driver's own gap
# on open roads. Idea from dragonpilot's adaptive personality mode (apm.py), written new.
ADAPTIVE_CITY_SPEED = 60 * 0.27778     # m/s, switch to the close gap below this
ADAPTIVE_OPEN_SPEED = 70 * 0.27778     # m/s, back to the driver's choice above this
PERSONALITY_AGGRESSIVE = 0             # log.LongitudinalPersonality.aggressive


class AdaptiveFollowing:
  def __init__(self):
    self.city = False

  def reset(self) -> None:
    self.city = False

  def personality(self, chosen: int, v_ego: float) -> int:
    if self.city:
      self.city = v_ego < ADAPTIVE_OPEN_SPEED
    else:
      self.city = v_ego < ADAPTIVE_CITY_SPEED
    return PERSONALITY_AGGRESSIVE if self.city else chosen


# Coasting when the road is clear (param ForkNoLeadCoast). Idea from dragonpilot's adaptive coasting mode
# (acm.py): with no car close ahead, mild braking near the set speed is dropped so the car rolls instead.
# Written new, and narrower: only the set-speed law is changed. The lead follower, early coasting, red-light
# stops and the collision warning keep their own braking, and the planner still takes the lowest request.
# While active, the set-speed law asks for at least what the car does with no pedals (drag and the hill),
# so the car rolls on, a little faster on a downhill, up to NO_LEAD_COAST_OVERSPEED over the set speed.
# Over that, the normal braking profile brings it back.
NO_LEAD_COAST_MIN_SPEED = 30 * 0.27778      # m/s, off below 30 km/h
NO_LEAD_COAST_OVERSPEED = 5 * 0.27778       # m/s, most it may run over the set speed
NO_LEAD_COAST_RAMP = 2 * 0.27778            # m/s, coasting fades out over the last 2 km/h of that
NO_LEAD_COAST_ARM_OVER = 1 * 0.27778        # m/s, starts only when within 1 km/h over the set speed
NO_LEAD_COAST_MAX_ACCEL = 0.3               # m/s^2, cap on the roll-on estimate for steep downhills
NO_LEAD_COAST_RISE_JERK = 0.5               # m/s^3, how quickly the braking eases off (braking is never delayed)
NO_LEAD_HEADWAY = 3.0                       # s, a car within this gap counts as close (dragonpilot uses 3 s)
NO_LEAD_MIN_DIST = 25.                      # m, and always within this distance
NO_LEAD_MAX_TTC = 8.0                       # s, a car we are closing on within this time counts as close
NO_LEAD_STOPPED_SPEED = 1.0                 # m/s, any car ahead this slow or stopped turns it off
NO_LEAD_COOLDOWN = 1.0                      # s, stays off this long after the last close car or hazard


class NoLeadCoast:
  def __init__(self, dt: float = DT_MDL):
    self.dt = dt
    self.reset()

  def reset(self) -> None:
    self.armed = False
    self.active = False
    self.cooldown = 0.
    self.v_cruise_prev: float | None = None
    self.prev_out: float | None = None

  @staticmethod
  def hazard(lead, v_ego: float) -> bool:
    if not lead.present:
      return False
    if lead.vLead < NO_LEAD_STOPPED_SPEED:
      return True
    if lead.dRel < max(NO_LEAD_HEADWAY * v_ego, NO_LEAD_MIN_DIST):
      return True
    closing = v_ego - lead.vLead
    return bool(closing > 0. and lead.dRel / closing < NO_LEAD_MAX_TTC)

  def update(self, a_cruise: float, v_ego: float, v_cruise: float, pitch: float, blocked: bool) -> float:
    """Returns the set-speed law's accel, raised to a coast when the road is clear."""
    set_speed_lowered = self.v_cruise_prev is not None and v_cruise < self.v_cruise_prev - 0.01
    self.v_cruise_prev = v_cruise
    over = v_ego - v_cruise

    if blocked:
      self.cooldown = NO_LEAD_COOLDOWN
    else:
      self.cooldown = max(self.cooldown - self.dt, 0.)

    if blocked or self.cooldown > 0. or set_speed_lowered or v_ego < NO_LEAD_COAST_MIN_SPEED or over > NO_LEAD_COAST_OVERSPEED:
      self.armed = False
    elif over <= NO_LEAD_COAST_ARM_OVER:
      self.armed = True

    out = a_cruise
    if self.armed:
      coast = min(get_coast_accel(pitch), NO_LEAD_COAST_MAX_ACCEL)
      weight = float(np.interp(over, [NO_LEAD_COAST_OVERSPEED - NO_LEAD_COAST_RAMP, NO_LEAD_COAST_OVERSPEED], [1., 0.]))
      out = a_cruise + weight * max(coast - a_cruise, 0.)
      prev = a_cruise if self.prev_out is None else self.prev_out
      if out > prev:
        out = min(out, prev + NO_LEAD_COAST_RISE_JERK * self.dt)
      out = max(out, a_cruise)
    self.active = out > a_cruise
    self.prev_out = out
    return float(out)


CLASSIC_GUARD_STOPPED_SPEED = 1.0   # m/s, a car ahead slower than this counts as stopped
CLASSIC_GUARD_MIN_DIST = 30.        # m, a stopped car this close (or within CLASSIC_GUARD_HEADWAY) brings the guard on
CLASSIC_GUARD_HEADWAY = 4.          # s at the current speed
CLASSIC_GUARD_TTC = 2.0             # s to impact at the current closing speed
CLASSIC_GUARD_HOLD = 1.0            # s the guard stays on after the last reason went away


class ClassicGuard:
  """Classic cruise ignores the car ahead, at any speed. This keeps the normal following law (the MPC) in the
  planner's min() while a car is stopped close ahead, a collision is less than CLASSIC_GUARD_TTC away, or the MPC
  itself sees a crash coming, so classic cruise never pulls away from a stop into a stopped car or drives into one.
  Slower moving traffic is still the driver's to handle."""
  def __init__(self, dt: float = DT_MDL):
    self.dt = dt
    self.hold = 0.

  @property
  def active(self) -> bool:
    return self.hold > 0.

  def reset(self) -> None:
    self.hold = 0.

  @staticmethod
  def reason(lead, v_ego: float, crash_cnt: float) -> bool:
    if crash_cnt > 0:
      return True
    if not lead.present:
      return False
    if lead.vLead < CLASSIC_GUARD_STOPPED_SPEED and lead.dRel < max(CLASSIC_GUARD_MIN_DIST, v_ego * CLASSIC_GUARD_HEADWAY):
      return True
    closing = -lead.vRel
    return closing > 0.5 and lead.dRel / closing < CLASSIC_GUARD_TTC

  def update(self, lead_one, lead_two, v_ego: float, crash_cnt: float) -> bool:
    if self.reason(lead_one, v_ego, crash_cnt) or self.reason(lead_two, v_ego, 0.):
      self.hold = CLASSIC_GUARD_HOLD
    else:
      self.hold = max(self.hold - self.dt, 0.)
    return self.active


# Comfort band (fork/comfort.py; params ForkComfortLevel, ForkComfortLearn, ForkComfortReset). Above about 15 km/h
# with the slider not on auto:
#   * the MPC is given the following time that puts the comfort level at the band's safe edge for the speeds of this
#     moment, so it eases off or brakes as the level tightens toward the edge (earlier when closing fast or when the
#     car ahead brakes), and harder the further past the edge,
#   * at the safe edge and inside the band the lead-following law asks for no more than holding the current speed,
#   * past the relaxed edge it may close in again, gently at first and more the further past.
# Time to collision under the TTC slider (ForkComfortTtc, default 4 s), the car ahead braking hard, or a cut-in far past the safe edge also bring in the normal
# (distance button) following time when that is firmer, and the forward collision warning works as always. Below
# 12 km/h it is the normal following, blended in over 12 to 18 km/h. Early coasting, human-like and adaptive following
# step aside while the band is in use: the relaxed edge is where the gas comes off.
COMFORT_BLEND = (12 * 0.27778, 18 * 0.27778)  # m/s: normal following below, the band above
COMFORT_LEAD_BRAKE = -1.0                     # m/s^2
COMFORT_CUT_IN = 0.5                          # m/s^2 past the safe edge counts as a cut-in
COMFORT_T_MIN, COMFORT_T_MAX = -0.2, 6.0      # s, range of the following time given to the MPC (below 0 cancels
                                              # part of its 6 m stop distance, for level 9's 0.15 s gap)
COMFORT_RELAX_RATE = 0.3                      # s per s, how quickly the following time may shorten (it lengthens at once)
COMFORT_ACCEL_PAST = [0., 0.15, 0.5]          # share past the relaxed edge (1 - level / relaxed) ...
COMFORT_ACCEL_CAP = [0., 0.4, 2.0]            # ... lead-following accel allowed (m/s^2)
COMFORT_CAP_FADE = 2.0                        # m/s^2 added to the cap below the blend (no cap in effect)
MPC_COMFORT_BRAKE = COMFORT_BRAKE             # the MPC's own assumption for a stopping car ahead
LEARNED_PARAM = "ForkComfortLearned"          # what learning found (JSON, comfort.Learned)


def t_follow_for_level(safe: float, v_ego: float, v_lead: float, a_lead: float) -> float:
  """The MPC following time whose desired distance is where the comfort level reaches `safe` at these speeds."""
  v_ego, v_lead = max(v_ego, 0.1), max(v_lead, 0.)
  lead_brake = max(comfort.LEAD_FIRM_BRAKE, -a_lead)
  # comfort: v^2 / (2 room) = safe, room = d + vl^2 / (2 b) - v r - m
  d_safe = v_ego ** 2 / (2 * safe) - v_lead ** 2 / (2 * lead_brake) + v_ego * comfort.REACTION + comfort.MARGIN
  d_safe = max(d_safe, comfort.MIN_GAP_S * v_ego)
  # MPC: desired distance = v^2 / (2 c) + t v + STOP_DISTANCE - vl^2 / (2 c)
  t = (d_safe - STOP_DISTANCE - (v_ego ** 2 - v_lead ** 2) / (2 * MPC_COMFORT_BRAKE)) / v_ego
  return float(np.clip(t, COMFORT_T_MIN, COMFORT_T_MAX))


class ComfortBand:
  """The MPC's following time for the comfort band, and the cap on the lead-following candidate."""
  def __init__(self, dt: float = DT_MDL):
    self.dt = dt
    self.reset()

  def reset(self) -> None:
    self.active = False
    self.hazard = False
    self.t_prev: float | None = None
    self.edges: tuple[float, float] | None = None
    self.level: float | None = None
    self.weight = 0.

  @staticmethod
  def blend_weight(v_ego: float) -> float:
    return float(np.interp(v_ego, COMFORT_BLEND, [0., 1.]))

  def t_follow(self, radar_state, v_ego: float, personality_t: float, edges: tuple[float, float],
               ttc_limit: float = comfort.TTC_DEFAULT) -> float:
    edges = comfort.edges_at(edges, v_ego)
    self.edges = edges
    self.weight = self.blend_weight(v_ego)
    self.active = self.weight > 0.
    lead = radar_state.leadOne
    self.level = comfort.comfort_level(radar_state, v_ego)
    if not lead.present:
      self.hazard = False
      self.t_prev = None
      return personality_t
    _relaxed, safe = edges
    t = t_follow_for_level(safe, v_ego, float(lead.vLead), float(lead.aLeadK))
    closing = v_ego - lead.vLead
    ttc = lead.dRel / closing if closing > 0.1 else math.inf
    self.hazard = (ttc < ttc_limit or lead.aLeadK < COMFORT_LEAD_BRAKE or
                   (self.level is not None and self.level > safe + COMFORT_CUT_IN))
    if self.hazard:
      t = max(t, personality_t)
    if self.t_prev is not None and t < self.t_prev:
      t = max(t, self.t_prev - COMFORT_RELAX_RATE * self.dt)  # firmer at once, back gently
    self.t_prev = t
    return float(personality_t + self.weight * (t - personality_t))

  def accel_cap(self) -> float | None:
    """Most the lead-following candidate may ask for, or None for no cap."""
    if not self.active or self.edges is None or self.level is None or self.t_prev is None:
      return None
    relaxed, _safe = self.edges
    past = max(1. - self.level / relaxed, 0.) if relaxed > 0. else 0.
    cap = float(np.interp(past, COMFORT_ACCEL_PAST, COMFORT_ACCEL_CAP))
    return cap + (1. - self.weight) * COMFORT_CAP_FADE


class ForkLongitudinal:
  BOOL_KEYS = ("ForkCruiseModes", "ForkRedLightStops", "ForkHumanFollowing", "ForkTrafficCoast", "ForkAdaptiveFollowing",
               "ForkNoLeadCoast", "ForkComfortLearn")
  INT_KEYS: tuple[str, ...] = ("ForkAccelProfile", "ForkDecelProfile", "ForkComfortLevel", "ForkComfortReset")
  FLOAT_KEYS: tuple[str, ...] = ("ForkCoastLeadTime", "ForkComfortTtc")

  def __init__(self, fork_params, dt: float = DT_MDL):
    self.fork_params = fork_params
    self.stop_light = StopLightDetector(dt)
    self.traffic_coast = TrafficCoast(dt)
    self.adaptive = AdaptiveFollowing()
    self.no_lead_coast = NoLeadCoast(dt)
    self.classic_guard = ClassicGuard(dt)
    self.comfort_band = ComfortBand(dt)
    self.dt = dt
    store = getattr(fork_params, "params", None)   # the real Params behind ForkParams; tests pass a plain dict
    self._store = store
    learned = None
    if store is not None:
      try:
        learned = comfort.Learned.from_json(store.get(LEARNED_PARAM))
      except Exception:
        learned = None
    self.learner = comfort.ComfortLearner(learned)
    self._save_clock = 0.

  def _flag(self, key: str) -> bool:
    try:
      return bool(self.fork_params[key])
    except (KeyError, TypeError):
      return False

  def cruise_min_accel(self, sm, stock_min: float) -> float:
    """Lowest accel the set-speed law may ask for (how hard it slows when the set speed drops)."""
    return cruise_min_accel(int(self.fork_params["ForkDecelProfile"]), get_pitch(sm), stock_min)

  def personality(self, chosen: int, v_ego: float, long_active: bool) -> int:
    """Following personality the planner uses; the screen keeps showing the driver's choice.
    With the comfort band on (ForkComfortLevel not auto), adaptive following steps aside."""
    if not self.fork_params["ForkAdaptiveFollowing"] or not long_active or self.comfort_on():
      self.adaptive.reset()
      return chosen
    return self.adaptive.personality(chosen, v_ego)

  def coast_lead_time(self) -> float:
    try:
      value = self.fork_params["ForkCoastLeadTime"]
    except (KeyError, TypeError):
      value = None
    return time_settings.coast_lead_time(value)

  def _int(self, key: str, default: int) -> int:
    try:
      value = self.fork_params[key]
      return default if value is None else int(value)
    except (KeyError, TypeError, ValueError):
      return default

  def comfort_level_setting(self) -> int:
    return comfort.level_value(self._int("ForkComfortLevel", comfort.LEVEL_DEFAULT))

  def comfort_on(self) -> bool:
    return self.comfort_level_setting() != comfort.LEVEL_AUTO

  def comfort_edges(self) -> tuple[float, float] | None:
    return comfort.band_edges(self.comfort_level_setting(), self.learner.learned)

  def mpc_t_follow(self, radar_state, v_ego: float, personality_t: float, long_active: bool) -> float:
    """Following time for the MPC: the comfort band's when the slider isn't on auto, otherwise the personality's,
    shaped by human-like following."""
    edges = self.comfort_edges()
    if edges is None or not long_active:
      self.comfort_band.reset()
      human = self.t_follow(radar_state, v_ego, personality_t, long_active)
      return personality_t if human is None else human
    try:
      ttc_limit = comfort.ttc_value(self.fork_params["ForkComfortTtc"])
    except (KeyError, TypeError):
      ttc_limit = comfort.TTC_DEFAULT
    return self.comfort_band.t_follow(radar_state, v_ego, personality_t, edges, ttc_limit)

  def apply_comfort_band(self, mpc):
    """Caps the lead-following candidate at and inside the band (no gas until past the relaxed edge)."""
    cap = self.comfort_band.accel_cap()
    if cap is None:
      return mpc
    a_mpc, source, should_stop = mpc
    return min(a_mpc, cap), source, should_stop

  def comfort_learn(self, sm, v_ego: float) -> None:
    """Learning from the driver (ForkComfortLearn), every planner frame; also acts on a reset and saves now and then."""
    self.learner.check_reset(self._int("ForkComfortReset", 0))
    if self._flag("ForkComfortLearn"):
      try:
        radar, cs = sm['radarState'], sm['carState']
        engaged = bool(sm['selfdriveState'].enabled)
        lead = radar.leadOne
        level = comfort.comfort_level(radar, v_ego)
        gap_s = lead.dRel / v_ego if lead.present and v_ego > 1. else None
        # classic ignores the car ahead, so a press there says nothing about the band
        classic = self._flag("ForkCruiseModes") and self.classic_active(sm)
        band_driving = self.comfort_band.active and lead.present and not classic
        self.learner.update(self.dt, level=level, v_ego=v_ego, a_ego=float(cs.aEgo), gap_s=gap_s, engaged=engaged,
                            band_driving=band_driving, gas=bool(cs.gasPressed), brake=bool(cs.brakePressed))
      except (KeyError, AttributeError, TypeError, ValueError):
        pass
    self._save_clock += self.dt
    if self.learner.dirty and (self._save_clock >= comfort.SAVE_PERIOD or self.learner.learned.samples == 0):
      self.save_learned()

  def save_learned(self) -> None:
    self._save_clock = 0.
    if self._store is None:
      self.learner.dirty = False
      return
    try:
      self._store.put(LEARNED_PARAM, self.learner.learned.to_json())
      self.learner.dirty = False
    except Exception:
      pass

  def apply_traffic_coast(self, sm, v_ego: float, mpc, t_follow: float, crash_cnt: float, prev_a_target: float):
    """Changes the lead-following candidate for early coasting and returns (mpc, extra candidates)."""
    if not self.fork_params["ForkTrafficCoast"]:
      self.traffic_coast.reset()
      return mpc, []
    try:
      lead = sm['radarState'].leadOne
    except (KeyError, AttributeError):
      self.traffic_coast.reset()
      return mpc, []
    result = self.traffic_coast.update(lead, v_ego, t_follow, self.coast_lead_time(), get_pitch(sm), crash_cnt, prev_a_target)
    if result is None:
      return mpc, []
    floor, cap = result
    a_mpc, source, should_stop = mpc
    return (max(a_mpc, floor), source, should_stop), [(cap, source, False)]

  def apply_no_lead_coast(self, sm, v_ego: float, cruise, v_cruise: float | None, crash_cnt: float, long_active: bool):
    """Lets the set-speed law roll instead of braking gently when no car is close. Returns the cruise candidate."""
    if not self._flag("ForkNoLeadCoast") or not long_active or v_cruise is None:
      self.no_lead_coast.reset()
      return cruise
    a_cruise, source, should_stop = cruise
    try:
      lead_one, lead_two = sm['radarState'].leadOne, sm['radarState'].leadTwo
      force_decel = bool(sm['controlsState'].forceDecel)
    except (KeyError, AttributeError):
      self.no_lead_coast.reset()
      return cruise
    blocked = (force_decel or crash_cnt > 0 or should_stop or self.traffic_coast.active or
               self.stop_light.signal or self.stop_light.detected or
               NoLeadCoast.hazard(lead_one, v_ego) or NoLeadCoast.hazard(lead_two, v_ego))
    return self.no_lead_coast.update(a_cruise, v_ego, v_cruise, get_pitch(sm), blocked), source, should_stop

  @property
  def cruise_modes(self) -> bool:
    return bool(self.fork_params["ForkCruiseModes"])

  def classic_active(self, sm) -> bool:
    """Classic (constant-speed) cruise, as chosen with the distance button and published by selfdrived."""
    if not self.cruise_modes:
      return False
    try:
      return bool(sm['selfdriveStateSP'].forkClassicCruise)
    except (KeyError, AttributeError):
      return False

  def limit_accel(self, a_target: float, v_ego: float, v_cruise: float) -> float:
    """Cap positive acceleration to the chosen profile. Braking is never limited."""
    max_accel = get_profile_max_accel(int(self.fork_params["ForkAccelProfile"]), v_ego)
    if max_accel is None or a_target <= 0.:
      return a_target
    limit = ramp_off_near_set_speed(max_accel, v_cruise, v_ego)
    if self.no_lead_coast.active and self.no_lead_coast.prev_out is not None:
      # coasting on a clear road: the profile's ease-off at the set speed would ask for 0 and hold the speed on a
      # downhill with the brakes, so let the roll-on request (already capped at NO_LEAD_COAST_MAX_ACCEL) through
      limit = max(limit, self.no_lead_coast.prev_out)
    return min(a_target, limit)

  def t_follow(self, radar_state, v_ego: float, base_t_follow: float, long_active: bool) -> float | None:
    """Following time for the MPC, or None to keep the personality's default."""
    if not self.fork_params["ForkHumanFollowing"] or not long_active:
      return None
    lead = radar_state.leadOne
    if not lead.present:
      return None
    return human_t_follow(base_t_follow, lead.dRel, v_ego, lead.vLead)

  def use_model_accel(self, sm, v_ego: float) -> bool:
    """Whether the model's own speed request (Autospeed) may take part in the planner's min()."""
    if not self.cruise_modes:
      self.stop_light.reset()
      return True
    if self.classic_active(sm) or not self.fork_params["ForkRedLightStops"]:
      self.stop_light.reset()
      return False
    return self.stop_light.update(sm['modelV2'], sm['radarState'], v_ego, sm['carState'].standstill)

  def plan_candidates(self, sm, v_ego: float, mpc, cruise, e2e, *, t_follow: float | None = None, crash_cnt: float = 0.,
                      prev_a_target: float = 0., v_cruise: float | None = None, long_active: bool = False) -> list:
    """The planner's (accel, source, should_stop) candidates for this frame.

    Classic cruise keeps only the set-speed law: the lead car no longer slows or stops the car, except that the
    normal following law joins in while ClassicGuard sees a stopped car close ahead or a collision coming.
    The MPC still runs every frame, so the forward collision warning keeps sounding.
    Early coasting only touches the lead-following candidate; red-light stops are left alone.
    Coasting on a clear road only touches the set-speed law, and only while no car is close.
    """
    if self.classic_active(sm):
      self.stop_light.reset()
      self.traffic_coast.reset()
      candidates = [self.apply_no_lead_coast(sm, v_ego, cruise, v_cruise, crash_cnt, long_active)]
      radar = sm['radarState']
      if self.classic_guard.update(radar.leadOne, radar.leadTwo, v_ego, crash_cnt):
        candidates.append(mpc)
      return candidates
    self.classic_guard.reset()
    extra = []
    if self.comfort_band.active:
      # the band's relaxed edge decides when the gas comes off, so early coasting steps aside
      self.traffic_coast.reset()
      mpc = self.apply_comfort_band(mpc)
    elif t_follow is not None:
      mpc, extra = self.apply_traffic_coast(sm, v_ego, mpc, t_follow, crash_cnt, prev_a_target)
    use_model = self.use_model_accel(sm, v_ego)
    candidates = [mpc, self.apply_no_lead_coast(sm, v_ego, cruise, v_cruise, crash_cnt, long_active), *extra]
    if use_model:
      candidates.append(e2e)
    return candidates
