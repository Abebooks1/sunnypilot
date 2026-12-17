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


class ForkLongitudinal:
  BOOL_KEYS = ("ForkCruiseModes", "ForkRedLightStops", "ForkHumanFollowing")
  INT_KEYS: tuple[str, ...] = ("ForkAccelProfile",)

  def __init__(self, fork_params, dt: float = DT_MDL):
    self.fork_params = fork_params
    self.stop_light = StopLightDetector(dt)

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

  def plan_candidates(self, sm, v_ego: float, mpc, cruise, e2e) -> list:
    """The planner's (accel, source, should_stop) candidates for this frame.

    Classic cruise keeps only the set-speed law: the lead car no longer slows or stops the car.
    The MPC still runs every frame, so the forward collision warning keeps sounding.
    """
    if self.classic_active(sm):
      self.stop_light.reset()
      return [cruise]
    candidates = [mpc, cruise]
    if self.use_model_accel(sm, v_ego):
      candidates.append(e2e)
    return candidates
