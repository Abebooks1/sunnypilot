"""
When the footage page may answer: with the car off (offroad), or with the car on and parked (fork/park.py: gear in Park,
stopped, not engaged) while the comma isn't hot. The Camry cuts the comma's power at switch-off, so in practice the page
works in Park with the car on. The moment that stops being true, open videos are cut off and new requests are refused
until the car is back in Park.

Reads only real services and fields: carState.gearShifter/.vEgo, selfdriveState.enabled/.active,
selfdriveStateSP.mads.active, deviceState.thermalStatus, and the IsOffroad param. Missing or stale messages count as
"not parked" (fail closed).
"""
import threading
import time

from openpilot.sunnypilot.fork import park

CHECK_PERIOD = 0.1  # s
OFFROAD_READ_PERIOD = 1.0  # s, IsOffroad param


class ParkGate:
  def __init__(self, params, sm_factory=None, on_close=None):
    self.params = params
    self._sm_factory = sm_factory
    self._sm = None
    self._on_close = on_close  # called once each time the page goes from open to closed
    self.allowed = False
    self.onroad = not park.is_offroad(params)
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

    if not self.onroad:
      allowed, reason = True, "car off"
    else:
      try:
        sm = self._messages()
        sm.update(0)
        if not park.parked_idle_sm(sm):
          allowed, reason = False, "not in Park"
        elif sm.seen["deviceState"] and park.device_hot(sm["deviceState"]):
          allowed, reason = False, "comma too hot"
        else:
          allowed, reason = True, "parked"
      except Exception:
        allowed, reason = False, "no car data"

    was = self.allowed
    self.allowed, self.reason = allowed, reason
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

  def start(self) -> "ParkGate":
    # all message reading happens on the gate's own thread (the page stays closed until its first check, 0.1 s)
    self._thread = threading.Thread(target=self.run, name="park_gate", daemon=True)
    self._thread.start()
    return self

  def stop(self) -> None:
    self._stop.set()


class AlwaysOpen:
  """For tests and tools: a gate that is always open, as with the car off."""
  allowed = True
  onroad = False
  reason = "car off"
