#!/usr/bin/env python3
from opendbc.testing import parameterized_class
import numpy as np
import random
import unittest
import itertools

from opendbc.car.toyota.values import ToyotaSafetyFlags
from opendbc.sunnypilot.car.toyota.values import ToyotaSafetyFlagsSP
from opendbc.car.structs import CarParams
from opendbc.safety.tests.libsafety import libsafety_py
import opendbc.safety.tests.common as common
from opendbc.safety.tests.common import CANPackerSafety
from opendbc.safety.tests.gas_interceptor_common import GasInterceptorSafetyTest

TOYOTA_COMMON_TX_MSGS = [[0x2E4, 0], [0x191, 0], [0x412, 0], [0x343, 0], [0x1D2, 0]]  # LKAS + LTA + ACC & PCM cancel cmds
TOYOTA_SECOC_TX_MSGS = [[0x131, 0], [0x183, 0]] + TOYOTA_COMMON_TX_MSGS
TOYOTA_COMMON_LONG_TX_MSGS = [[0x283, 0], [0x2E6, 0], [0x2E7, 0], [0x33E, 0], [0x344, 0], [0x365, 0], [0x366, 0], [0x4CB, 0],  # DSU bus 0
                              [0x128, 1], [0x141, 1], [0x160, 1], [0x161, 1], [0x470, 1],  # DSU bus 1
                              [0x411, 0],  # PCS_HUD
                              [0x750, 0]]  # radar diagnostic address
GAS_INTERCEPTOR_TX_MSGS = [[0x200, 0]]

UNSUPPORTED_DSU = [
  {"SAFETY_PARAM_SP": ToyotaSafetyFlagsSP.DEFAULT},
  {"SAFETY_PARAM_SP": ToyotaSafetyFlagsSP.UNSUPPORTED_DSU},
]
class TestToyotaSafetyBase(common.CarSafetyTest, common.LongitudinalAccelSafetyTest):

  DBC = "toyota_nodsu_pt_generated"
  SAFETY_MODEL = CarParams.SafetyModel.toyota

  TX_MSGS = TOYOTA_COMMON_TX_MSGS + TOYOTA_COMMON_LONG_TX_MSGS
  RELAY_MALFUNCTION_ADDRS = {0: (0x2E4, 0x191, 0x412, 0x343)}
  FWD_BLACKLISTED_ADDRS = {2: [0x2E4, 0x412, 0x191, 0x343]}
  EPS_SCALE = 73
  ECU_DISABLED = True  # radar is knocked out with tester present for openpilot longitudinal

  RX_QUALITY_FLAGS = {
    "WHEEL_SPEEDS": {f"WHEEL_SPEED_{wheel}_FAULT": (0,) for wheel in ("FR", "FL", "RR", "RL")},
    "STEER_TORQUE_SENSOR": {"STEER_ANGLE_INITIALIZING": (0,)},
  }

  SAFETY_PARAM_SP: int = 0

  def setUp(self):
    self._safety_param_sp = self.SAFETY_PARAM_SP
    libsafety_py.libsafety.set_current_safety_param_sp(self.SAFETY_PARAM_SP)
    super().setUp()

  packer: CANPackerSafety
  safety: libsafety_py.LibSafety

  def _torque_meas_msg(self, torque: int, driver_torque: int | None = None):
    values = {"STEER_TORQUE_EPS": (torque / self.EPS_SCALE) * 100.}
    if driver_torque is not None:
      values["STEER_TORQUE_DRIVER"] = driver_torque
    return self.packer.make_can_msg_safety("STEER_TORQUE_SENSOR", 0, values)

  # Both torque and angle safety modes test with each other's steering commands
  def _torque_cmd_msg(self, torque, steer_req=1):
    values = {"STEER_TORQUE_CMD": torque, "STEER_REQUEST": steer_req}
    return self.packer.make_can_msg_safety("STEERING_LKA", 0, values)

  def _angle_meas_msg(self, angle: float, steer_angle_initializing: bool = False):
    # This creates a steering torque angle message. Not set on all platforms,
    # relative to init angle on some older TSS2 platforms. Only to be used with LTA
    values = {"STEER_ANGLE": angle, "STEER_ANGLE_INITIALIZING": int(steer_angle_initializing)}
    return self.packer.make_can_msg_safety("STEER_TORQUE_SENSOR", 0, values)

  def _angle_cmd_msg(self, angle: float, enabled: bool):
    return self._lta_msg(int(enabled), int(enabled), angle, torque_wind_down=100 if enabled else 0)

  def _lta_msg(self, req, req2, angle_cmd, torque_wind_down=100):
    values = {"STEER_REQUEST": req, "STEER_REQUEST_2": req2, "STEER_ANGLE_CMD": angle_cmd, "TORQUE_WIND_DOWN": torque_wind_down}
    return self.packer.make_can_msg_safety("STEERING_LTA", 0, values)

  def _accel_msg_343(self, accel, cancel_req=0):
    values = {"ACCEL_CMD": accel, "CANCEL_REQ": cancel_req}
    return self.packer.make_can_msg_safety("ACC_CONTROL", 0, values)

  def _accel_msg(self, accel, cancel_req=0):
    return self._accel_msg_343(accel, cancel_req)

  def _speed_msg(self, speed):
    values = {("WHEEL_SPEED_%s" % n): speed * 3.6 for n in ["FR", "FL", "RR", "RL"]}
    return self.packer.make_can_msg_safety("WHEEL_SPEEDS", 0, values)

  def _user_brake_msg(self, brake):
    values = {"BRAKE_PRESSED": brake}
    return self.packer.make_can_msg_safety("BRAKE_MODULE", 0, values)

  def _user_gas_msg(self, gas):
    cruise_active = self.safety.get_controls_allowed()
    values = {"GAS_RELEASED": not gas, "CRUISE_ACTIVE": cruise_active}
    return self.packer.make_can_msg_safety("PCM_CRUISE", 0, values)

  def _pcm_status_msg(self, enable):
    values = {"CRUISE_ACTIVE": enable}
    return self.packer.make_can_msg_safety("PCM_CRUISE", 0, values)

  def _acc_state_msg(self, enabled):
    msg = "DSU_CRUISE" if self.SAFETY_PARAM_SP & ToyotaSafetyFlagsSP.UNSUPPORTED_DSU else "PCM_CRUISE_2"
    values = {"MAIN_ON": enabled}
    return self.packer.make_can_msg_safety(msg, 0, values)

  def _ignore_frequency_check_msgs(self):
    return [self._acc_state_msg(False)] if self.SAFETY_PARAM_SP & ToyotaSafetyFlagsSP.UNSUPPORTED_DSU else []

  def test_diagnostics(self):
    for should_tx, msg in ((False, b"\x6D\x02\x3E\x00\x00\x00\x00\x00"),  # fwdCamera tester present
                           (False, b"\x0F\x03\xAA\xAA\x00\x00\x00\x00"),  # non-tester present
                           (True, b"\x0F\x02\x3E\x00\x00\x00\x00\x00")):
      tester_present = libsafety_py.make_CANPacket(0x750, 0, msg)
      self.assertEqual(should_tx and self.ECU_DISABLED and self.LONGITUDINAL, self._tx(tester_present))

  def test_enhanced_bsm(self):
    addr_allowed = not self.SAFETY_PARAM & (ToyotaSafetyFlags.STOCK_LONGITUDINAL | ToyotaSafetyFlags.SECOC)
    stock_long_bsm = bool(self.SAFETY_PARAM & ToyotaSafetyFlags.STOCK_LONGITUDINAL) and not self.SAFETY_PARAM & ToyotaSafetyFlags.SECOC
    base_param_sp = self._safety_param_sp & ~ToyotaSafetyFlagsSP.ENHANCED_BSM

    valid_msgs = [
      b"\x41\x02\x10\x60\x00\x00\x00\x00",  # enable left
      b"\x41\x02\x10\x01\x00\x00\x00\x00",  # disable left
      b"\x41\x02\x21\x69\x00\x00\x00\x00",  # poll left
      b"\x42\x02\x10\x60\x00\x00\x00\x00",  # enable right
      b"\x42\x02\x10\x01\x00\x00\x00\x00",  # disable right
      b"\x42\x02\x21\x69\x00\x00\x00\x00",  # poll right
    ]
    invalid_msgs = [
      b"\x41\x02\x10\x61\x00\x00\x00\x00",  # wrong subfunction
      b"\x43\x02\x10\x60\x00\x00\x00\x00",  # wrong sub-address (not left/right)
      b"\x41\x02\x10\x60\x01\x00\x00\x00",  # non-zero trailing bytes
    ]

    try:
      for feature_on in (False, True):
        self.safety.set_current_safety_param_sp(base_param_sp | (ToyotaSafetyFlagsSP.ENHANCED_BSM if feature_on else 0))
        self.safety.set_safety_hooks(self.SAFETY_MODEL, self.SAFETY_PARAM)
        self.safety.init_tests()

        allowed = feature_on and (addr_allowed or stock_long_bsm)
        for msg in valid_msgs:
          pkt = libsafety_py.make_CANPacket(0x750, 0, msg)
          self.assertEqual(allowed, self._tx(pkt), f"{msg.hex()} feature_on={feature_on}")

        tester_present = libsafety_py.make_CANPacket(0x750, 0, b"\x0F\x02\x3E\x00\x00\x00\x00\x00")
        self.assertEqual(addr_allowed, self._tx(tester_present), f"tester present feature_on={feature_on}")

        if not allowed:
          continue

        for msg in invalid_msgs:
          pkt = libsafety_py.make_CANPacket(0x750, 0, msg)
          self.assertFalse(self._tx(pkt), msg.hex())
    finally:
      self.safety.set_current_safety_param_sp(self._safety_param_sp)
      self.safety.set_safety_hooks(self.SAFETY_MODEL, self.SAFETY_PARAM)
      self.safety.init_tests()

  def test_block_aeb(self):
    for controls_allowed in (True, False):
      for bad in (True, False):
        for _ in range(10):
          self.safety.set_controls_allowed(controls_allowed)
          dat = [random.randint(1, 255) for _ in range(7)]
          if not bad:
            dat = [0]*6 + dat[-1:]
          msg = libsafety_py.make_CANPacket(0x283, 0, bytes(dat))
          self.assertEqual(not bad and self.LONGITUDINAL, self._tx(msg))

  # Only allow LTA msgs with no actuation
  def test_lta_steer_cmd(self):
    for engaged, req, req2, torque_wind_down, angle in itertools.product([True, False],
                                                                  [0, 1], [0, 1],
                                                                  [0, 50, 100],
                                                                  np.linspace(-20, 20, 5)):
      self.safety.set_controls_allowed(engaged)

      should_tx = not req and not req2 and angle == 0 and torque_wind_down == 0
      self.assertEqual(should_tx, self._tx(self._lta_msg(req, req2, angle, torque_wind_down)),
                       f"{req=} {req2=} {angle=} {torque_wind_down=}")

  def test_vehicle_moving_any_wheel(self):
    # one wheel turning either way is moving, even when the wheel speeds sum to zero
    for wheel_speeds in ({"FL": 0.01}, {"RR": -0.01}, {"FR": 0.01, "RL": -0.01}):
      self._rx(self._speed_msg(0))
      self.assertFalse(self.safety.get_vehicle_moving())
      values = {f"WHEEL_SPEED_{wheel}": wheel_speeds.get(wheel, 0) for wheel in ("FR", "FL", "RR", "RL")}
      self.assertTrue(self._rx(self.packer.make_can_msg_safety("WHEEL_SPEEDS", 0, values)))
      self.assertTrue(self.safety.get_vehicle_moving(), wheel_speeds)

  def test_vehicle_speed_measurements(self):
    # OVERRIDDEN: 72.22_ is the max speed in m/s
    self._common_measurement_test(self._speed_msg, 0, 259 / 3.6, 1,
                                  self.safety.get_vehicle_speed_min, self.safety.get_vehicle_speed_max)
class TestToyotaSafetyGasInterceptorBase(GasInterceptorSafetyTest, TestToyotaSafetyBase):

  TX_MSGS = TOYOTA_COMMON_TX_MSGS + TOYOTA_COMMON_LONG_TX_MSGS + GAS_INTERCEPTOR_TX_MSGS
  INTERCEPTOR_THRESHOLD = 805
  GAS_PRESSED_THRESHOLD = 805

  def setUp(self):
    super().setUp()
    self.safety = libsafety_py.libsafety
    self._safety_param_sp = self.SAFETY_PARAM_SP | ToyotaSafetyFlagsSP.GAS_INTERCEPTOR
    self.safety.set_current_safety_param_sp(self._safety_param_sp)
    self.safety.set_safety_hooks(CarParams.SafetyModel.toyota, self.safety.get_current_safety_param())
    self.safety.init_tests()

  def test_stock_longitudinal(self):
    # If stock longitudinal is set, the gas interceptor safety param should not be respected
    self.safety = libsafety_py.libsafety
    self.safety.set_current_safety_param_sp(self.SAFETY_PARAM_SP | ToyotaSafetyFlagsSP.GAS_INTERCEPTOR)
    self.safety.set_safety_hooks(CarParams.SafetyModel.toyota, self.safety.get_current_safety_param() | ToyotaSafetyFlags.STOCK_LONGITUDINAL)
    self.safety.init_tests()

    # Spot check a few gas interceptor tests: (1) reading interceptor,
    # (2) behavior around interceptor, and (3) txing interceptor msgs
    for test in (self.test_prev_gas_interceptor, self.test_no_disengage_on_gas_interceptor,
                 self.test_gas_interceptor_safety_check):
      with self.subTest(test=test.__name__):
        with self.assertRaises(AssertionError):
          test()
@parameterized_class(UNSUPPORTED_DSU)
class TestToyotaSafetyTorque(TestToyotaSafetyBase, common.MotorTorqueSteeringSafetyTest, common.SteerRequestCutSafetyTest):

  MAX_RATE_UP = 15
  MAX_RATE_DOWN = 25
  MAX_TORQUE_LOOKUP = [0], [1500]
  MAX_RT_DELTA = 450
  MAX_TORQUE_ERROR = 350
  TORQUE_MEAS_TOLERANCE = 1  # toyota safety adds one to be conservative for rounding

  # Safety around steering req bit
  MIN_VALID_STEERING_FRAMES = 17
  MAX_INVALID_STEERING_FRAMES = 1

  @property
  def SAFETY_PARAM(self):
    return self.EPS_SCALE

  @classmethod
  def setUpClass(cls):
    if cls.__name__ == "TestToyotaSafetyTorque":
      raise unittest.SkipTest

  def test_steer_angle_initializing_ignored(self):
    # TSS-P cars don't set STEER_ANGLE_INITIALIZING, so torque control doesn't check it
    for steer_angle_initializing in (True, False):
      self.assertTrue(self._rx(self._angle_meas_msg(0, steer_angle_initializing)))

  def setUp(self):
    super().setUp()
    self.safety.set_current_safety_param_sp(self.SAFETY_PARAM_SP)
@parameterized_class(UNSUPPORTED_DSU)
class TestToyotaSafetyTorqueGasInterceptor(TestToyotaSafetyGasInterceptorBase, TestToyotaSafetyTorque):

  @classmethod
  def setUpClass(cls):
    if cls.__name__ == "TestToyotaSafetyTorqueGasInterceptor":
      raise unittest.SkipTest
class TestToyotaSafetyAngle(TestToyotaSafetyBase, common.AngleSteeringSafetyTest):

  # Angle control limits
  STEER_ANGLE_MAX = 94.9461  # deg
  DEG_TO_CAN = 17.452007  # 1 / 0.0573 deg to can

  ANGLE_RATE_BP = [5., 25., 25.]
  ANGLE_RATE_UP = [0.3, 0.15, 0.15]  # windup limit
  ANGLE_RATE_DOWN = [0.36, 0.26, 0.26]  # unwind limit

  MAX_MEAS_TORQUE = 1500  # max allowed measured EPS torque before wind down
  MAX_LTA_DRIVER_TORQUE = 150  # max allowed driver torque before wind down

  @property
  def SAFETY_PARAM(self):
    return self.EPS_SCALE | ToyotaSafetyFlags.LTA

  # Only allow LKA msgs with no actuation
  def test_lka_steer_cmd(self):
    for engaged, steer_req, torque in itertools.product([True, False],
                                                        [0, 1],
                                                        np.linspace(-1500, 1500, 7)):
      self.safety.set_controls_allowed(engaged)
      torque = int(torque)
      self.safety.set_rt_torque_last(torque)
      self.safety.set_torque_meas(torque, torque)
      self.safety.set_desired_torque_last(torque)

      should_tx = not steer_req and torque == 0
      self.assertEqual(should_tx, self._tx(self._torque_cmd_msg(torque, steer_req)))

  def test_lta_steer_cmd(self):
    """
    Tests the LTA steering command message
    controls_allowed:
    * STEER_REQUEST and STEER_REQUEST_2 do not mismatch
    * TORQUE_WIND_DOWN is only set to 0 or 100 when STEER_REQUEST and STEER_REQUEST_2 are both 1
    * Full torque messages are blocked if either EPS torque or driver torque is above the threshold

    not controls_allowed:
    * STEER_REQUEST, STEER_REQUEST_2, and TORQUE_WIND_DOWN are all 0
    """
    for controls_allowed in (True, False):
      for angle in np.arange(-90, 90, 1):
        self.safety.set_controls_allowed(controls_allowed)
        self._reset_angle_measurement(angle)
        self._set_prev_desired_angle(angle)

        self.assertTrue(self._tx(self._lta_msg(0, 0, angle, 0)))
        if controls_allowed:
          # Test the two steer request bits and TORQUE_WIND_DOWN torque wind down signal
          for req, req2, torque_wind_down in itertools.product([0, 1], [0, 1], [0, 50, 100]):
            mismatch = not (req or req2) and torque_wind_down != 0
            should_tx = req == req2 and (torque_wind_down in (0, 100)) and not mismatch
            self.assertEqual(should_tx, self._tx(self._lta_msg(req, req2, angle, torque_wind_down)))

        else:
          # Controls not allowed
          for req, req2, torque_wind_down in itertools.product([0, 1], [0, 1], [0, 50, 100]):
            should_tx = not (req or req2) and torque_wind_down == 0
            self.assertEqual(should_tx, self._tx(self._lta_msg(req, req2, angle, torque_wind_down)))

    # Test max EPS torque and driver override thresholds (independent of angle, test a few representative angles)
    for angle in (-89, 0, 89):
      self.safety.set_controls_allowed(True)
      self._reset_angle_measurement(angle)
      self._set_prev_desired_angle(angle)

      cases = itertools.product(
        (0, self.MAX_MEAS_TORQUE - 1, self.MAX_MEAS_TORQUE, self.MAX_MEAS_TORQUE + 1, self.MAX_MEAS_TORQUE * 2),
        (0, self.MAX_LTA_DRIVER_TORQUE - 1, self.MAX_LTA_DRIVER_TORQUE, self.MAX_LTA_DRIVER_TORQUE + 1, self.MAX_LTA_DRIVER_TORQUE * 2)
      )

      for eps_torque, driver_torque in cases:
        for sign in (-1, 1):
          for _ in range(6):
            self._rx(self._torque_meas_msg(sign * eps_torque, sign * driver_torque))

          # Toyota adds 1 to EPS torque since it is rounded after EPS factor
          should_tx = (eps_torque - 1) <= self.MAX_MEAS_TORQUE and driver_torque <= self.MAX_LTA_DRIVER_TORQUE
          self.assertEqual(should_tx, self._tx(self._lta_msg(1, 1, angle, 100)))
          self.assertTrue(self._tx(self._lta_msg(1, 1, angle, 0)))  # should tx if we wind down torque

      # only the smaller of |min| and |max| over the window is checked
      self._rx(self._torque_meas_msg(0, 0))
      self.assertTrue(self._tx(self._lta_msg(1, 1, angle, 100)))

  def test_angle_measurements(self):
    """
    * Tests angle meas quality flag dictates whether angle measurement is parsed, and if rx is valid
    * Tests rx hook correctly tracks the angle measurement min/max, since it is to be compared to LTA cmd when inactive
    """
    for steer_angle_initializing in (True, False):
      for angle in np.arange(0, self.STEER_ANGLE_MAX * 2, 1):
        # If init flag is set, do not rx or parse any angle measurements
        for a in (angle, -angle, 0, 0, 0, 0):
          self.assertEqual(not steer_angle_initializing,
                           self._rx(self._angle_meas_msg(a, steer_angle_initializing)))

        final_angle = 0 if steer_angle_initializing else round(angle * self.DEG_TO_CAN)
        self.assertEqual(self.safety.get_angle_meas_min(), -final_angle)
        self.assertEqual(self.safety.get_angle_meas_max(), final_angle)

        self._rx(self._angle_meas_msg(0))
        self.assertEqual(self.safety.get_angle_meas_min(), -final_angle)
        self.assertEqual(self.safety.get_angle_meas_max(), 0)

        self._rx(self._angle_meas_msg(0))
        self.assertEqual(self.safety.get_angle_meas_min(), 0)
        self.assertEqual(self.safety.get_angle_meas_max(), 0)
class TestToyotaSafetyAngleGasInterceptor(TestToyotaSafetyGasInterceptorBase, TestToyotaSafetyAngle):
  pass
@parameterized_class(UNSUPPORTED_DSU)
class TestToyotaAltBrakeSafety(TestToyotaSafetyTorque):

  DBC = "toyota_new_mc_pt_generated"

  @property
  def SAFETY_PARAM(self):
    return self.EPS_SCALE | ToyotaSafetyFlags.ALT_BRAKE

  @classmethod
  def setUpClass(cls):
    if cls.__name__ == "TestToyotaAltBrakeSafety":
      raise unittest.SkipTest

  def setUp(self):
    super().setUp()
    self.safety.set_current_safety_param_sp(self.SAFETY_PARAM_SP)

  def test_lta_steer_cmd(self):
    self.skipTest("new_mc DBC has no STEERING_LTA")


@parameterized_class(UNSUPPORTED_DSU)
class TestToyotaAltBrakeSafetyGasInterceptor(TestToyotaSafetyGasInterceptorBase, TestToyotaAltBrakeSafety):

  @classmethod
  def setUpClass(cls):
    if cls.__name__ == "TestToyotaAltBrakeSafetyGasInterceptor":
      raise unittest.SkipTest

  # No LTA message in the DBC
  def test_lta_steer_cmd(self):
    pass
class TestToyotaStockLongitudinalBase(TestToyotaSafetyBase):

  TX_MSGS = TOYOTA_COMMON_TX_MSGS
  # Base addresses minus ACC_CONTROL (0x343)
  RELAY_MALFUNCTION_ADDRS = {0: (0x2E4, 0x191, 0x412)}
  FWD_BLACKLISTED_ADDRS = {2: [0x2E4, 0x412, 0x191]}

  LONGITUDINAL = False

  def test_acc_cancel(self):
    """
      Regardless of controls allowed, never allow ACC_CONTROL if cancel bit isn't set
    """
    for controls_allowed in [True, False]:
      self.safety.set_controls_allowed(controls_allowed)
      for accel in np.arange(self.MIN_ACCEL - 1, self.MAX_ACCEL + 1, 0.1):
        self.assertFalse(self._tx(self._accel_msg_343(accel)))
        should_tx = np.isclose(accel, self.INACTIVE_ACCEL, atol=0.0001)
        self.assertEqual(should_tx, self._tx(self._accel_msg_343(accel, cancel_req=1)))
@parameterized_class(UNSUPPORTED_DSU)
class TestToyotaStockLongitudinalTorque(TestToyotaStockLongitudinalBase, TestToyotaSafetyTorque):

  @property
  def SAFETY_PARAM(self):
    return self.EPS_SCALE | ToyotaSafetyFlags.STOCK_LONGITUDINAL

  @classmethod
  def setUpClass(cls):
    if cls.__name__ == "TestToyotaStockLongitudinalTorque":
      raise unittest.SkipTest

  def setUp(self):
    super().setUp()
    self.safety.set_current_safety_param_sp(self.SAFETY_PARAM_SP)
class TestToyotaStockLongitudinalTorqueEnhancedBsm(TestToyotaStockLongitudinalTorque):

  TX_MSGS = TOYOTA_COMMON_TX_MSGS + [[0x750, 0]]
  SAFETY_PARAM_SP = ToyotaSafetyFlagsSP.ENHANCED_BSM
class TestToyotaStockLongitudinalAngle(TestToyotaStockLongitudinalBase, TestToyotaSafetyAngle):

  @property
  def SAFETY_PARAM(self):
    return self.EPS_SCALE | ToyotaSafetyFlags.STOCK_LONGITUDINAL | ToyotaSafetyFlags.LTA
class TestToyotaSecOcSafetyBase(TestToyotaSafetyBase):

  DBC = "toyota_secoc_pt_generated"

  TX_MSGS = TOYOTA_SECOC_TX_MSGS
  RELAY_MALFUNCTION_ADDRS = {0: (0x2E4, 0x191, 0x412, 0x131)}
  FWD_BLACKLISTED_ADDRS = {2: [0x2E4, 0x191, 0x412, 0x131]}
  ECU_DISABLED = False

  @property
  def SAFETY_PARAM(self):
    return self.EPS_SCALE | ToyotaSafetyFlags.SECOC

  def test_angle_meas_initializing(self):
    # SecOC doesn't check the STEER_TORQUE_SENSOR quality flag, so the rx hook drops initializing angles itself
    self.assertTrue(self._rx(self._angle_meas_msg(10, steer_angle_initializing=True)))
    self.assertEqual(0, self.safety.get_angle_meas_max())

  # This platform also has alternate brake and PCM messages, but same naming in the DBC, so same packers work

  def _user_gas_msg(self, gas):
    values = {"GAS_PEDAL_USER": gas}
    return self.packer.make_can_msg_safety("GAS_PEDAL", 0, values)

  # This platform sends both STEERING_LTA (same as other Toyota) and STEERING_LTA_2 (SecOC signed)
  # STEERING_LTA is checked for no-actuation by the base class, STEERING_LTA_2 is checked for no-actuation below

  def _lta_2_msg(self, req, req2, angle_cmd):
    values = {"STEER_REQUEST": req, "STEER_REQUEST_2": req2, "STEER_ANGLE_CMD": angle_cmd}
    return self.packer.make_can_msg_safety("STEERING_LTA_2", 0, values)

  def test_lta_2_steer_cmd(self):
    for engaged, req, req2, angle in itertools.product([True, False], [0, 1], [0, 1], np.linspace(-20, 20, 5)):
      self.safety.set_controls_allowed(engaged)

      should_tx = not req and not req2 and angle == 0
      self.assertEqual(should_tx, self._tx(self._lta_2_msg(req, req2, angle)), f"{req=} {req2=} {angle=}")

  def _accel_msg_183(self, accel):
    values = {"ACCEL_CMD": accel}
    return self.packer.make_can_msg_safety("ACC_CONTROL_2", 0, values)

  def _accel_msg(self, accel):
    return self._accel_msg_183(accel)
class TestToyotaSecOcSafetyStockLongitudinal(TestToyotaSecOcSafetyBase, TestToyotaStockLongitudinalBase):

  @property
  def SAFETY_PARAM(self):
    return self.EPS_SCALE | ToyotaSafetyFlags.STOCK_LONGITUDINAL | ToyotaSafetyFlags.SECOC
class TestToyotaSecOcSafety(TestToyotaSecOcSafetyBase):

  RELAY_MALFUNCTION_ADDRS = {0: (0x2E4, 0x191, 0x412, 0x131, 0x343, 0x183)}
  FWD_BLACKLISTED_ADDRS = {2: [0x2E4, 0x191, 0x412, 0x131, 0x343, 0x183]}

  @unittest.skip("test not applicable for cars without a DSU")
  def test_block_aeb(self):
    pass

  def test_343_actuation_blocked(self):
    """
    For SecOC cars, longitudinal acceleration must be sent in ACC_CONTROL_2, but all other ACC
    data remains in ACC_CONTROL. Verify no actuation is sent via ACC_CONTROL.
    """
    for controls_allowed in [True, False]:
      self.safety.set_controls_allowed(controls_allowed)
      for accel in np.arange(self.MIN_ACCEL - 1, self.MAX_ACCEL + 1, 0.1):
        should_tx = np.isclose(accel, self.INACTIVE_ACCEL, atol=0.0001)
        self.assertEqual(should_tx, self._tx(self._accel_msg_343(accel)))
        self.assertEqual(should_tx, self._tx(self._accel_msg_343(accel, cancel_req=1)))
if __name__ == "__main__":
  unittest.main()


class TestToyotaLaneAssistMainOff(TestToyotaSafetyBase):
  """Camry fork: LANE_ASSIST_MAIN_OFF lets MADS lane keeping run with the cruise main switch off.
  Lateral is requested on openpilot's MADS heartbeat rising edge; ACC main off no longer exits. Limits unchanged."""

  SAFETY_PARAM_SP = ToyotaSafetyFlagsSP.LANE_ASSIST_MAIN_OFF
  MAX_TORQUE = 1500

  @property
  def SAFETY_PARAM(self):
    return self.EPS_SCALE

  def _mads_on(self, flag=True):
    self.safety.set_mads_params(True, False, False)
    self._safety_param_sp = self.SAFETY_PARAM_SP if flag else 0
    self._reset_safety_hooks()  # pandad sends the alternative experience first, then the safety mode
    for _ in range(3):
      self._rx(self._torque_meas_msg(0))

  def _heartbeat_edge(self):
    self.safety.set_heartbeat_engaged_mads(False)
    self._rx(self._speed_msg(20))
    self.safety.set_heartbeat_engaged_mads(True)
    self._rx(self._speed_msg(20))

  def test_flag_from_param_sp(self):
    for flag in (True, False):
      with self.subTest(flag=flag):
        self._mads_on(flag)
        self.assertEqual(flag, bool(self.safety.safety_a.state.m_mads_state.lateral_without_acc_main))
        self.assertEqual(flag, bool(self.safety.safety_b.state.m_mads_state.lateral_without_acc_main))

  def test_flag_cleared_by_alternative_experience_alone(self):
    self._mads_on()
    self.safety.set_mads_params(True, False, False)
    self.assertFalse(self.safety.safety_a.state.m_mads_state.lateral_without_acc_main)

  def test_heartbeat_edge_engages_with_main_off(self):
    for flag in (True, False):
      with self.subTest(flag=flag):
        self._mads_on(flag)
        self._rx(self._acc_state_msg(False))
        self._heartbeat_edge()
        self.assertEqual(flag, self.safety.get_controls_allowed_lateral())
        self.assertFalse(self.safety.get_controls_allowed())
        self.assertEqual(flag, self._tx(self._torque_cmd_msg(10, steer_req=1)))

  def test_no_engage_without_mads(self):
    self.safety.set_mads_params(False, False, False)
    self._safety_param_sp = self.SAFETY_PARAM_SP
    self._reset_safety_hooks()
    self._heartbeat_edge()
    self.assertFalse(self.safety.get_controls_allowed_lateral())
    self.assertFalse(self._tx(self._torque_cmd_msg(10, steer_req=1)))

  def test_no_reengage_with_steady_heartbeat(self):
    # after the brake ends lane keeping, a heartbeat that stays engaged doesn't bring it back: a new edge is needed
    self.safety.set_mads_params(True, True, False)
    self._reset_safety_hooks()
    self._rx(self._user_brake_msg(False))
    self._heartbeat_edge()
    self.assertTrue(self.safety.get_controls_allowed_lateral())
    self._rx(self._user_brake_msg(True))
    self._rx(self._user_brake_msg(False))
    for _ in range(10):
      self._rx(self._speed_msg(20))
    self.assertFalse(self.safety.get_controls_allowed_lateral())
    self._heartbeat_edge()
    self.assertTrue(self.safety.get_controls_allowed_lateral())

  def test_acc_main_off_keeps_lateral(self):
    for flag in (True, False):
      with self.subTest(flag=flag):
        self._mads_on(flag)
        self.safety.set_heartbeat_engaged_mads(True)
        self._rx(self._acc_state_msg(False))
        self._rx(self._acc_state_msg(True))
        self.assertTrue(self.safety.get_controls_allowed_lateral())
        self._rx(self._acc_state_msg(False))
        self.assertEqual(flag, self.safety.get_controls_allowed_lateral())

  def test_heartbeat_off_still_exits(self):
    self._mads_on()
    self._heartbeat_edge()
    self.assertTrue(self.safety.get_controls_allowed_lateral())
    self.safety.set_heartbeat_engaged_mads(False)
    for _ in range(3):
      self.safety.mads_heartbeat_check()
    self.assertFalse(self.safety.get_controls_allowed_lateral())
    self.assertFalse(self._tx(self._torque_cmd_msg(10, steer_req=1)))

  def test_brake_disengage_still_exits(self):
    self.safety.set_mads_params(True, True, False)
    self._reset_safety_hooks()
    self._rx(self._user_brake_msg(False))
    self._heartbeat_edge()
    self.assertTrue(self.safety.get_controls_allowed_lateral())
    self._rx(self._user_brake_msg(True))
    self.assertFalse(self.safety.get_controls_allowed_lateral())

  def test_torque_limits_unchanged(self):
    self._mads_on()
    self._heartbeat_edge()
    self.assertTrue(self.safety.get_controls_allowed_lateral())
    # rate limit up is 15 per frame and the max is 1500, same as without the flag
    self.assertFalse(self._tx(self._torque_cmd_msg(16, steer_req=1)))
    self.safety.set_desired_torque_last(1500)
    self.safety.set_rt_torque_last(1500)
    self.safety.set_torque_meas(1500, 1500)
    self.assertFalse(self._tx(self._torque_cmd_msg(1501, steer_req=1)))


class TestToyotaDoorLocks(TestToyotaSafetyBase):
  """Camry fork: DOOR_LOCKS lets exactly two body computer commands through: lock while moving or just out of Park, unlock at
  standstill."""

  SAFETY_PARAM_SP = ToyotaSafetyFlagsSP.DOOR_LOCKS
  MAX_TORQUE = 1500
  LOCK = b"\x40\x05\x30\x11\x00\x80\x00\x00"
  UNLOCK = b"\x40\x05\x30\x11\x00\x40\x00\x00"

  @property
  def SAFETY_PARAM(self):
    return self.EPS_SCALE

  def _hooks(self, param, param_sp):
    self.safety.set_current_safety_param_sp(param_sp)
    self.safety.set_safety_hooks(self.SAFETY_MODEL, param)
    self.safety.init_tests()

  GEARS = {"D": 0, "S": 1, "N": 8, "R": 16, "P": 32}

  def _door(self, dat, bus=0):
    return self._tx(libsafety_py.make_CANPacket(0x750, bus, dat))

  def _gear(self, gear, bus=0):
    self._rx(self.packer.make_can_msg_safety("GEAR_PACKET", bus, {"GEAR": self.GEARS[gear]}))

  def _start(self):
    self._hooks(self.SAFETY_PARAM, self._safety_param_sp)

  def test_lock_only_moving_unlock_only_stopped(self):
    # before any wheel speed neither is known
    self.assertFalse(self._door(self.LOCK))
    self.assertFalse(self._door(self.UNLOCK))
    for speed in (0, 0.1, 5.6, 30, 0):
      self._rx(self._speed_msg(speed))
      self.assertEqual(speed > 0, self._door(self.LOCK), speed)
      self.assertEqual(speed == 0, self._door(self.UNLOCK), speed)

  def test_lock_at_a_stop_only_just_out_of_park(self):
    for gear in ("R", "N", "D", "S"):
      self._start()
      self._rx(self._speed_msg(0))
      self.assertFalse(self._door(self.LOCK))                # gear not known yet
      self._gear("P")
      self.assertFalse(self._door(self.LOCK))                # in Park
      self.assertTrue(self._door(self.UNLOCK))
      self._gear(gear)
      self.assertTrue(self._door(self.LOCK), gear)           # just left Park
      self.assertTrue(self._door(self.UNLOCK))
      for speed in (0.1, 0, 5 / 3.6, 0, -5 / 3.6, 0):        # rocking and creeping up to 5 km/h
        self._rx(self._speed_msg(speed))
        self.assertTrue(self._door(self.LOCK), speed)
      self._gear("D")
      self.assertTrue(self._door(self.LOCK))                 # another gear, still not driven
      self._gear("P")
      self.assertFalse(self._door(self.LOCK))                # back in Park

  def test_no_lock_at_a_stop_once_driven(self):
    for wheel in ("FR", "FL", "RR", "RL"):
      for kph in (5.01, -5.01, 60):
        self._start()
        self._rx(self._speed_msg(0))
        self._gear("P")
        self._gear("D")
        self.assertTrue(self._door(self.LOCK))
        values = {f"WHEEL_SPEED_{n}": 0 for n in ("FR", "FL", "RR", "RL")} | {f"WHEEL_SPEED_{wheel}": kph}
        self._rx(self.packer.make_can_msg_safety("WHEEL_SPEEDS", 0, values))
        self.assertTrue(self._door(self.LOCK))               # moving
        self._rx(self._speed_msg(0))                         # stopped again, a crash included
        for gear in ("D", "N", "R", "D"):
          self._gear(gear)
          self.assertFalse(self._door(self.LOCK), (wheel, kph, gear))
        self._gear("P")
        self.assertFalse(self._door(self.LOCK))
        self._gear("D")
        self.assertTrue(self._door(self.LOCK))               # left Park again

  def test_no_lock_at_a_stop_before_wheel_speeds(self):
    self._start()
    self._gear("P")
    self._gear("D")
    self.assertFalse(self._door(self.LOCK))

  def test_no_lock_at_a_stop_when_started_out_of_park(self):
    self._start()
    self._rx(self._speed_msg(0))
    self._gear("D")
    self.assertFalse(self._door(self.LOCK))

  def test_gear_counts_only_as_the_car_sends_it(self):
    self._start()
    self._rx(self._speed_msg(0))
    for bus in (1, 2):
      self._gear("P", bus)
      self._gear("D", bus)
    self.assertFalse(self._door(self.LOCK))

  def test_controls_do_not_depend_on_the_gear_message(self):
    self.assertNotIn(0x3BC, [self.safety.safety_a.setup.current_safety_config.rx_checks[i].msg[0].addr
                             for i in range(self.safety.get_rx_checks_len())])
    self.safety.set_controls_allowed(True)
    for gear in ("P", "D", "R", "P"):
      self._gear(gear)
      self.assertTrue(self.safety.get_controls_allowed())

  def test_one_wheel_turning_blocks_unlock(self):
    values = {f"WHEEL_SPEED_{n}": 0 for n in ("FR", "FL", "RR", "RL")} | {"WHEEL_SPEED_RL": 1}
    self._rx(self._speed_msg(0))
    self._rx(self.packer.make_can_msg_safety("WHEEL_SPEEDS", 0, values))
    self.assertFalse(self._door(self.UNLOCK))

  def test_independent_of_engagement(self):
    for allowed in (True, False):
      self.safety.set_controls_allowed(allowed)
      self._rx(self._speed_msg(10))
      self.assertTrue(self._door(self.LOCK))

  def test_nothing_else_gets_through(self):
    for speed in (0, 10):
      self._rx(self._speed_msg(speed))
      good = self.LOCK if speed else self.UNLOCK
      self.assertTrue(self._door(good))
      for i in range(8):
        for bit in range(8):
          bad = bytearray(good)
          bad[i] ^= 1 << bit
          self.assertFalse(self._door(bytes(bad)), bytes(bad).hex())
      self.assertFalse(self._door(self.LOCK[:4] + b"\x00\xc0\x00\x00"))   # both at once
      self.assertFalse(self._door(good[:7]))
      for bus in (1, 2):
        self.assertFalse(self._door(good, bus))

  def test_blocked_when_car_messages_are_missing(self):
    self._rx(self._speed_msg(0))
    self._gear("P")
    self._gear("D")
    self.assertTrue(self._door(self.UNLOCK))
    self.assertTrue(self._door(self.LOCK))
    self.safety.set_timer(3_000_000)
    self.safety.safety_tick()
    self.assertFalse(self._door(self.UNLOCK))
    self.assertFalse(self._door(self.LOCK))

  def test_blocked_without_the_flag_or_openpilot_longitudinal(self):
    try:
      for param, param_sp in ((self.EPS_SCALE, 0), (self.EPS_SCALE, ToyotaSafetyFlagsSP.LANE_ASSIST_MAIN_OFF),
                              (self.EPS_SCALE | ToyotaSafetyFlags.STOCK_LONGITUDINAL, ToyotaSafetyFlagsSP.DOOR_LOCKS),
                              (self.EPS_SCALE | ToyotaSafetyFlags.STOCK_LONGITUDINAL,
                               ToyotaSafetyFlagsSP.DOOR_LOCKS | ToyotaSafetyFlagsSP.ENHANCED_BSM),
                              (self.EPS_SCALE | ToyotaSafetyFlags.SECOC, ToyotaSafetyFlagsSP.DOOR_LOCKS)):
        self._hooks(param, param_sp)
        self._gear("P")
        self._gear("D")
        for speed, dat in ((0, self.UNLOCK), (0, self.LOCK), (10, self.LOCK)):
          self._rx(self._speed_msg(speed))
          self.assertFalse(self._door(dat), (param, param_sp))
    finally:
      self._hooks(self.SAFETY_PARAM, self._safety_param_sp)
