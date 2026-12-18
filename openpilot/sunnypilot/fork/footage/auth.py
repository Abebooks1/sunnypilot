"""PIN for the footage page: shown on the comma's screen, typed once on each phone or computer."""
import hashlib
import hmac
import secrets
import threading
import time

PIN_PARAM = "ForkFootagePin"
PIN_DIGITS = 6
COOKIE = "camry_footage"


def new_pin() -> str:
  return f"{secrets.randbelow(10 ** PIN_DIGITS):0{PIN_DIGITS}d}"


def _valid(pin) -> bool:
  return isinstance(pin, str) and len(pin) == PIN_DIGITS and pin.isdigit()


def read_pin(params) -> str | None:
  try:
    pin = params.get(PIN_PARAM)
  except Exception:
    return None
  if isinstance(pin, bytes):
    pin = pin.decode(errors="ignore")
  return pin if _valid(pin) else None


def ensure_pin(params) -> str:
  pin = read_pin(params)
  if pin is None:
    pin = new_pin()
    params.put(PIN_PARAM, pin)
  return pin


def reset_pin(params) -> str:
  pin = new_pin()
  params.put(PIN_PARAM, pin)
  return pin


def token_for(pin: str) -> str:
  """Sign-in token kept by the browser. Changing the PIN on the comma signs every browser out."""
  return hmac.new(pin.encode(), b"camry-fork-footage-v1", hashlib.sha256).hexdigest()[:40]


def token_ok(token: str | None, pin: str | None) -> bool:
  if not token or pin is None:
    return False
  return hmac.compare_digest(token, token_for(pin))


class LoginGuard:
  """Slows down PIN guessing: per address, 5 tries then a wait that doubles (1 min up to 30 min);
  across all addresses, 30 wrong PINs in 10 minutes pauses sign-in for 10 minutes."""
  PER_IP_FREE = 5
  BASE_LOCK = 60.
  MAX_LOCK = 1800.
  GLOBAL_LIMIT = 30
  GLOBAL_WINDOW = 600.

  def __init__(self, clock=time.monotonic):
    self.clock = clock
    self.lock = threading.Lock()
    self.fails: dict[str, int] = {}
    self.locked_until: dict[str, float] = {}
    self.recent: list[float] = []
    self.global_until = 0.

  def wait_seconds(self, ip: str) -> float:
    now = self.clock()
    with self.lock:
      return max(0., self.locked_until.get(ip, 0.) - now, self.global_until - now)

  def record(self, ip: str, ok: bool) -> None:
    now = self.clock()
    with self.lock:
      if ok:
        self.fails.pop(ip, None)
        self.locked_until.pop(ip, None)
        return
      n = self.fails.get(ip, 0) + 1
      self.fails[ip] = n
      if n >= self.PER_IP_FREE:
        self.locked_until[ip] = now + min(self.MAX_LOCK, self.BASE_LOCK * 2 ** (n - self.PER_IP_FREE))
      self.recent = [t for t in self.recent if now - t < self.GLOBAL_WINDOW] + [now]
      if len(self.recent) >= self.GLOBAL_LIMIT:
        self.global_until = now + self.GLOBAL_WINDOW
        self.recent.clear()
