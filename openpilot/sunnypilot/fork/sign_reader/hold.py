"""
Camry fork sign reader: keep the latest speed limit sign the camera read, for display only.

The model's speedLimit output (m/s, 0 when it has no sign) is already its own settled reading. The screen keeps the
newest sign until a different one is read, so it shows the last posted limit whether or not cruise is on. A changed value
has to be read again at least STABLE_TIME after it was first read (gaps with no reading in between are fine, within
CANDIDATE_TIMEOUT) before it replaces the shown sign, so a one-frame misread never shows.
Nothing here feeds the planner or cruise.
"""
from openpilot.common.constants import CV

MIN_LIMIT = 5 * CV.KPH_TO_MS      # below this, treat as no sign
MAX_LIMIT = 200 * CV.KPH_TO_MS
STABLE_TIME = 0.3                 # s between first and confirming reading
CANDIDATE_TIMEOUT = 3.0           # s a first reading waits for its confirmation
SAME_KPH = 1                      # readings within 1 km/h are the same sign


def to_kph(limit_ms: float) -> int:
  return int(round(limit_ms * CV.MS_TO_KPH))


def to_mph(limit_ms: float) -> int:
  return int(round(limit_ms * CV.MS_TO_MPH))


SIGN_AGREEMENT_SHOW = 0.6   # model's own candidate shown when it's this sure, even if it didn't post it


MS_TO_MPH = 2.2369363


def as_kph_sign(limit_ms: float) -> float:
  """Kuwait signs carry a bare number in km/h (round, white, red ring). If the model's m/s value only makes sense as a
  number read in mph (US-style), take that number as km/h instead. Speed limit signs are multiples of 5."""
  kph, mph = limit_ms * 3.6, limit_ms * MS_TO_MPH
  near5 = lambda v: abs(v - 5 * round(v / 5)) < 0.6  # noqa: E731
  if limit_ms <= 0 or near5(kph) or not near5(mph):
    return limit_ms
  return 5 * round(mph / 5) / 3.6


def display_limit(outputs: dict, state) -> tuple[float, str]:
  """(limit m/s, source) to feed SignHold from one model run.

  FrogPilot's model posts speedLimit only once it's settled, partly from map data that sunnypilot doesn't give it
  (FrogPilot's mapdOut). Its live candidate signSpeedLimit with signAgreement (0-1) is used when nothing is posted, so
  a clearly read sign still shows. Display only either way.
  """
  def get(name: str) -> float:
    return float(state[outputs[name]]) if name in outputs else 0.

  posted = get("speedLimit")
  if posted >= MIN_LIMIT:
    return as_kph_sign(posted), "posted"
  if get("signAgreement") >= SIGN_AGREEMENT_SHOW and get("signSpeedLimit") >= MIN_LIMIT:
    return as_kph_sign(get("signSpeedLimit")), "candidate"
  return 0., ""


class SignHold:
  def __init__(self):
    self.shown_ms = 0.            # 0 = no sign read yet this drive
    self.candidate_ms = 0.
    self.candidate_since = 0.
    self.signs_read = 0
    self.seen_at = 0.             # time.monotonic() the shown sign was last read (again); the map fallback compares it

  def update(self, limit_ms: float, now: float) -> bool:
    """Feed one model reading. Returns True when the shown sign changed."""
    if self.candidate_ms and now - self.candidate_since > CANDIDATE_TIMEOUT:
      self.candidate_ms = 0.
    if not (MIN_LIMIT <= limit_ms <= MAX_LIMIT):
      return False

    if self.shown_ms and abs(to_kph(limit_ms) - to_kph(self.shown_ms)) <= SAME_KPH:
      self.candidate_ms = 0.
      self.seen_at = now
      return False

    if not self.candidate_ms or abs(to_kph(limit_ms) - to_kph(self.candidate_ms)) > SAME_KPH:
      self.candidate_ms, self.candidate_since = limit_ms, now
      return False

    if now - self.candidate_since >= STABLE_TIME:
      self.shown_ms, self.candidate_ms = self.candidate_ms, 0.
      self.signs_read += 1
      self.seen_at = now
      return True
    return False

  def state(self, now: float) -> dict:
    return {
      "running": True,
      "updated": now,  # time.monotonic(), comparable across processes
      "limit_ms": self.shown_ms,
      "kph": to_kph(self.shown_ms) if self.shown_ms else 0,
      "mph": to_mph(self.shown_ms) if self.shown_ms else 0,
      "signs_read": self.signs_read,
      "seen": self.seen_at,
    }
