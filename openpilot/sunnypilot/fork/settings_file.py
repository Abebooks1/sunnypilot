"""
Camry fork: the settings file on GitHub (camry-settings.txt at the top of the camry-custom branch).

The user edits that file in a browser; fork/remote_settingsd.py fetches it whenever the comma has internet and applies the
lines that changed. This module holds the list of settings the file may set, reads (parses and checks) the file, and
writes a fresh copy of it with the default values. It never touches anything but the fork's own setting params: the
footage PIN, the remembered cruise mode and the switch for this feature itself are not in the list, so a line naming
them is ignored.
"""
import re
from dataclasses import dataclass, field

from openpilot.sunnypilot.fork.cruise_modes import (CLASSIC_MIN_SPEED_DEFAULT, CLASSIC_MIN_SPEED_MAX, CLASSIC_MIN_SPEED_MIN,
                                                    CLASSIC_MIN_SPEED_STEP)
from openpilot.sunnypilot.fork import comfort, door_settings as doors
from openpilot.sunnypilot.fork.time_settings import (AUTO_WORD, COAST_LEAD_TIME_DEFAULT, COAST_LEAD_TIME_MAX, COAST_LEAD_TIME_MIN,
                                                     TIME_STEP, show_seconds)

# same numbers as steering.py (test_steering checks), not imported for the same reason
STEER_STRENGTH_MIN, STEER_STRENGTH_MAX, STEER_STRENGTH_STEP, STEER_STRENGTH_DEFAULT = 70, 150, 10, 100
CURVE_OFFSET_MIN, CURVE_OFFSET_MAX, CURVE_OFFSET_STEP, CURVE_OFFSET_DEFAULT = -30, 50, 10, 0

FILE_NAME = "camry-settings.txt"
SYNC_KEY = "sync"
MAX_FILE_BYTES = 64 * 1024

# fork params that are deliberately not in the file: remembered state, the footage PIN (a secret; the repo is public),
# and the switch for the settings file itself (turning it off from the file could not be undone from the file)
NOT_IN_FILE = {"ForkCruiseClassic", "ForkCruiseModeTap", "ForkFootagePin", "ForkRemoteSettings"}

TRUE_WORDS = {"on", "1", "yes", "true"}
FALSE_WORDS = {"off", "0", "no", "false"}


@dataclass(frozen=True)
class Setting:
  key: str
  label: str
  note: str
  default: bool | int | float
  words: tuple[str, ...] = ()  # INT settings picked by name: words[i] means value i
  low: int | float = 0
  high: int | float = 0
  step: int | float = 1
  unit: str = ""
  tenths: bool = False   # FLOAT setting in tenths of a second (low/high/default in seconds, step 0.1)
  zero_word: str = ""    # a word for the value 0 just below the range ("auto")

  @property
  def is_bool(self) -> bool:
    return isinstance(self.default, bool)

  def allowed(self) -> str:
    if self.is_bool:
      return "on or off"
    if self.words:
      return ", ".join(self.words)
    if self.tenths:
      span = f"{show_seconds(self.low)} to {show_seconds(self.high)}{' ' + self.unit if self.unit else ''}, steps of {TIME_STEP}"
      return f"{self.zero_word} or {span}" if self.zero_word else span
    step = f", steps of {self.step}" if self.step != 1 else ""
    span = f"{self.low} to {self.high}{' ' + self.unit if self.unit else ''}{step}"
    return f"{self.zero_word} or {span}" if self.zero_word else span

  def show(self, value: bool | int | float) -> str:
    if self.is_bool:
      return "on" if value else "off"
    if self.tenths:
      if self.zero_word and round(float(value), 1) == 0:
        return self.zero_word
      return show_seconds(value)
    if self.words and 0 <= int(value) < len(self.words):
      return self.words[int(value)]
    if self.zero_word and int(value) == 0:
      return self.zero_word
    return str(int(value))

  def coerce(self, value) -> bool | int | float:
    """A value from params or the state file in this setting's own type."""
    if self.is_bool:
      return bool(value)
    if self.tenths:
      return round(float(value), 1)
    return int(value)

  def _check_tenths(self, t: str, raw: str) -> tuple[float | None, str]:
    if self.zero_word and t == self.zero_word:
      return 0.0, ""
    for suffix in (self.unit, "seconds", "sec", "s"):
      if suffix and t.endswith(suffix):
        t = t[:-len(suffix)].strip()
    t = t.replace(",", ".")  # 1,5 written the European way
    if not re.fullmatch(r"\d+(\.\d+)?|\.\d+", t):
      return None, f"use {self.allowed()}, not '{raw}'"
    v = float(t)
    if abs(v * 10 - round(v * 10)) > 1e-6:
      return None, f"{t} is not on a step of {TIME_STEP}"
    v = round(v, 1)
    if self.zero_word and v == 0:
      return 0.0, ""
    if not self.low - 1e-9 <= v <= self.high + 1e-9:
      return None, f"{t} is outside {self.allowed()}"
    return v, ""

  def check(self, text: str) -> tuple[bool | int | float | None, str]:
    """(value, "") when the text is allowed for this setting, else (None, why)."""
    t = " ".join(text.strip().lower().split())
    if self.is_bool:
      if t in TRUE_WORDS:
        return True, ""
      if t in FALSE_WORDS:
        return False, ""
      return None, f"use on or off, not '{text.strip()}'"
    if self.tenths:
      return self._check_tenths(t, text.strip())
    if self.words:
      for i, word in enumerate(self.words):
        if t == word or t in WORD_ALIASES.get(word, ()):
          return i, ""
      if t.isdigit() and int(t) < len(self.words):
        return int(t), ""
      return None, f"use {self.allowed()}, not '{text.strip()}'"
    if self.zero_word and t in (self.zero_word, "0"):
      return 0, ""
    for suffix in (self.unit, "s", "kmh", "km/h"):
      if suffix and t.endswith(suffix):
        t = t[:-len(suffix)].strip()
    if t.startswith("+"):
      t = t[1:].strip()
    if not t.lstrip("-").isdigit():
      return None, f"use a whole number {self.allowed()}, not '{text.strip()}'"
    n = int(t)
    if not self.low <= n <= self.high:
      return None, f"{n} is outside {self.allowed()}"
    if (n - self.low) % self.step:
      return None, f"{n} is not on a step of {self.step} from {self.low}"
    return n, ""


WORD_ALIASES = {"eco+": ("eco+ coast", "eco plus", "coast"), "line": ("at the line", "at line")}


def _b(key, label, note, default=True):
  return Setting(key, label, note, default)


# same order as the camry fork page on the comma
SETTINGS: tuple[Setting, ...] = (
  _b("ForkStagedDM", "staged driver monitoring",
     "Alerts at about 90, 120 and 240 s of not watching the road; a steering press clears the alert."),
  _b("ForkSeatbeltOptional", "allow engaging with seatbelt unbuckled",
     "An unbuckled driver's belt doesn't stop steering or cruise. off = stock check."),
  _b("ForkDoorLocks", "automatic door locks",
     "Locks and unlocks the doors the way the lines below say. Turned on, it works from the next start of the car."),
  Setting("ForkDoorLockBy", "doors lock by",
          "speed: at the speed below. gear: as you shift out of Park. either: whichever comes first. off: they don't lock by themselves.",
          doors.BY_SPEED, words=doors.LOCK_BY),
  Setting("ForkDoorLockSpeed", "door locking speed", "Used with doors lock by speed or either.",
          doors.LOCK_SPEED_DEFAULT, low=doors.LOCK_SPEED_MIN, high=doors.LOCK_SPEED_MAX, step=doors.LOCK_SPEED_STEP, unit="km/h"),
  Setting("ForkDoorLockWait", "door lock wait after the shift",
          "Used with doors lock by gear or either. 0 locks at once, before the car moves.",
          0, low=0, high=doors.WAIT_MAX, unit="s"),
  Setting("ForkDoorLockGears", "gears that lock the doors", "any gear: every gear but Park. drive only: not in reverse or neutral.",
          0, words=doors.LOCK_GEARS),
  Setting("ForkDoorRelock", "doors lock again",
          "never: one lock a trip. after a door: once one was opened and closed. after a stop: each time you drive off, even if you unlocked them.",
          doors.RELOCK_DOOR, words=doors.RELOCK),
  _b("ForkDoorUnlockPark", "doors unlock in Park", "Once each time you shift into Park."),
  _b("ForkDoorUnlockBrake", "doors unlock with the parking brake",
     "When the parking brake goes on at a stop, also when the car sets it by itself.", default=False),
  _b("ForkDoorUnlockBelt", "doors unlock when you unbuckle", "When the driver's seat belt comes off at a stop.", default=False),
  _b("ForkDoorUnlockStop", "doors unlock at every stop", "Each time the car stops fully, red lights and traffic included.",
     default=False),
  Setting("ForkDoorUnlockDoor", "doors unlock when a door opens",
          "At a stop, opening the driver's door (driver) or any door (any) unlocks the others, with no wait.",
          doors.DOOR_OFF, words=doors.UNLOCK_DOOR),
  Setting("ForkDoorUnlockWait", "door unlock wait",
          "Seconds at a stop before the doors unlock, 0 = at once. Driving off cancels it.", 0, low=0, high=doors.WAIT_MAX, unit="s"),
  _b("ForkHighCruise", "top speed 180 km/h", "Raises the planning cap from 145 to 180 km/h."),
  _b("ForkCruiseModes", "smart and classic cruise",
     "No Autospeed. Smart slows for the car ahead, classic holds a steady speed. Switch with a 1 s distance button hold."),
  _b("ForkClassicMinSpeedOn", "classic minimum speed",
     "on: classic changes to smart below the speed set on the next line.", default=False),
  Setting("ForkClassicMinSpeed", "classic changes to smart below", "Used only with classic minimum speed on.",
          CLASSIC_MIN_SPEED_DEFAULT, low=CLASSIC_MIN_SPEED_MIN, high=CLASSIC_MIN_SPEED_MAX, step=CLASSIC_MIN_SPEED_STEP,
          unit="km/h"),
  _b("ForkRedLightStops", "red light stops", "In smart cruise, still stop for red lights and stop signs."),
  Setting("ForkAccelProfile", "acceleration profile", "Caps how hard the car accelerates. Braking is not changed.",
          2, words=("stock", "eco", "normal", "sport")),
  Setting("ForkDecelProfile", "braking profile",
          "How hard the car slows when you lower the set speed and nothing is ahead. eco+ mostly coasts.",
          1, words=("stock", "eco", "eco+")),
  _b("ForkHumanFollowing", "human-like following", "Follows a little closer when the car ahead pulls away."),
  _b("ForkAdaptiveFollowing", "adaptive following", "Close gap below 60 km/h, your chosen gap above 70 km/h."),
  Setting("ForkComfortLevel", "comfort band",
          "How close smart cruise follows above 15 km/h: 1 relaxed to 9 tight, 5 = your band. auto = the distance button's gap.",
          comfort.LEVEL_DEFAULT, low=comfort.LEVEL_MIN, high=comfort.LEVEL_MAX, zero_word=AUTO_WORD),
  Setting("ForkComfortTtc", "firmer below collision time",
          "Under this time to collision the band brings in the normal, firmer following. Learning never changes it.",
          comfort.TTC_DEFAULT, low=comfort.TTC_MIN, high=comfort.TTC_MAX, step=TIME_STEP, unit="s", tenths=True),
  _b("ForkComfortLearn", "learn from my traffic driving",
     "on: learns the band from your own following (cruise off, 15-80 km/h) and gas/brake presses. off: keeps what it learned."),
  Setting("ForkComfortReset", "reset learned comfort",
          "Raise this number by one to forget what the band learned; the band set on the comma is used again.",
          0, low=0, high=999999),
  _b("ForkTrafficCoast", "early coasting for traffic", "Lets off the gas early when traffic ahead is slower."),
  Setting("ForkCoastLeadTime", "coasting starts",
          "Seconds before the normal gap that the gas comes off. Used with comfort band auto (otherwise the band decides).",
          COAST_LEAD_TIME_DEFAULT, low=COAST_LEAD_TIME_MIN, high=COAST_LEAD_TIME_MAX, step=TIME_STEP, unit="s", tenths=True),
  _b("ForkNoLeadCoast", "coast when the road is clear",
     "With no car close ahead, rolls instead of braking gently near the set speed (up to 5 km/h over downhill)."),
  _b("ForkNudgeLaneKeep", "nudge-only lane keeping",
     "Cruise button off, above 20 km/h: steer only at the lane's edge. On each drive; lane button turns it off."),
  Setting("ForkNudgePoint", "nudge starts", "early: tyre about 30 cm from the line. line: about 15 cm before it. late: at the line.",
          1, words=("early", "line", "late")),
  Setting("ForkNudgeStrength", "nudge strength", "gentle follows the lane path only; firm and strong push harder.",
          1, words=("gentle", "firm", "strong")),
  Setting("ForkSteerStrength", "steering strength",
          "Torque asked for per curve, 100 = stock. Higher turns in harder; the panda's 1500 torque cap stays.",
          STEER_STRENGTH_DEFAULT, low=STEER_STRENGTH_MIN, high=STEER_STRENGTH_MAX, step=STEER_STRENGTH_STEP, unit="%"),
  _b("ForkCurveCentring", "hold lane position in curves",
     "Stops the car cutting toward the inside of curves. off = the model's own line (stock)."),
  Setting("ForkCurveOffset", "curve position",
          "cm toward the outside of curves, minus = inside, 0 = lane centre. Used only with the line above on.",
          CURVE_OFFSET_DEFAULT, low=CURVE_OFFSET_MIN, high=CURVE_OFFSET_MAX, step=CURVE_OFFSET_STEP, unit="cm"),
  _b("ForkBrakeGlow", "brake glow", "Red glow along the bottom of the screen while braking."),
  _b("ForkCruiseModeDisplay", "cruise mode on driving screen", "SMART or CLASSIC in the bottom-left corner."),
  _b("ForkRadarDistance", "radar distance on driving screen", "Radar distance to the car ahead, bottom-right."),
  _b("ForkTimeGap", "time gap on driving screen", "Radar time gap in the left column, in place of the distance bars."),
  _b("ForkLeadSpeed", "car-ahead speed on driving screen", "Radar speed of the car ahead in the left column."),
  _b("ForkPhoneView", "driving view on phone", "The opview app on the same Wi-Fi or hotspot shows the road camera."),
  _b("ForkFootagePage", "footage page", "Drives on a phone or computer on the same Wi-Fi or hotspot, in every gear."),
  _b("ForkCabinCamLocalOnly", "keep cabin video on device", "Driver camera video is never uploaded."),
  _b("ForkCodeUpdates", "fork updates on the driving screen",
     "New camry-custom builds download by themselves; the screen asks once parked or at next start."),
)
BY_KEY = {s.key: s for s in SETTINGS}


@dataclass
class ParsedFile:
  values: dict[str, bool | int | float] = field(default_factory=dict)
  sync: int | None = None
  rejected: list[tuple[int, str, str]] = field(default_factory=list)  # (line number, name, why)
  ignored: list[tuple[int, str]] = field(default_factory=list)  # (line number, name) not a setting in the list


def parse(text: str) -> ParsedFile:
  """Reads the settings file. Every line is 'name = value'; '#' starts a comment. Bad lines are reported, never applied;
  the rest of the file still counts. A name given twice is rejected both times."""
  out = ParsedFile()
  seen_at: dict[str, int] = {}
  twice: set[str] = set()
  for number, raw in enumerate(text.splitlines(), start=1):
    line = raw.split("#", 1)[0].strip()
    if not line:
      continue
    if "=" not in line:
      out.rejected.append((number, line[:40], "no '=' on this line"))
      continue
    name, value = (part.strip() for part in line.split("=", 1))
    if name.lower() == SYNC_KEY:
      v = value.strip()
      if v.lstrip("-").isdigit():
        out.sync = int(v)
      else:
        out.rejected.append((number, SYNC_KEY, f"use a whole number, not '{v}'"))
      continue
    setting = BY_KEY.get(name)
    if setting is None:
      out.ignored.append((number, name[:40]))
      continue
    if name in seen_at:
      twice.add(name)
      out.rejected.append((number, name, f"also set on line {seen_at[name]}"))
      continue
    seen_at[name] = number
    checked, why = setting.check(value)
    if checked is None:
      out.rejected.append((number, name, why))
    else:
      out.values[name] = checked
  for name in twice:
    out.values.pop(name, None)
    first = seen_at[name]
    out.rejected.append((first, name, "set more than once"))
  out.rejected.sort()
  return out


HEADER = """\
# Camry fork settings
#
# Change a value after the '=' and commit. Whenever your comma has internet it checks this file every few minutes.
# When lines have changed, the comma's driving screen lists them and asks: "install now" or "at next start".
# Nothing changes until you tap one.
#   - install now: every changed line goes in at once, in any gear, driving or not
#   - at next start: the same, the next time you start the car
# Only lines you change here are offered, so changes you make on the comma's screen or in sunnylink stay until you
# change that line here. To offer every line in this file once, even unchanged ones, raise the number after 'sync'.
# The camry fork page on the comma shows when it last checked and any line it couldn't use.
# Lines starting with # are notes and can be anything.

sync = 0
"""


def render(values: dict[str, bool | int | float] | None = None) -> str:
  """The settings file with the given values (defaults for anything not given)."""
  values = values or {}
  parts = [HEADER]
  for s in SETTINGS:
    parts.append(f"\n# {s.label}: {s.allowed()}. Default {s.show(s.default)}.\n# {s.note}\n" +
                 f"{s.key} = {s.show(values.get(s.key, s.default))}\n")
  return "".join(parts)
