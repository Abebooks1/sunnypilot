"""Cached reads of the fork's params, refreshed every few seconds so hot loops don't hit disk."""
import time

from openpilot.common.params import Params

REFRESH_PERIOD = 3.  # seconds


class ForkParams:
  def __init__(self, bool_keys=(), int_keys=(), params: Params | None = None):
    self.params = params if params is not None else Params()
    self.bool_keys = tuple(bool_keys)
    self.int_keys = tuple(int_keys)
    self.values: dict[str, bool | int] = {}
    self._last_read = -REFRESH_PERIOD
    self.refresh(force=True)

  def refresh(self, force: bool = False) -> None:
    now = time.monotonic()
    if not force and now - self._last_read < REFRESH_PERIOD:
      return
    self._last_read = now
    for k in self.bool_keys:
      self.values[k] = self.params.get_bool(k)
    for k in self.int_keys:
      try:
        self.values[k] = int(self.params.get(k) or 0)
      except (TypeError, ValueError):
        self.values[k] = 0

  def __getitem__(self, key):
    self.refresh()
    return self.values[key]
