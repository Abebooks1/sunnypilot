"""
What the car is doing, for the footage page. The page answers in every gear (user, 24 Dec: "make the dashcam viewer work
on all gears instead of just on park"). The car's state only decides how gently it works:

- driving: car on and not parked (fork/park.py), or no fresh car data. Smallest share of the comma (server.py DRIVING_*).
- onroad: the car is on. A few videos at a time and capped speed, also in Park.
- car off: no limits.

The one thing that closes the page is a comma that is too hot (deviceState.thermalStatus overheated or critical, where
openpilot itself warns): open videos are cut off and new requests refused until it has cooled down.

Reads only real services and fields: carState.gearShifter/.vEgo, selfdriveState.enabled/.active,
selfdriveStateSP.mads.active, deviceState.thermalStatus, and the IsOffroad param.
"""
import threading
import time

from openpilot.sunnypilot.fork import park

CHECK_PERIOD = 0.1  # s
OFFROAD_READ_PERIOD = 1.0  # s, IsOffroad param


class CarGate:
  def __init__(self, params, sm_factory=None, on_close=None):
    self.params = params
    self._sm_factory = sm_factory
    self._sm = None
    self._on_close = on_close  # called once each time the page goes from open to closed
    self.allowed = True
    self.onroad = not park.is_offroad(params)
    self.driving = self.onroad  # until the first check: assume the car is moving
    self.reason = "starting"
    self._offroad_read_at = -1e9
    self._thread: threading.Thread | None = None
    self._stop = threading.Event()

  def _messages(self):
    if self._sm is None:
      factory = self._sm_factory
      if factory is None:
        import openpilot.cereal.messaging as messaging
        factory = messaging.SubMaster
      self._sm = factory([*park.PARK_SERVICES, "deviceState"])
    return self._sm

  def step(self, now: float | None = None) -> bool:
    now = time.monotonic() if now is None else now
    if now - self._offroad_read_at >= OFFROAD_READ_PERIOD:
      self._offroad_read_at = now
      self.onroad = not park.is_offroad(self.params)

    allowed, driving, reason = True, False, "car off"
    if self.onroad:
      try:
        sm = self._messages()
        sm.update(0)
        driving = not park.parked_idle_sm(sm)
        reason = "driving" if driving else "parked"
        if sm.seen["deviceState"] and park.device_hot(sm["deviceState"]):
          allowed, reason = False, "comma too hot"
      except Exception:
        allowed, driving, reason = True, True, "no car data"

    was = self.allowed
    self.allowed, self.driving, self.reason = allowed, driving, reason
    if was and not allowed and self._on_close is not None:
      try:
        self._on_close()
      except Exception:
        pass
    return allowed

  def run(self) -> None:
    while not self._stop.is_set():
      self.step()
      self._stop.wait(CHECK_PERIOD)

  def start(self) -> "CarGate":
    # all message reading happens on the gate's own thread
    self._thread = threading.Thread(target=self.run, name="car_gate", daemon=True)
    self._thread.start()
    return self

  def stop(self) -> None:
    self._stop.set()


class AlwaysOpen:
  """For tests and tools: as with the car off."""
  allowed = True
  onroad = False
  driving = False
  reason = "car off"
