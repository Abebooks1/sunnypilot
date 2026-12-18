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
  if not lead.status:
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

    upcoming = np.append(model_velocities[model_times < STOP_TIME], np.interp(STOP_TIME, model_times, model_velocities))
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
COAST_LEAD_TIME_MIN, COAST_LEAD_TIME_MAX, COAST_LEAD_TIME_DEFAULT = 2, 15, 6  # s, slider range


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
    if not lead.status or crash_cnt > 0 or v_ego < COAST_MIN_SPEED or lead.aLeadK < COAST_LEAD_BRAKE_LIMIT:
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


class ForkLongitudinal:
  BOOL_KEYS = ("ForkCruiseModes", "ForkRedLightStops", "ForkHumanFollowing", "ForkTrafficCoast", "ForkAdaptiveFollowing")
  INT_KEYS: tuple[str, ...] = ("ForkAccelProfile", "ForkDecelProfile", "ForkCoastLeadTime")

  def __init__(self, fork_params, dt: float = DT_MDL):
    self.fork_params = fork_params
    self.stop_light = StopLightDetector(dt)
    self.traffic_coast = TrafficCoast(dt)
    self.adaptive = AdaptiveFollowing()

  def cruise_min_accel(self, sm, stock_min: float) -> float:
    """Lowest accel the set-speed law may ask for (how hard it slows when the set speed drops)."""
    return cruise_min_accel(int(self.fork_params["ForkDecelProfile"]), get_pitch(sm), stock_min)

  def personality(self, chosen: int, v_ego: float, long_active: bool) -> int:
    """Following personality the planner uses; the screen keeps showing the driver's choice."""
    if not self.fork_params["ForkAdaptiveFollowing"] or not long_active:
      self.adaptive.reset()
      return chosen
    return self.adaptive.personality(chosen, v_ego)

  def coast_lead_time(self) -> float:
    try:
      value = int(self.fork_params["ForkCoastLeadTime"])
    except (KeyError, TypeError, ValueError):
      value = COAST_LEAD_TIME_DEFAULT
    return float(np.clip(value, COAST_LEAD_TIME_MIN, COAST_LEAD_TIME_MAX))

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
    return min(a_target, ramp_off_near_set_speed(max_accel, v_cruise, v_ego))

  def t_follow(self, radar_state, v_ego: float, base_t_follow: float, long_active: bool) -> float | None:
    """Following time for the MPC, or None to keep the personality's default."""
    if not self.fork_params["ForkHumanFollowing"] or not long_active:
      return None
    lead = radar_state.leadOne
    if not lead.status:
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
                      prev_a_target: float = 0.) -> list:
    """The planner's (accel, source, should_stop) candidates for this frame.

    Classic cruise keeps only the set-speed law: the lead car no longer slows or stops the car.
    The MPC still runs every frame, so the forward collision warning keeps sounding.
    Early coasting only touches the lead-following candidate; the set-speed law and red-light stops are left alone.
    """
    if self.classic_active(sm):
      self.stop_light.reset()
      self.traffic_coast.reset()
      return [cruise]
    extra = []
    if t_follow is not None:
      mpc, extra = self.apply_traffic_coast(sm, v_ego, mpc, t_follow, crash_cnt, prev_a_target)
    candidates = [mpc, cruise, *extra]
    if self.use_model_accel(sm, v_ego):
      candidates.append(e2e)
    return candidates
