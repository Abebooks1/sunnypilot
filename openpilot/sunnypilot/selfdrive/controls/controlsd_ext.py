"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import time

import openpilot.cereal.messaging as messaging
from openpilot.cereal import log, custom

from opendbc.car import structs
from openpilot.common.params import Params
from openpilot.common.realtime import DT_CTRL
from openpilot.common.swaglog import cloudlog
from openpilot.sunnypilot import PARAMS_UPDATE_PERIOD
from openpilot.sunnypilot.livedelay.helpers import get_lat_delay
from openpilot.sunnypilot.modeld_v2.modeld_base import ModelStateBase
from openpilot.sunnypilot.selfdrive.controls.lib.blinker_pause_lateral import BlinkerPauseLateral
from openpilot.sunnypilot.selfdrive.controls.lib.latcontrol_torque_v0 import LatControlTorque as LatControlTorqueV0
from openpilot.sunnypilot.fork.nudge_lane_keep import NudgeLaneKeep, nudge_mode
from openpilot.sunnypilot.fork.steering import CurvePosition, lane_lines, strength_scale, wrap_steer_strength


class ControlsExt(ModelStateBase):
  def __init__(self, CP: structs.CarParams, params: Params):
    ModelStateBase.__init__(self)
    self.CP = CP
    self.params = params
    self._param_update_time: float = 0.0
    self.blinker_pause_lateral = BlinkerPauseLateral()
    self.nudge_lane_keep = NudgeLaneKeep()
    self.fork_nudge_enabled = params.get_bool("ForkNudgeLaneKeep")
    self.nudge_lane_keep.set_options(params.get("ForkNudgePoint"), params.get("ForkNudgeStrength"))
    self.fork_nudging = False
    self.fork_curve_position = CurvePosition()
    self.fork_steer_strength = None
    self._fork_lines_time = 0.
    self._read_fork_steering_params()
    self.lat_active = False
    self._lead_frame = -1
    self._leads: tuple[dict, dict] = ({}, {})

    cloudlog.info("controlsd_ext is waiting for CarParamsSP")
    self.CP_SP = messaging.log_from_bytes(params.get("CarParamsSP", block=True), custom.CarParamsSP)
    cloudlog.info("controlsd_ext got CarParamsSP")

    self.sm_services_ext = ['radarState', 'selfdriveStateSP']
    self.pm_services_ext = ['carControlSP']

  def initialize_lateral_control(self, lac, CI, dt):
    if self.CP.lateralTuning.which() == 'torque' and self.params.get("TorqueControlTune") == 0.0:
      lac = LatControlTorqueV0(self.CP, self.CP_SP, CI, dt)
    if self.CP.lateralTuning.which() == 'torque':
      # Camry fork: steering strength scales the torque asked for per curve (panda limits unchanged)
      self.fork_steer_strength = wrap_steer_strength(lac)
      self._read_fork_steering_params()
    return lac

  def _read_fork_steering_params(self) -> None:
    self.fork_curve_position.set_options(self.params.get_bool("ForkCurveCentring"), self.params.get("ForkCurveOffset"))
    if self.fork_steer_strength is not None:
      self.fork_steer_strength.set_scale(strength_scale(self.params.get("ForkSteerStrength")))

  def get_params_sp(self, sm: messaging.SubMaster) -> None:
    if time.monotonic() - self._param_update_time > PARAMS_UPDATE_PERIOD:
      self.blinker_pause_lateral.get_params()
      self.fork_nudge_enabled = self.params.get_bool("ForkNudgeLaneKeep")
      self.nudge_lane_keep.set_options(self.params.get("ForkNudgePoint"), self.params.get("ForkNudgeStrength"))
      self._read_fork_steering_params()

      if self.CP.lateralTuning.which() == 'torque':
        self.lat_delay = get_lat_delay(self.params, sm["lateralDelay"].lateralDelay)

      self._param_update_time = time.monotonic()

  def get_lat_active(self, sm: messaging.SubMaster) -> bool:
    self.lat_active = self._get_lat_active(sm)
    return self.lat_active

  def fork_nudge_curvature(self, v_ego: float) -> float:
    """Camry fork: extra desired curvature that makes a nudge push firmly away from the line (0 outside a nudge)."""
    return self.nudge_lane_keep.curvature_offset(v_ego) if self.fork_nudging else 0.

  def fork_curve_curvature(self, sm: messaging.SubMaster, car_state, model_curvature: float, lat_active: bool,
                           lane_change: bool) -> float:
    """Camry fork: extra desired curvature that keeps the car's chosen place in the lane through curves (0 when off,
    nudging, on straights or with the driver steering). Called every frame so it sees each new model frame."""
    lines, dt_lines = None, 0.
    if sm.updated['modelV2']:
      t = sm.logMonoTime['modelV2'] * 1e-9
      dt_lines = t - self._fork_lines_time if self._fork_lines_time else 0.
      self._fork_lines_time = t
      lines = lane_lines(sm['modelV2'])
    override = bool(car_state.steeringPressed or car_state.leftBlinker or car_state.rightBlinker or lane_change)
    active = bool(lat_active and not self.fork_nudging and not sm.valid['lateralManeuverPlan'])
    return self.fork_curve_position.update(DT_CTRL, car_state.vEgo, model_curvature, lines, dt_lines, active, override)

  def _get_lat_active(self, sm: messaging.SubMaster) -> bool:
    self.fork_nudging = False
    if self.blinker_pause_lateral.update(sm['carState']):
      return False

    ss_sp = sm['selfdriveStateSP']
    if ss_sp.mads.available:
      mads_active = bool(ss_sp.mads.active)
      # fork: with the cruise main button fully off, lane keeping only nudges back when drifting to the lane's edge
      if nudge_mode(self.fork_nudge_enabled, mads_active, sm['carState'], sm['selfdriveState'].enabled):
        # actual curvature (controlsd sets it from the steering angle just before this) lets unmarked roads use the model's path
        self.fork_nudging = self.nudge_lane_keep.should_nudge(sm['modelV2'], sm['carState'], getattr(self, 'curvature', None))
        return self.fork_nudging
      self.nudge_lane_keep.reset()
      return mads_active

    # MADS not available, use stock state to engage
    return bool(sm['selfdriveState'].active)

  @staticmethod
  def get_lead_data(src: log.RadarState.LeadData) -> dict:
    return {
      'dRel': src.dRel,
      'yRel': src.yRel,
      'vRel': src.vRel,
      'aRel': src.deprecated.aRel,
      'vLead': src.vLead,
      'dPath': src.deprecated.dPath,
      'vLat': src.deprecated.vLat,
      'vLeadK': src.vLeadK,
      'aLeadK': src.aLeadK,
      'fcw': src.deprecated.fcw,
      'status': src.present,
      'aLeadTau': src.aLeadTau,
      'modelProb': src.modelProb,
      'radar': src.radar,
      'radarTrackId': src.radarTrackId,
    }

  def state_control_ext(self, sm: messaging.SubMaster) -> custom.CarControlSP:
    if sm.recv_frame['radarState'] != self._lead_frame:
      self._lead_frame = sm.recv_frame['radarState']
      self._leads = (self.get_lead_data(sm['radarState'].leadOne), self.get_lead_data(sm['radarState'].leadTwo))

    # MADS state
    mads_src = sm['selfdriveStateSP'].mads
    mads = {
      'state': mads_src.state,
      'enabled': mads_src.enabled,
      'active': mads_src.active,
      'available': mads_src.available,
    }

    # ICBM state
    icbm_src = sm['selfdriveStateSP'].intelligentCruiseButtonManagement
    icbm = {
      'state': icbm_src.state,
      'sendButton': icbm_src.sendButton,
      'vTarget': icbm_src.vTarget,
    }

    return custom.CarControlSP.new_message(leadOne=self._leads[0], leadTwo=self._leads[1], mads=mads,
                                           intelligentCruiseButtonManagement=icbm)

  @staticmethod
  def publish_ext(CC_SP: custom.CarControlSP, sm: messaging.SubMaster, pm: messaging.PubMaster) -> None:
    cc_sp_send = messaging.new_message('carControlSP')
    cc_sp_send.valid = sm['carState'].canValid
    cc_sp_send.carControlSP = CC_SP

    pm.send('carControlSP', cc_sp_send)

  def run_ext(self, sm: messaging.SubMaster, pm: messaging.PubMaster) -> None:
    CC_SP = self.state_control_ext(sm)
    self.publish_ext(CC_SP, sm, pm)
