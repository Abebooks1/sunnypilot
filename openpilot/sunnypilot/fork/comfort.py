"""
Camry fork: comfort band following (params ForkComfortLevel, ForkComfortLearn, ForkComfortReset, ForkComfortLearned).

The car ahead is measured by how hard we would have to brake if it braked firmly right now: the "comfort level", in
m/s^2. It takes in the gap, the closing speed, the lead's own braking and our speed, and the second car ahead when the
radar tracks one, so a steady 1 s gap reads calmer than a 2 s gap that's shrinking fast. Smart cruise keeps the level
inside a band:
  * tighter than the band's safe edge: it eases off or brakes,
  * inside the band: it holds its speed (no more than holding speed is asked for),
  * more relaxed than the band's relaxed edge: it closes in again, gently at first.

The band comes from a slider, ForkComfortLevel: 0 = auto (stock following: the distance button's gap), 1 relaxed to
9 tight, 5 = the band set here (or the learned band). Each step moves both edges by LEVEL_STEP.

Learning (ForkComfortLearn on): while the driver follows traffic by hand (cruise off, 15 to 80 km/h, a car ahead) the
levels they keep teach the band (25th and 85th percentile), and pressing the gas or the brake while the band drives
moves it more strongly (gas: too relaxed, brake: too tight). Off: nothing is learned, what was learned stays and is used.
ForkComfortTtc sets the time to collision under which the firmer following comes in (learning never moves it).
Raising ForkComfortReset forgets it, and the band set here is used again. The learned band moves in from the default
as driving adds up (LEARN_FULL_SAMPLES), and its safe edge can never go past SAFE_EDGE_MAX.

No planner imports, so the settings page and the driving screen can use it.
"""
import json
import math
from dataclasses import asdict, dataclass

# ---- the comfort level ----
REACTION = 0.6           # s before braking starts (the system reacts, not a person)
LEAD_FIRM_BRAKE = 3.0    # m/s^2, the car ahead braking firmly (harder if it already is)
MARGIN = 1.0             # m left between the cars at the end
LEVEL_CAP = 10.0         # m/s^2, reported when there is no room at all


def required_decel(d_rel: float, v_ego: float, v_lead: float, a_lead: float = 0.) -> float:
  """m/s^2 we would need to brake at, after REACTION, to stop behind the car ahead if it braked firmly now."""
  v_ego, v_lead = max(v_ego, 0.), max(v_lead, 0.)
  lead_brake = max(LEAD_FIRM_BRAKE, -a_lead)
  room = d_rel + v_lead ** 2 / (2 * lead_brake) - v_ego * REACTION - MARGIN
  if v_ego < 0.1:
    return 0.
  if room <= 0.:
    return LEVEL_CAP
  return min(v_ego ** 2 / (2 * room), LEVEL_CAP)


def comfort_level(radar_state, v_ego: float) -> float | None:
  """The comfort level for the cars ahead (the tighter of the first and second car), or None with no car ahead."""
  levels = []
  for name in ("leadOne", "leadTwo"):
    lead = getattr(radar_state, name, None)
    if lead is None or not getattr(lead, "present", False):
      continue
    levels.append(required_decel(float(lead.dRel), v_ego, float(lead.vLead), float(getattr(lead, "aLeadK", 0.))))
  return max(levels) if levels else None


def gap_for_level(level: float, v_ego: float) -> float | None:
  """Distance (m) at which following a car at our own speed reads this comfort level. For showing a band in seconds."""
  if level <= 0. or v_ego < 0.1:
    return None
  # v^2 / (2 room) = level, room = d + v^2/(2 b) - v r - m
  d = v_ego ** 2 / (2 * level) - v_ego ** 2 / (2 * LEAD_FIRM_BRAKE) + v_ego * REACTION + MARGIN
  return max(d, 0.)


def gap_seconds_for_level(level: float, v_ego: float) -> float | None:
  d = gap_for_level(level, v_ego)
  return None if d is None else d / v_ego


# ---- the band ----
LEVEL_AUTO, LEVEL_MIN, LEVEL_MAX, LEVEL_DEFAULT = 0, 1, 9, 5
LEVEL_STEP = 0.15                    # m/s^2 per slider step
DEFAULT_RELAXED, DEFAULT_SAFE = 2.3, 2.6   # m/s^2, the band at level 5 before anything is learned (about 1.1-1.5 s at 60 km/h)
SAFE_EDGE_MIN, SAFE_EDGE_MAX = 1.6, 3.3    # m/s^2, the safe edge stays inside this, slider included
LEARNED_SAFE_MAX = 3.2               # m/s^2, the most learning alone may move the safe edge to
MIN_WIDTH = 0.1                      # m/s^2 between the edges
SHOW_SPEED = 60 / 3.6                # m/s, the speed the page shows the band in seconds for


# Time to collision that brings in the firmer following (ForkComfortTtc), 0.1 s steps. Learning never moves it.
TTC_MIN, TTC_MAX, TTC_DEFAULT = 1.0, 10.0, 4.0   # s


def ttc_value(raw) -> float:
  try:
    v = float(raw)
  except (TypeError, ValueError):
    return TTC_DEFAULT
  if not math.isfinite(v):
    return TTC_DEFAULT
  tenths = min(max(round(v * 10), round(TTC_MIN * 10)), round(TTC_MAX * 10))
  return round(tenths / 10, 1)


def level_value(raw) -> int:
  """ForkComfortLevel as read from params -> 0 (auto) or 1..9."""
  try:
    v = int(raw)
  except (TypeError, ValueError):
    return LEVEL_DEFAULT
  if v <= LEVEL_AUTO:
    return LEVEL_AUTO
  return min(v, LEVEL_MAX)


@dataclass
class Learned:
  relaxed: float = DEFAULT_RELAXED
  safe: float = DEFAULT_SAFE
  samples: int = 0          # following samples from hand driving (2 a second)
  gas: int = 0              # gas presses while the band drove
  brake: int = 0            # brake presses while the band drove
  reset_seen: int | None = None   # ForkComfortReset value last acted on

  @property
  def minutes(self) -> float:
    return self.samples / SAMPLE_RATE / 60.

  def to_json(self) -> str:
    return json.dumps(asdict(self), separators=(",", ":"))

  @staticmethod
  def from_json(raw) -> "Learned":
    try:
      d = json.loads(raw) if raw else {}
      out = Learned()
      for k in ("relaxed", "safe"):
        if k in d and math.isfinite(float(d[k])):
          setattr(out, k, float(d[k]))
      for k in ("samples", "gas", "brake"):
        if k in d:
          setattr(out, k, max(int(d[k]), 0))
      if d.get("reset_seen") is not None:
        out.reset_seen = int(d["reset_seen"])
      out.clamp()
      return out
    except (TypeError, ValueError, json.JSONDecodeError):
      return Learned()

  def clamp(self) -> None:
    self.safe = min(max(self.safe, SAFE_EDGE_MIN), LEARNED_SAFE_MAX)
    self.relaxed = min(max(self.relaxed, SAFE_EDGE_MIN - 0.4), self.safe - MIN_WIDTH)

  @property
  def weight(self) -> float:
    """How far the learned band has replaced the default: 0 with nothing learned, 1 after LEARN_FULL_SAMPLES."""
    taught = self.samples + OVERRIDE_SAMPLES * (self.gas + self.brake)
    return min(taught / LEARN_FULL_SAMPLES, 1.)


def band_edges(level: int, learned: Learned | None) -> tuple[float, float] | None:
  """(relaxed edge, safe edge) in m/s^2 for the slider level, or None for auto."""
  if level == LEVEL_AUTO:
    return None
  w = learned.weight if learned is not None else 0.
  relaxed = DEFAULT_RELAXED + w * ((learned.relaxed if learned else DEFAULT_RELAXED) - DEFAULT_RELAXED)
  safe = DEFAULT_SAFE + w * ((learned.safe if learned else DEFAULT_SAFE) - DEFAULT_SAFE)
  shift = (level - LEVEL_DEFAULT) * LEVEL_STEP
  safe = min(max(safe + shift, SAFE_EDGE_MIN), SAFE_EDGE_MAX)
  relaxed = min(relaxed + shift, safe - MIN_WIDTH)
  return relaxed, safe


def show_band(edges: tuple[float, float] | None, v_ego: float = SHOW_SPEED) -> str:
  """The band as a steady following gap, e.g. "1.3 to 1.7 s at 60 km/h"."""
  if edges is None:
    return "auto"
  relaxed, safe = edges
  near, far = gap_seconds_for_level(safe, v_ego), gap_seconds_for_level(relaxed, v_ego)
  if near is None or far is None:
    return "--"
  return f"{near:.1f} to {far:.1f} s at {round(v_ego * 3.6)} km/h"


def learned_lines(learned: Learned, learning_on: bool) -> tuple[str, str]:
  """Two short lines for the settings page."""
  if learned.weight <= 0.:
    main = "nothing learned yet"
  else:
    main = f"learned {show_band((learned.relaxed, learned.safe))}"
  if learned.weight <= 0.:
    detail = "nothing learned yet"
  else:
    detail = f"learned: {learned.minutes:.0f} min, {learned.gas} gas, {learned.brake} brake"
  if not learning_on:
    detail += " (off)"
  return main, detail


# ---- learning ----
SAMPLE_RATE = 2.0                 # samples per second while following by hand
LEARN_MIN_SPEED, LEARN_MAX_SPEED = 15 / 3.6, 80 / 3.6   # m/s: traffic, jams and city
LEARN_MAX_GAP = 4.0               # s: farther than this isn't following
LEARN_MAX_ACCEL = 1.0             # m/s^2: steady-ish following only
LEARN_RATE = 0.004                # m/s^2 per sample (quantile step)
RELAXED_QUANTILE, SAFE_QUANTILE = 0.25, 0.85
OVERRIDE_RATE = 0.15              # share of the way an override moves an edge
OVERRIDE_MARGIN = 0.1             # m/s^2 past the level at the override
OVERRIDE_SAMPLES = 60             # an override counts like this many samples toward the learned weight
LEARN_FULL_SAMPLES = 2 * 60 * 60  # samples (about an hour of following) until the learned band is fully used
SAVE_PERIOD = 60.                 # s between saves while learning


class ComfortLearner:
  """Learns the band from hand driving and from gas / brake presses while the band drives."""
  def __init__(self, learned: Learned | None = None):
    self.learned = learned if learned is not None else Learned()
    self._sample_clock = 0.
    self._prev_gas = False
    self._prev_brake = False
    self._prev_engaged = False
    self._prev_band = False
    self.dirty = False

  def reset(self, reset_value: int) -> None:
    self.learned = Learned(reset_seen=reset_value)
    self.dirty = True

  def check_reset(self, reset_value: int) -> bool:
    """Forgets everything when ForkComfortReset was raised. The first value seen is only remembered."""
    if self.learned.reset_seen is None:
      self.learned.reset_seen = reset_value
      self.dirty = True
      return False
    if reset_value != self.learned.reset_seen:
      self.reset(reset_value)
      return True
    return False

  def update(self, dt: float, *, level: float | None, v_ego: float, a_ego: float, gap_s: float | None, engaged: bool,
             band_driving: bool, gas: bool, brake: bool) -> None:
    """One planner frame. level: comfort level now (None: no car ahead). engaged: cruise on.
    band_driving: the band was in use (a car ahead, above 15 km/h, slider not auto)."""
    L = self.learned
    if level is not None and gap_s is not None and gap_s <= LEARN_MAX_GAP:
      # gas press while the band drives: it was too relaxed for the driver
      if engaged and band_driving and gas and not self._prev_gas:
        target = level + OVERRIDE_MARGIN
        if target > L.relaxed:
          L.relaxed += OVERRIDE_RATE * (target - L.relaxed)
          L.safe = max(L.safe, L.relaxed + MIN_WIDTH)
        L.gas += 1
        L.clamp()
        self.dirty = True
      # brake press that ends the band's drive: it was too tight
      if self._prev_engaged and self._prev_band and brake and not self._prev_brake:
        target = level - OVERRIDE_MARGIN
        if target < L.safe:
          L.safe += OVERRIDE_RATE * (target - L.safe)
          L.relaxed = min(L.relaxed, L.safe - MIN_WIDTH)
        L.brake += 1
        L.clamp()
        self.dirty = True
      # following by hand in traffic
      if (not engaged and LEARN_MIN_SPEED <= v_ego <= LEARN_MAX_SPEED and abs(a_ego) <= LEARN_MAX_ACCEL and
          not brake and level < LEVEL_CAP):
        self._sample_clock += dt
        if self._sample_clock >= 1. / SAMPLE_RATE - 1e-9:
          self._sample_clock -= 1. / SAMPLE_RATE
          L.relaxed += LEARN_RATE * (RELAXED_QUANTILE - (1. if level <= L.relaxed else 0.)) * 2
          L.safe += LEARN_RATE * (SAFE_QUANTILE - (1. if level <= L.safe else 0.)) * 2
          L.samples += 1
          L.clamp()
          self.dirty = True
    self._prev_gas = gas
    self._prev_brake = brake
    self._prev_engaged = engaged
    self._prev_band = band_driving


# ---- the driving screen's time gap colour ----
BAND_INSIDE, BAND_OUTSIDE = "inside", "outside"
READOUT_MIN_SPEED = 15 / 3.6   # m/s, below this the band isn't used, so no colour


def band_state(level: float | None, edges: tuple[float, float] | None, v_ego: float) -> str | None:
  """"inside" / "outside" the comfort band for the readout's colour, or None (plain colour): auto, no car ahead or slow."""
  if edges is None or level is None or v_ego < READOUT_MIN_SPEED:
    return None
  relaxed, safe = edges
  return BAND_INSIDE if relaxed <= level <= safe else BAND_OUTSIDE


def read_settings(params) -> tuple[tuple[float, float] | None, Learned]:
  """(band edges or None for auto, learned) straight from params, for the screens."""
  learned = Learned.from_json(params.get("ForkComfortLearned"))
  return band_edges(level_value(params.get("ForkComfortLevel")), learned), learned
