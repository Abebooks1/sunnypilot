"""
Camry fork: the driving screen's question about changes made in camry-settings.txt on GitHub
(fork/remote_settingsd.py). It lists the waiting changes and asks "install now" or "at next start"; the answer goes
back through the ForkRemoteSettingsAnswer param. Nothing is applied until the driver taps one.

The same card asks about a new fork build (fork/code_updated.py), with "once parked" in place of "install now": it
lists the build's commits and the answer goes back
through ForkCodeUpdateAnswer. Settings are asked first when both wait. The fork update card has an X at the top
right: it closes the card without an answer, and the card comes back on the next drive. While a build installs, the card says so (no
buttons) until the comma restarts.

It fills the whole screen (the user found the first, smaller card too small; 22 Dec 2026). It still stays out of the
way of sunnypilot's own alerts: augmented_road_view doesn't draw it while an alert shows, and the road view comes back
the moment it's answered.
"""
import json
import time

import raylib_nb as rl

from openpilot.common.params import Params
from openpilot.sunnypilot.fork import code_update, code_updated, remote_settingsd
from openpilot.system.ui.lib.application import gui_app, FontWeight
from openpilot.system.ui.lib.text_measure import measure_text_cached

READ_PERIOD = 0.5   # s between reads of the waiting list
PAD = 14
TITLE_SIZE = 32
LINE_SIZE = 27
LINE_GAP = 5
BUTTON_H = 72
BUTTON_GAP = 14
BUTTON_TEXT = 30
MAX_LINES = 3  # with the title and buttons this fills the 240 px screen
CLOSE_SIZE = 44  # the fork update card's X, top right (user, 23 Dec: close without choosing, back next drive)
CLOSE_MARGIN = 8
CLOSE_HIT = 12   # extra touch area around the X
CLOSE_BG = rl.Color(255, 255, 255, 45)
CARD_BG = rl.Color(0, 0, 0, 255)
TITLE_COLOR = rl.Color(255, 255, 255, 240)
LINE_COLOR = rl.Color(255, 255, 255, 190)
NOW_BG = rl.Color(40, 150, 80, 255)
LATER_BG = rl.Color(255, 255, 255, 45)
PRESSED = rl.Color(255, 255, 255, 60)
TITLE = "settings from GitHub"
NOW_LABEL, LATER_LABEL = "install now", "at next start"
CODE_NOW_LABEL = "once parked"  # fork update card (user, 24 Dec): installs in Park with cruise main off
SETTINGS, CODE, NOTICE = "settings", "code", "notice"
INSTALLING_TITLE = "installing fork update"
INSTALLING_LINES = ["the comma restarts in a moment", "then builds the new version"]


def answer_value(offer: int, choice: str) -> str:
  return f"{offer}:{choice}"


def read_state(params, state_param: str, enabled_param: str) -> tuple[dict, bool]:
  try:
    raw = params.get(state_param)
    state = json.loads(raw) if raw else {}
    return (state if isinstance(state, dict) else {}), bool(params.get_bool(enabled_param))
  except Exception:
    return {}, False


def read_boot_id() -> str | None:
  try:
    with open("/proc/sys/kernel/random/boot_id") as f:
      return f.read().strip() or None
  except OSError:
    return None


def choose(params, answered: dict, boot_id: str | None = None) -> tuple[str, int | None, str, list[str], bool]:
  """(source, offer, title, lines, no_buttons): settings first, then a new fork build, then an install under way, then
  a failed install (once, about 30 s, a tap hides it). A good install shows no summary (user, 24 Dec 2026)."""
  state, enabled = read_state(params, remote_settingsd.STATE_PARAM, remote_settingsd.PARAM)
  offer = remote_settingsd.prompt_offer(state) if enabled else None
  if offer is not None and offer != answered.get(SETTINGS):
    return SETTINGS, offer, TITLE, remote_settingsd.prompt_lines(state, MAX_LINES), False
  state, enabled = read_state(params, code_updated.STATE_PARAM, code_updated.PARAM)
  if not enabled:
    return SETTINGS, None, TITLE, [], False
  if code_update.installing(state, boot_id):
    return CODE, None, INSTALLING_TITLE, list(INSTALLING_LINES), True
  offer = code_update.prompt_offer(state)
  if offer is not None and offer != answered.get(CODE):
    return CODE, offer, code_update.prompt_title(state), code_update.prompt_lines(state, MAX_LINES), False
  ended = code_update.notice(state)
  if ended is not None and ended[0] != answered.get(NOTICE):
    return NOTICE, None, ended[1], ended[2][:MAX_LINES], True
  return SETTINGS, None, TITLE, [], False


def close_rect(card: rl.Rectangle) -> rl.Rectangle:
  """The X, top right of the card, above the two buttons."""
  return rl.Rectangle(card.x + card.width - CLOSE_MARGIN - CLOSE_SIZE, card.y + CLOSE_MARGIN, CLOSE_SIZE, CLOSE_SIZE)


class SettingsPrompt:
  def __init__(self, params=None) -> None:
    self._params = params if params is not None else Params()
    self._read_at = -1e9
    self._offer: int | None = None
    self._source = SETTINGS
    self._title = TITLE
    self._installing = False
    self._lines: list[str] = []
    # hides the card at once, before the process takes the answer (NOTICE: the failed-install card the driver tapped away)
    self._answered: dict[str, int | None] = {SETTINGS: None, CODE: None, NOTICE: None}
    self._notice_id: int | None = None
    self._boot_id = read_boot_id()
    self._card: rl.Rectangle | None = None
    self._now_rect: rl.Rectangle | None = None
    self._later_rect: rl.Rectangle | None = None
    self._close_rect: rl.Rectangle | None = None
    self._pressed: str | None = None
    self._title_font = gui_app.font(FontWeight.BOLD)
    self._line_font = gui_app.font(FontWeight.MEDIUM)

  def update(self) -> None:
    now = time.monotonic()
    if now - self._read_at < READ_PERIOD:
      return
    self._read_at = now
    self._source, self._offer, self._title, self._lines, self._installing = choose(self._params, self._answered, self._boot_id)
    self._notice_id = None
    if self._source == NOTICE:
      ended = code_update.notice(read_state(self._params, code_updated.STATE_PARAM, code_updated.PARAM)[0])
      self._notice_id = ended[0] if ended else None

  def showing(self) -> bool:
    return self._offer is not None or self._installing

  # ---- taps (augmented_road_view hands them over) ----
  def hit(self, pos) -> bool:
    return self.showing() and self._card is not None and rl.check_collision_point_rec(rl.Vector2(pos.x, pos.y), self._card)

  def _button_at(self, pos) -> str | None:
    v = rl.Vector2(pos.x, pos.y)
    if self._now_rect is not None and rl.check_collision_point_rec(v, self._now_rect):
      return remote_settingsd.NOW
    if self._later_rect is not None and rl.check_collision_point_rec(v, self._later_rect):
      return remote_settingsd.AT_START
    if self._close_rect is not None:
      r = self._close_rect
      hit = rl.Rectangle(r.x - CLOSE_HIT, r.y - CLOSE_HIT, r.width + 2 * CLOSE_HIT, r.height + 2 * CLOSE_HIT)
      if rl.check_collision_point_rec(v, hit):
        return code_update.LATER
    return None

  def press(self, pos) -> None:
    self._pressed = self._button_at(pos)

  def release(self, pos) -> None:
    if self._source == NOTICE and self._notice_id is not None:  # a tap hides the failed-install card
      self._answered[NOTICE] = self._notice_id
      self._installing = False
      self._pressed = None
      return
    choice = self._button_at(pos)
    if choice is not None and choice == self._pressed and self._offer is not None:
      try:
        param = code_updated.ANSWER_PARAM if self._source == CODE else remote_settingsd.ANSWER_PARAM
        self._params.put(param, answer_value(self._offer, choice))
        self._answered[self._source] = self._offer
        self._offer = None
      except Exception:
        pass
    self._pressed = None

  # ---- drawing ----
  def _button(self, rect: rl.Rectangle, label: str, bg: rl.Color, pressed: bool) -> None:
    rl.draw_rectangle_rounded(rect, 0.3, 10, bg)
    if pressed:
      rl.draw_rectangle_rounded(rect, 0.3, 10, PRESSED)
    size = measure_text_cached(self._title_font, label, BUTTON_TEXT)
    rl.draw_text_ex(self._title_font, label, rl.Vector2(rect.x + (rect.width - size.x) / 2, rect.y + (rect.height - size.y) / 2),
                    BUTTON_TEXT, 0, TITLE_COLOR)

  def _close(self, rect: rl.Rectangle, pressed: bool) -> None:
    rl.draw_rectangle_rounded(rect, 1.0, 16, CLOSE_BG)
    if pressed:
      rl.draw_rectangle_rounded(rect, 1.0, 16, PRESSED)
    k = rect.width * 0.3
    cx, cy = rect.x + rect.width / 2, rect.y + rect.height / 2
    rl.draw_line_ex(rl.Vector2(cx - k, cy - k), rl.Vector2(cx + k, cy + k), 4, TITLE_COLOR)
    rl.draw_line_ex(rl.Vector2(cx - k, cy + k), rl.Vector2(cx + k, cy - k), 4, TITLE_COLOR)

  def render(self, rect: rl.Rectangle) -> None:
    """rect: the whole screen. The card covers all of it, so every tap on it lands on the card."""
    if not self.showing():
      self._card = self._now_rect = self._later_rect = self._close_rect = None
      return
    card = rl.Rectangle(rect.x, rect.y, rect.width, rect.height)
    self._card = card
    rl.draw_rectangle_rec(card, CARD_BG)
    x, y = card.x + PAD, card.y + PAD
    closable = self._source == CODE and self._offer is not None
    title_w = card.width - 2 * PAD - ((CLOSE_SIZE + CLOSE_MARGIN) if closable else 0)
    title = self._title
    while len(title) > 4 and measure_text_cached(self._title_font, title, TITLE_SIZE).x > title_w:
      title = title[:-2].rstrip() + "…"
    rl.draw_text_ex(self._title_font, title, rl.Vector2(x, y), TITLE_SIZE, 0, TITLE_COLOR)
    self._close_rect = None
    if closable:
      self._close_rect = close_rect(card)
      self._close(self._close_rect, self._pressed == code_update.LATER)
    y += TITLE_SIZE + 10
    max_w = card.width - 2 * PAD
    for line in self._lines:
      text = line
      while len(text) > 4 and measure_text_cached(self._line_font, text, LINE_SIZE).x > max_w:
        text = text[:-2].rstrip() + "…"
      rl.draw_text_ex(self._line_font, text, rl.Vector2(x, y), LINE_SIZE, 0, LINE_COLOR)
      y += LINE_SIZE + LINE_GAP
    if self._offer is None:  # installing: nothing to answer
      self._now_rect = self._later_rect = None
      return
    bw = (card.width - 2 * PAD - BUTTON_GAP) / 2
    by = card.y + card.height - PAD - BUTTON_H
    self._now_rect = rl.Rectangle(x, by, bw, BUTTON_H)
    self._later_rect = rl.Rectangle(x + bw + BUTTON_GAP, by, bw, BUTTON_H)
    self._button(self._now_rect, CODE_NOW_LABEL if self._source == CODE else NOW_LABEL, NOW_BG,
                 self._pressed == remote_settingsd.NOW)
    self._button(self._later_rect, LATER_LABEL, LATER_BG, self._pressed == remote_settingsd.AT_START)
