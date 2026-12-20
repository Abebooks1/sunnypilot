"""
Camry fork: chimes for nudge-only lane keeping (param ForkNudgeLaneKeep).

In nudge-only mode (MADS lane keeping on, cruise main button fully off) the comma steers only in short nudges
of at most 5 s, like the Camry's own lane keeping assist, so driver monitoring does not count
distraction there (see selfdrive/monitoring/policy.py). Instead:

- each nudge starts with a soft chime and a small "Lane Keep" cue, and
- NUDGES_FOR_WARNING nudges within WINDOW seconds bring up a "Drifting: Stay Alert" warning,
  at most once every WARNING_COOLDOWN seconds.

With the cruise main button on (set speed or not), or with the nudge toggle off, nothing here runs and monitoring works as usual.
"""
from collections import deque

NUDGES_FOR_WARNING = 3
WINDOW = 60.            # s
WARNING_COOLDOWN = 60.  # s between drift warnings

CHIME = "chime"
DRIFTING = "drifting"


class NudgeAlerts:
  def __init__(self):
    self._starts: deque[float] = deque()
    self._prev_active = False
    self._last_warning = -WARNING_COOLDOWN

  def reset(self) -> None:
    self._starts.clear()
    self._prev_active = False

  def update(self, nudge_mode: bool, lat_active: bool, now: float) -> str | None:
    """nudge_mode: nudge-only lane keeping is in charge of steering this frame.
    lat_active: the comma is steering this frame (a nudge, in nudge mode).

    Returns CHIME when a nudge starts, DRIFTING when that start is the third within WINDOW, else None.
    """
    if not nudge_mode:
      self.reset()
      return None

    started = lat_active and not self._prev_active
    self._prev_active = lat_active
    if not started:
      return None

    while self._starts and now - self._starts[0] > WINDOW:
      self._starts.popleft()
    self._starts.append(now)

    if len(self._starts) >= NUDGES_FOR_WARNING and now - self._last_warning >= WARNING_COOLDOWN:
      self._last_warning = now
      self._starts.clear()
      return DRIFTING
    return CHIME
