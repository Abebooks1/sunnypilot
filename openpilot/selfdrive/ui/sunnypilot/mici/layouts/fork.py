"""
Camry fork settings page for the comma four screen.

Holds the device heat panel and the fork's own toggles. Every toggle here
is a plain param; turning one off returns that part to stock sunnypilot.
"""
import json
import time

import raylib_nb as rl

from openpilot.common.params import Params
from openpilot.selfdrive.ui.mici.widgets.button import BigButton, BigParamControl, BigMultiParamToggle
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.sunnypilot.fork.footage import auth as footage_auth
from openpilot.sunnypilot.fork.footage.net import page_url
from openpilot.sunnypilot.fork.cruise_modes import (CLASSIC_MIN_SPEED_DEFAULT, CLASSIC_MIN_SPEED_MAX, CLASSIC_MIN_SPEED_MIN,
                                                    CLASSIC_MIN_SPEED_STEP)
from openpilot.sunnypilot.fork import comfort, door_settings as doors, time_settings
from openpilot.sunnypilot.fork.time_settings import COAST_LEAD_TIME_DEFAULT, COAST_LEAD_TIME_MAX, COAST_LEAD_TIME_MIN
from openpilot.sunnypilot.fork.steering import (CURVE_OFFSET_DEFAULT, CURVE_OFFSET_MAX, CURVE_OFFSET_MIN, CURVE_OFFSET_STEP,
                                                STEER_STRENGTH_DEFAULT, STEER_STRENGTH_MAX, STEER_STRENGTH_MIN, STEER_STRENGTH_STEP)
from openpilot.sunnypilot.fork import code_update, code_updated, remote_settingsd
from openpilot.sunnypilot.fork.thermal import heat_summary
from openpilot.system.ui.lib.application import FontWeight, TextAlignment, TextAlignmentVertical
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.label import UnifiedLabel
from openpilot.system.ui.widgets.scroller import NavScroller


def _heat_lines() -> tuple[str, str]:
  if not ui_state.sm.valid['deviceState']:
    return "no reading", ""
  s = heat_summary(ui_state.sm['deviceState'])
  return f"{s.max_c:.0f}°C {s.status}", f"cpu {s.cpu_c:.0f}  gpu {s.gpu_c:.0f}  memory {s.memory_c:.0f} °C"


def _curve_offset_text(value: int) -> str:
  if value == 0:
    return "lane centre"
  return f"{abs(value)} cm {'out' if value > 0 else 'in'}"


def _unlocked() -> bool:
  # driving settings on this page change in every gear, moving or engaged too (user, 23 Dec; was Park only, 2f61d07).
  # A change reaches the car within about 3 s (ForkParams refresh). sunnylink and camry-settings.txt also apply them in
  # every gear now.
  return True


class HeatInfo(Widget):
  """Live device temperatures, read from deviceState every frame."""
  def __init__(self):
    super().__init__()
    self.set_rect(rl.Rectangle(0, 0, 420, 180))
    header_color = rl.Color(255, 255, 255, int(255 * 0.9))
    sub_color = rl.Color(255, 255, 255, int(255 * 0.9 * 0.65))
    max_width = int(self._rect.width - 20)
    self._header = UnifiedLabel("device heat", 48, max_width=max_width, text_color=header_color, font_weight=FontWeight.DISPLAY)
    self._main = UnifiedLabel(lambda: _heat_lines()[0], 40, max_width=max_width, text_color=header_color,
                              font_weight=FontWeight.SEMI_BOLD)
    self._detail = UnifiedLabel(lambda: _heat_lines()[1], 28, max_width=max_width, text_color=sub_color,
                                font_weight=FontWeight.ROMAN)

  def _render(self, _):
    self._header.set_position(self._rect.x + 20, self._rect.y - 10)
    self._header.render()
    self._main.set_position(self._rect.x + 20, self._rect.y + 60)
    self._main.render()
    self._detail.set_position(self._rect.x + 20, self._rect.y + 120)
    self._detail.render()


class FootageInfo(Widget):
  """Where to open the footage page ("ForkFootagePage") and its PIN ("ForkFootagePin")."""
  def __init__(self):
    super().__init__()
    self.set_rect(rl.Rectangle(0, 0, 420, 180))
    self._params = Params()
    self._lines = ("", "")
    self._read_at = -1e9
    header_color = rl.Color(255, 255, 255, int(255 * 0.9))
    sub_color = rl.Color(255, 255, 255, int(255 * 0.9 * 0.65))
    max_width = int(self._rect.width - 20)
    self._header = UnifiedLabel("footage page", 48, max_width=max_width, text_color=header_color, font_weight=FontWeight.DISPLAY)
    self._main = UnifiedLabel(lambda: self._read()[0], 34, max_width=max_width, text_color=header_color, font_weight=FontWeight.SEMI_BOLD)
    self._detail = UnifiedLabel(lambda: self._read()[1], 34, max_width=max_width, text_color=sub_color, font_weight=FontWeight.SEMI_BOLD)

  def _read(self) -> tuple[str, str]:
    now = time.monotonic()
    if now - self._read_at > 2:
      self._read_at = now
      if not self._params.get_bool("ForkFootagePage"):
        self._lines = ("turned off", "toggle is below")
      else:
        try:
          pin = footage_auth.ensure_pin(self._params)
        except Exception:
          pin = "not set (storage full?)"
        url = page_url()
        main = url.removeprefix("http://") if url else "join Wi-Fi or a hotspot"
        self._lines = (main, f"PIN {pin}")
    return self._lines

  def refresh(self):
    self._read_at = -1e9

  def _render(self, _):
    self._header.set_position(self._rect.x + 20, self._rect.y - 10)
    self._header.render()
    self._main.set_position(self._rect.x + 20, self._rect.y + 60)
    self._main.render()
    self._detail.set_position(self._rect.x + 20, self._rect.y + 120)
    self._detail.render()


class RemoteSettingsInfo(Widget):
  """Status of camry-settings.txt on GitHub ("ForkRemoteSettings"): when it was last checked and what it did."""
  def __init__(self):
    super().__init__()
    self.set_rect(rl.Rectangle(0, 0, 420, 180))
    self._params = Params()
    self._lines = ("", "")
    self._read_at = -1e9
    header_color = rl.Color(255, 255, 255, int(255 * 0.9))
    sub_color = rl.Color(255, 255, 255, int(255 * 0.9 * 0.65))
    max_width = int(self._rect.width - 20)
    self._header = UnifiedLabel("settings from GitHub", 48, max_width=max_width, text_color=header_color,
                                font_weight=FontWeight.DISPLAY)
    self._main = UnifiedLabel(lambda: self._read()[0], 30, max_width=max_width, text_color=header_color, font_weight=FontWeight.SEMI_BOLD)
    self._detail = UnifiedLabel(lambda: self._read()[1], 30, max_width=max_width, text_color=sub_color, font_weight=FontWeight.SEMI_BOLD)

  def _read(self) -> tuple[str, str]:
    now = time.monotonic()
    if now - self._read_at > 2:
      self._read_at = now
      try:
        raw = self._params.get(remote_settingsd.STATE_PARAM)
        state = json.loads(raw) if raw else {}
      except Exception:
        state = {}
      self._lines = remote_settingsd.status_lines(state, time.time(),  # noqa: TID251  (wall clock: the check time is saved across restarts)
                                                    self._params.get_bool(remote_settingsd.PARAM))
    return self._lines

  def refresh(self):
    self._read_at = -1e9

  def _render(self, _):
    self._header.set_position(self._rect.x + 20, self._rect.y - 10)
    self._header.render()
    self._main.set_position(self._rect.x + 20, self._rect.y + 60)
    self._main.render()
    self._detail.set_position(self._rect.x + 20, self._rect.y + 120)
    self._detail.render()


class CodeUpdateInfo(RemoteSettingsInfo):
  """Status of new fork builds ("ForkCodeUpdates"): the build on the comma, the last check, and what waits."""
  def __init__(self):
    super().__init__()
    self._header.set_text("fork updates")

  def _read(self) -> tuple[str, str]:
    now = time.monotonic()
    if now - self._read_at > 2:
      self._read_at = now
      try:
        raw = self._params.get(code_updated.STATE_PARAM)
        state = json.loads(raw) if raw else {}
      except Exception:
        state = {}
      self._lines = code_update.status_lines(state, time.time(),  # noqa: TID251  (wall clock: the check time is saved across restarts)
                                             self._params.get_bool(code_updated.PARAM))
    return self._lines


class StepParamButton(BigButton):
  """A number setting: each tap moves one step up, and past the top it wraps to the bottom (like a slider in steps)."""
  def __init__(self, text: str, param: str, low: int, high: int, step: int, default: int, unit: str, *, description: str = "",
               fmt=None):
    super().__init__(text, "", description=description)
    self._param = param
    self._low, self._high, self._step, self._default = low, high, step, default
    self._unit = unit
    self._fmt = fmt if fmt is not None else (lambda value: f"{value} {self._unit}")
    self._params = Params()
    self._load_value()

  def _read(self) -> int:
    try:
      value = int(self._params.get(self._param))
    except (TypeError, ValueError):
      value = self._default
    if (value - self._low) % self._step:
      value = self._default
    return min(max(value, self._low), self._high)

  def _load_value(self):
    self.set_value(self._fmt(self._read()))

  def _handle_mouse_release(self, mouse_pos):
    super()._handle_mouse_release(mouse_pos)
    value = self._read() + self._step
    if value > self._high:
      value = self._low
    self._params.put(self._param, value)
    self.set_value(self._fmt(value))


class UpDownParamButton(StepParamButton):
  """A number setting with one step per tap: the right half raises it, the left half lowers it. It stops at the ends."""
  def _handle_mouse_release(self, mouse_pos):
    BigButton._handle_mouse_release(self, mouse_pos)
    up = (mouse_pos.x - self._rect.x) / max(self._rect.width, 1.0) >= 0.5
    value = min(max(self._read() + (self._step if up else -self._step), self._low), self._high)
    self._params.put(self._param, value)
    self.set_value(self._fmt(value))


class TenthsParamButton(BigButton):
  """A time setting in tenths of a second (FLOAT param), set like a slider in steps: a tap on the right half raises it,
  a tap on the left half lowers it; 0.1 s near the middle, 1 s on the outer quarters. It stops at the ends (no wrap).
  With an auto word, one step below the lowest value is "auto" (param value 0)."""
  SIDE = 44

  def __init__(self, text: str, param: str, low: float, high: float, default: float, unit: str, *, description: str = "",
               auto_word: str = "", fmt=None, on_change=None):
    super().__init__(text, "", description=description)
    self._on_change = on_change
    self.current = default
    self._param = param
    self._low, self._high, self._default = low, high, default
    self._unit = unit
    self._auto_word = auto_word
    self._fmt = fmt if fmt is not None else (lambda value: f"{time_settings.show_seconds(value)} {self._unit}")
    self._sub_label.set_alignment(TextAlignment.CENTER)
    marker_color = rl.Color(255, 255, 255, int(255 * 0.75))
    self._minus = UnifiedLabel("-", font_size=48, font_weight=FontWeight.BOLD, text_color=marker_color,
                               alignment=TextAlignment.LEFT, alignment_vertical=TextAlignmentVertical.BOTTOM)
    self._plus = UnifiedLabel("+", font_size=48, font_weight=FontWeight.BOLD, text_color=marker_color,
                              alignment=TextAlignment.RIGHT, alignment_vertical=TextAlignmentVertical.BOTTOM)
    self._params = Params()
    self._load_value()

  def _read(self) -> float:
    """Seconds on the 0.1 s grid; 0.0 means auto (only with an auto word)."""
    try:
      value = self._params.get(self._param)
    except Exception:
      value = None
    if self._auto_word:
      gap = time_settings.follow_gap(value)
      return 0.0 if gap is None else gap
    try:
      return time_settings.snap(float(value), self._low, self._high)
    except (TypeError, ValueError):
      return self._default

  def _show(self, value: float) -> str:
    return self._auto_word if self._auto_word and value == 0.0 else self._fmt(value)

  def _load_value(self):
    self.current = self._read()
    self.set_value(self._show(self.current))

  def _handle_mouse_release(self, mouse_pos):
    super()._handle_mouse_release(mouse_pos)
    width = max(self._rect.width, 1.0)
    value = time_settings.tap_step(self._read(), (mouse_pos.x - self._rect.x) / width, self._low, self._high,
                                   auto=bool(self._auto_word))
    self._params.put(self._param, float(value))
    self.current = value
    self.set_value(self._show(value))
    if self._on_change is not None:
      self._on_change()

  def _draw_subtitle(self, rect: rl.Rectangle):
    color = rl.Color(255, 255, 255, int(255 * (0.75 if self.enabled else 0.3)))
    self._minus.set_text_color(color)
    self._plus.set_text_color(color)
    self._minus.render(rl.Rectangle(rect.x, rect.y, self.SIDE, rect.height))
    self._plus.render(rl.Rectangle(rect.x + rect.width - self.SIDE, rect.y, self.SIDE, rect.height))
    self._sub_label.render(rl.Rectangle(rect.x + self.SIDE, rect.y, rect.width - 2 * self.SIDE, rect.height))


class LevelParamButton(BigButton):
  """A whole-number setting with "auto" one step below the lowest: tap the right half to raise, the left half to lower."""
  NAMES = {1: "1 relaxed", 5: "5 your band", 9: "9 tight"}

  def __init__(self, text: str, param: str, low: int, high: int, default: int, *, description: str = "", on_change=None):
    super().__init__(text, "", description=description)
    self._param, self._low, self._high, self._default = param, low, high, default
    self._on_change = on_change
    self._params = Params()
    self.current = default
    self._load_value()

  def _read(self) -> int:
    try:
      return comfort.level_value(self._params.get(self._param))
    except Exception:
      return self._default

  def _show(self, value: int) -> str:
    return time_settings.AUTO_WORD if value == 0 else self.NAMES.get(value, str(value))

  def _load_value(self):
    self.current = self._read()
    self.set_value(self._show(self.current))

  def _handle_mouse_release(self, mouse_pos):
    super()._handle_mouse_release(mouse_pos)
    up = (mouse_pos.x - self._rect.x) / max(self._rect.width, 1.0) >= 0.5
    value = min(self.current + 1, self._high) if up else max(self.current - 1, 0)
    if up and self.current == 0:
      value = self._low
    self._params.put(self._param, int(value))
    self.current = value
    self.set_value(self._show(value))
    if self._on_change is not None:
      self._on_change()


class ComfortInfo(RemoteSettingsInfo):
  """The comfort band in seconds at 100 km/h, and what learning has found and from how much driving."""
  def __init__(self):
    super().__init__()
    self._header.set_text("comfort band")
    self._pending_reset = False

  def refresh(self, pending_reset: bool = False):
    self._pending_reset = pending_reset or self._pending_reset
    self._read_at = -1e9

  def _read(self) -> tuple[str, str]:
    now = time.monotonic()
    if now - self._read_at > 2:
      self._read_at = now
      try:
        edges, learned = comfort.read_settings(self._params)
        if self._pending_reset and learned.reset_seen == int(self._params.get("ForkComfortReset") or 0):
          self._pending_reset = False
        main = "auto: distance button gap" if edges is None else f"now {comfort.show_band(edges)}"
        if self._pending_reset:
          detail = "reset asked: forgets within seconds with the car on"
        else:
          detail = comfort.learned_lines(learned, self._params.get_bool("ForkComfortLearn"))[1]
      except Exception:
        main, detail = "no reading", ""
      self._lines = (main, detail)
    return self._lines


class ForkLayoutMici(NavScroller):
  def __init__(self):
    super().__init__()

    def toggle(text, param, description, offroad_only=False):
      control = BigParamControl(text, param, description=description)
      if offroad_only:
        # driving behaviour: kept behind _unlocked (now always open) so a lock can come back in one place
        control.set_enabled(_unlocked)
      return control

    self._toggles: list[BigParamControl] = [
      toggle("staged driver monitoring", "ForkStagedDM",
             "Alerts at about 90, 120 and 240 s of not watching the road, with no hands-on-wheel fallback.\n" +
             "A steering press clears the alert. Changes take effect at once.", offroad_only=True),
      toggle("top speed 180 km/h", "ForkHighCruise",
             "Raises the planning cap from 145 to 180 km/h. The model is untested above 145 km/h.", offroad_only=True),
      toggle("smart and classic cruise", "ForkCruiseModes",
             "No Autospeed. Smart cruise slows for the car ahead; classic holds a steady speed, you handle traffic ahead.\n" +
             "Hold the distance button 1 s (cruise button on or off), or tap the mode on the driving screen, to switch. Kept.",
             offroad_only=True),
      toggle("red light stops", "ForkRedLightStops",
             "In smart cruise, still stop for red lights and stop signs when no car is ahead.", offroad_only=True),
      toggle("human-like following", "ForkHumanFollowing",
             "Follows a little closer when the car ahead pulls away or traffic is slow.", offroad_only=True),
      toggle("adaptive following", "ForkAdaptiveFollowing",
             "Uses the close following gap below 60 km/h and goes back to your chosen gap above 70 km/h.", offroad_only=True),
      toggle("early coasting for traffic", "ForkTrafficCoast",
             "Lets off the gas early when traffic ahead is slower, then brakes gently and evenly.\n" +
             "After a cut-in it rolls with no gas until the gap is back. Stock braking takes over when it gets tight.",
             offroad_only=True),
      toggle("coast when the road is clear", "ForkNoLeadCoast",
             "With no car close ahead, rolls instead of braking gently near the set speed.\n" +
             "May run up to 5 km/h over the set speed downhill, then brakes as normal. Cars ahead keep normal braking.",
             offroad_only=True),
      toggle("nudge-only lane keeping", "ForkNudgeLaneKeep",
             "Cruise button off, above 20 km/h: at the lane's edge it steers you back and holds the centre a few seconds.\n" +
             "On by default each drive; the lane assist button turns it off or on. Cruise button on: full centring.", offroad_only=True),
      toggle("brake glow", "ForkBrakeGlow", "Red glow along the bottom of the screen while braking."),
      toggle("cruise mode on driving screen", "ForkCruiseModeDisplay",
             "Shows SMART or CLASSIC (amber) in the bottom-left corner, dim with the cruise button off. Tap it to switch.\n" +
             "A bar fills while you hold the distance button; the mode lights up briefly when it switches."),
      toggle("radar distance on driving screen", "ForkRadarDistance",
             "Shows the distance to the car ahead in the bottom-right corner, as the car's own radar measures it.\n" +
             "Only radar figures are shown: with no radar target ahead it reads --, never a camera estimate."),
      toggle("time gap on driving screen", "ForkTimeGap",
             "Shows the time gap to the car ahead in seconds in the left column, in place of the distance bars,\n" +
             "from the car's own radar and your speed. With no radar target ahead, or when stopped, it reads --."),
      toggle("car-ahead speed on driving screen", "ForkLeadSpeed",
             "Shows the speed of the car ahead in the left column, as the car's own radar measures it.\n" +
             "Only radar figures: with no radar target ahead it reads --, never a camera estimate."),
      toggle("driving view on phone", "ForkPhoneView",
             "Lets the opview app on a phone on the same Wi-Fi or hotspot show the road camera and driving overlay.\n" +
             "View only: no driver camera, no microphone, nothing can be sent to the car. Adds some heat while a phone watches.",
             offroad_only=True),
      toggle("footage page", "ForkFootagePage",
             "In every gear, open the address above on a phone or computer on the same Wi-Fi or hotspot to watch drives,\n" +
             "save clips as MP4, keep clips and delete drives. Asks for the PIN. The minute being recorded shows once it's saved."),
      toggle("keep cabin video on device", "ForkCabinCamLocalOnly",
             "Driver camera video is never uploaded or sent as a clip, even when recorded.\n" +
             "The footage page doesn't show it either while this is on."),
    ]
    self._seatbelt_toggle = toggle("allow engaging with seatbelt unbuckled", "ForkSeatbeltOptional",
                                   "Like the car's own cruise and lane tracing: an unbuckled driver's belt doesn't stop steering or cruise\n" +
                                   "from engaging or switch them off, and no seatbelt message shows. Off: stock check, which says why it blocks.",
                                   offroad_only=True)
    self._door_toggle = toggle("automatic door locks", "ForkDoorLocks",
                               "Locks and unlocks the doors the way the next cards say. Your own lock buttons always work.\n" +
                               "Turned on, it works from the next start of the car. The other door settings work at once.")
    self._door_lock_by = BigMultiParamToggle("doors lock by", "ForkDoorLockBy", list(doors.LOCK_BY),
                                             description="speed: at the speed on the next card. gear: as you shift out of Park.\n" +
                                                         "either: whichever comes first. off: they don't lock by themselves.")
    self._door_lock_speed = UpDownParamButton("door locking speed", "ForkDoorLockSpeed", doors.LOCK_SPEED_MIN, doors.LOCK_SPEED_MAX,
                                              doors.LOCK_SPEED_STEP, doors.LOCK_SPEED_DEFAULT, "km/h",
                                              description="Used with doors lock by speed or either.\nTap right to raise, left to lower: 5 km/h a tap.")
    self._door_lock_wait = UpDownParamButton("door lock wait after the shift", "ForkDoorLockWait", 0, doors.WAIT_MAX, 1, 0, "s",
                                             description="Used with doors lock by gear or either. 0 locks at once, before the car moves.\n" +
                                                         "Tap right to raise, left to lower: 1 s a tap.")
    self._door_lock_gears = BigMultiParamToggle("gears that lock the doors", "ForkDoorLockGears", list(doors.LOCK_GEARS),
                                                description="any gear: every gear but Park. drive only: not in reverse or neutral.")
    self._door_relock = BigMultiParamToggle("doors lock again", "ForkDoorRelock", list(doors.RELOCK),
                                            description="never: one lock a trip. after a door: once one was opened and closed.\n" +
                                                        "after a stop: each time you drive off, even if you unlocked them.")
    self._door_unlock_park = toggle("doors unlock in Park", "ForkDoorUnlockPark", "Once each time you shift into Park.")
    self._door_unlock_brake = toggle("doors unlock with the parking brake", "ForkDoorUnlockBrake",
                                     "When the parking brake goes on at a stop, also when the car sets it by itself.")
    self._door_unlock_belt = toggle("doors unlock when you unbuckle", "ForkDoorUnlockBelt",
                                    "When the driver's seat belt comes off at a stop.")
    self._door_unlock_stop = toggle("doors unlock at every stop", "ForkDoorUnlockStop",
                                    "Each time the car stops fully, red lights and traffic included.")
    self._door_unlock_door = BigMultiParamToggle("doors unlock when a door opens", "ForkDoorUnlockDoor", list(doors.UNLOCK_DOOR),
                                                 description="At a stop, opening the driver's door (driver) or any door (any)\n" +
                                                             "unlocks the others, with no wait.")
    self._door_unlock_wait = UpDownParamButton("door unlock wait", "ForkDoorUnlockWait", 0, doors.WAIT_MAX, 1, 0, "s",
                                               description="Seconds at a stop before the doors unlock, 0 = at once. Driving off cancels it.\n" +
                                                           "Tap right to raise, left to lower: 1 s a tap.")
    # the cards that do nothing with the other choices are dimmed
    for card, used in ((self._door_lock_by, lambda: True),
                       (self._door_lock_speed, lambda: self._doors_lock_by(doors.BY_SPEED, doors.BY_EITHER)),
                       (self._door_lock_wait, lambda: self._doors_lock_by(doors.BY_GEAR, doors.BY_EITHER)),
                       (self._door_lock_gears, lambda: not self._doors_lock_by(doors.BY_OFF)),
                       (self._door_relock, lambda: not self._doors_lock_by(doors.BY_OFF)),
                       (self._door_unlock_park, lambda: True), (self._door_unlock_brake, lambda: True),
                       (self._door_unlock_belt, lambda: True), (self._door_unlock_stop, lambda: True),
                       (self._door_unlock_door, lambda: True),
                       (self._door_unlock_wait, lambda: any(t._checked for t in self._door_unlock_toggles))):
      card.set_enabled(lambda used=used: self._door_toggle._checked and used())
    self._door_unlock_toggles = [self._door_unlock_park, self._door_unlock_brake, self._door_unlock_belt, self._door_unlock_stop]
    self._door_values = [self._door_lock_by, self._door_lock_speed, self._door_lock_wait, self._door_lock_gears, self._door_relock,
                         self._door_unlock_door, self._door_unlock_wait]
    self._remote_info = RemoteSettingsInfo()
    self._remote_toggle = toggle("settings from GitHub", "ForkRemoteSettings",
                                 "Checks camry-settings.txt in your GitHub fork every few minutes while the comma has internet.\n" +
                                 "Changed lines show on the driving screen with install now / at next start.")
    self._code_info = CodeUpdateInfo()
    self._code_toggle = toggle("fork updates on the driving screen", "ForkCodeUpdates",
                               "Checks camry-custom on GitHub every 5 minutes while the comma has internet and downloads\n" +
                               "a new build in the background. The driving screen asks: once parked (Park, cruise off) or at next start; X: next drive.")
    self._footage_info = FootageInfo()
    self._new_pin = BigButton("new footage PIN", "", description="Makes a new PIN for the footage page.\n" +
                              "Phones and computers that used the old PIN have to enter the new one.")
    self._new_pin.set_click_callback(self._make_new_pin)
    self._accel_profile = BigMultiParamToggle("acceleration profile", "ForkAccelProfile", ["stock", "eco", "normal", "sport"],
                                              description="Caps how hard the car accelerates. Braking is not changed.")
    self._accel_profile.set_enabled(_unlocked)
    self._decel_profile = BigMultiParamToggle("braking profile", "ForkDecelProfile", ["stock", "eco", "eco+ coast"],
                                              description="How hard the car slows when you lower the set speed and nothing is ahead.\n" +
                                                          "eco brakes gently, eco+ mostly coasts. Cars ahead keep normal braking.")
    self._decel_profile.set_enabled(_unlocked)
    self._comfort_level = LevelParamButton("comfort band", "ForkComfortLevel", comfort.LEVEL_MIN, comfort.LEVEL_MAX,
                                           comfort.LEVEL_DEFAULT, on_change=lambda: self._comfort_info.refresh(),
                                           description="How close smart cruise follows above 15 km/h: 1 relaxed to 9 tight, 5 = your band\n" +
                                                       "(learned, or the one set here). auto: the distance button's gap. Tap right/left.")
    self._comfort_level.set_enabled(_unlocked)
    self._comfort_ttc = TenthsParamButton("firmer below collision time", "ForkComfortTtc", comfort.TTC_MIN, comfort.TTC_MAX,
                                          comfort.TTC_DEFAULT, "s",
                                          description="Under this time to collision the band brings in the normal, firmer following.\n" +
                                                      "Learning never changes it. Tap right to raise, left to lower: 0.1 s, or 1 s near the edges.")
    self._comfort_ttc.set_enabled(lambda: _unlocked() and self._comfort_on())
    self._comfort_learn = toggle("learn from my traffic driving", "ForkComfortLearn",
                                 "On: learns the band from your own following in traffic (cruise off, 15-80 km/h) and from\n" +
                                 "gas or brake presses while the band drives. Off: stops learning, keeps what it learned.", offroad_only=True)
    self._comfort_info = ComfortInfo()
    self._comfort_reset = BigButton("reset learned comfort", "", description="Forgets what the band learned. The band set here is used\n" +
                                    "again, still moved by the comfort band slider.")
    self._comfort_reset.set_click_callback(self._reset_comfort)
    self._coast_lead_time = TenthsParamButton("coasting starts", "ForkCoastLeadTime", COAST_LEAD_TIME_MIN, COAST_LEAD_TIME_MAX,
                                              COAST_LEAD_TIME_DEFAULT, "s early",
                                              description="With the comfort band on auto: how long before the normal gap to a slower car the gas comes off.\n" +
                                                          "With the band on, its relaxed edge decides that. Tap right to raise, left to lower.")
    self._coast_lead_time.set_enabled(lambda: _unlocked() and not self._comfort_on())
    self._classic_min_toggle = toggle("classic minimum speed", "ForkClassicMinSpeedOn",
                                      "Off: classic cruise works at every speed. On, with classic picked: smart runs below\n" +
                                      "the speed set just below and classic comes back 5 km/h above it.", offroad_only=True)
    self._classic_min_speed = StepParamButton("classic changes to smart below", "ForkClassicMinSpeed", CLASSIC_MIN_SPEED_MIN,
                                              CLASSIC_MIN_SPEED_MAX, CLASSIC_MIN_SPEED_STEP, CLASSIC_MIN_SPEED_DEFAULT, "km/h",
                                              description="Used only with classic minimum speed on.\n" +
                                                          "Tap to step up by 5 km/h, it wraps after 180.")
    self._classic_min_speed.set_enabled(lambda: _unlocked() and self._classic_min_toggle._checked)
    self._nudge_point = BigMultiParamToggle("nudge starts", "ForkNudgePoint", ["early", "at the line", "late"],
                                            description="When a lane keeping nudge starts. early: the tyre is about 30 cm from the line.\n" +
                                                        "line: about 15 cm before it. late: the tyre reaches the line.")
    self._nudge_point.set_enabled(_unlocked)
    self._nudge_strength = BigMultiParamToggle("nudge strength", "ForkNudgeStrength", ["gentle", "firm", "strong"],
                                               description="How hard a nudge steers you back from the line.\n" +
                                                           "gentle follows the lane path only; firm and strong push harder, within the usual limits.")
    self._nudge_strength.set_enabled(_unlocked)
    self._steer_strength = StepParamButton("steering strength", "ForkSteerStrength", STEER_STRENGTH_MIN, STEER_STRENGTH_MAX,
                                           STEER_STRENGTH_STEP, STEER_STRENGTH_DEFAULT, "%",
                                           description="How much steering torque is asked for to make a curve. 100 % is stock.\n" +
                                                       "Higher turns in harder; the panda's torque cap stays. Tap to step up, it wraps after 150.")
    self._steer_strength.set_enabled(_unlocked)
    self._curve_toggle = toggle("hold lane position in curves", "ForkCurveCentring",
                                "Stops the car cutting toward the inside (curb side) of curves: in a curve it leans back to the lane\n" +
                                "centre, or the position set below. Off: the model's own line. A steering press hands it back.",
                                offroad_only=True)
    self._curve_offset = StepParamButton("curve position", "ForkCurveOffset", CURVE_OFFSET_MIN, CURVE_OFFSET_MAX,
                                         CURVE_OFFSET_STEP, CURVE_OFFSET_DEFAULT, "cm", fmt=_curve_offset_text,
                                         description="Where the car sits in curves: 0 is the lane centre, out moves it toward the\n" +
                                                     "outside of the curve, in toward the inside. Tap to step 10 cm, it wraps after 50 out.")
    self._curve_offset.set_enabled(lambda: _unlocked() and self._curve_toggle._checked)

    self._scroller.add_widgets([HeatInfo(), self._toggles[0], self._seatbelt_toggle,
                                self._door_toggle, self._door_lock_by, self._door_lock_speed, self._door_lock_wait,
                                self._door_lock_gears, self._door_relock, *self._door_unlock_toggles, self._door_unlock_door,
                                self._door_unlock_wait, *self._toggles[1:3],
                                self._classic_min_toggle, self._classic_min_speed,
                                self._toggles[3], self._accel_profile, self._decel_profile, *self._toggles[4:6], self._comfort_level,
                                self._comfort_info, self._comfort_ttc, self._comfort_learn, self._comfort_reset, self._toggles[6],
                                self._coast_lead_time, *self._toggles[7:9], self._nudge_point, self._nudge_strength,
                                self._steer_strength, self._curve_toggle, self._curve_offset,
                                *self._toggles[9:15], self._footage_info, self._toggles[15], self._new_pin,
                                *self._toggles[16:], self._remote_info, self._remote_toggle,
                                self._code_info, self._code_toggle])

  def _doors_lock_by(self, *choices: int) -> bool:
    return doors.LOCK_BY.index(self._door_lock_by.value) in choices

  def _comfort_on(self) -> bool:
    """The comfort band slider isn't on auto."""
    return self._comfort_level.current != comfort.LEVEL_AUTO

  def _reset_comfort(self):
    params = Params()
    try:
      params.put("ForkComfortReset", int(params.get("ForkComfortReset") or 0) + 1)
    except Exception:
      pass
    self._comfort_info.refresh(pending_reset=True)

  def _make_new_pin(self):
    try:
      footage_auth.reset_pin(Params())
    except Exception:
      pass
    self._footage_info.refresh()

  def show_event(self):
    super().show_event()
    for control in self._toggles:
      control.refresh()
    self._accel_profile._load_value()
    self._decel_profile._load_value()
    self._comfort_level._load_value()
    self._comfort_ttc._load_value()
    self._comfort_learn.refresh()
    self._comfort_info.refresh()
    self._coast_lead_time._load_value()
    self._classic_min_toggle.refresh()
    self._seatbelt_toggle.refresh()
    for control in (self._door_toggle, *self._door_unlock_toggles):
      control.refresh()
    for card in self._door_values:
      card._load_value()
    self._remote_toggle.refresh()
    self._remote_info.refresh()
    self._code_toggle.refresh()
    self._code_info.refresh()
    self._classic_min_speed._load_value()
    self._nudge_point._load_value()
    self._nudge_strength._load_value()
    self._steer_strength._load_value()
    self._curve_toggle.refresh()
    self._curve_offset._load_value()
    self._footage_info.refresh()
