"""
Camry fork: the driving screen's question about changes made in camry-settings.txt on GitHub
(fork/remote_settingsd.py). It lists the waiting changes and asks "install now" or "at next start"; the answer goes
back through the ForkRemoteSettingsAnswer param. Nothing is applied until the driver taps one.

The card stays out of the way of sunnypilot's own alerts: augmented_road_view doesn't draw it while an alert shows.
"""
import json
import time

import raylib_nb as rl

from openpilot.common.params import Params
from openpilot.sunnypilot.fork import remote_settingsd
from openpilot.system.ui.lib.application import gui_app, FontWeight
from openpilot.system.ui.lib.text_measure import measure_text_cached

READ_PERIOD = 0.5   # s between reads of the waiting list
MARGIN = 10
PAD = 12
TITLE_SIZE = 24
LINE_SIZE = 21
LINE_GAP = 4
BUTTON_H = 50
BUTTON_GAP = 10
BUTTON_TEXT = 22
CARD_BG = rl.Color(20, 20, 20, 235)
CARD_EDGE = rl.Color(255, 255, 255, 60)
TITLE_COLOR = rl.Color(255, 255, 255, 240)
LINE_COLOR = rl.Color(255, 255, 255, 190)
NOW_BG = rl.Color(40, 150, 80, 255)
LATER_BG = rl.Color(255, 255, 255, 45)
PRESSED = rl.Color(255, 255, 255, 60)
TITLE = "settings from GitHub"
NOW_LABEL, LATER_LABEL = "install now", "at next start"


def answer_value(offer: int, choice: str) -> str:
  return f"{offer}:{choice}"


class SettingsPrompt:
  def __init__(self, params=None) -> None:
    self._params = params if params is not None else Params()
    self._read_at = -1e9
    self._offer: int | None = None
    self._lines: list[str] = []
    self._answered: int | None = None   # hides the card at once, before the background process takes the answer
    self._card: rl.Rectangle | None = None
    self._now_rect: rl.Rectangle | None = None
    self._later_rect: rl.Rectangle | None = None
    self._pressed: str | None = None
    self._title_font = gui_app.font(FontWeight.BOLD)
    self._line_font = gui_app.font(FontWeight.MEDIUM)

  def update(self) -> None:
    now = time.monotonic()
    if now - self._read_at < READ_PERIOD:
      return
    self._read_at = now
    try:
      raw = self._params.get(remote_settingsd.STATE_PARAM)
      state = json.loads(raw) if raw else {}
      enabled = self._params.get_bool(remote_settingsd.PARAM)
    except Exception:
      state, enabled = {}, False
    offer = remote_settingsd.prompt_offer(state) if enabled else None
    if offer is not None and offer == self._answered:
      offer = None
    self._offer = offer
    self._lines = remote_settingsd.prompt_lines(state) if offer is not None else []

  def showing(self) -> bool:
    return self._offer is not None

  # ---- taps (augmented_road_view hands them over) ----
  def hit(self, pos) -> bool:
    return self.showing() and self._card is not None and rl.check_collision_point_rec(rl.Vector2(pos.x, pos.y), self._card)

  def _button_at(self, pos) -> str | None:
    v = rl.Vector2(pos.x, pos.y)
    if self._now_rect is not None and rl.check_collision_point_rec(v, self._now_rect):
      return remote_settingsd.NOW
    if self._later_rect is not None and rl.check_collision_point_rec(v, self._later_rect):
      return remote_settingsd.AT_START
    return None

  def press(self, pos) -> None:
    self._pressed = self._button_at(pos)

  def release(self, pos) -> None:
    choice = self._button_at(pos)
    if choice is not None and choice == self._pressed and self._offer is not None:
      try:
        self._params.put(remote_settingsd.ANSWER_PARAM, answer_value(self._offer, choice))
        self._answered = self._offer
        self._offer = None
      except Exception:
        pass
    self._pressed = None

  # ---- drawing ----
  def _button(self, rect: rl.Rectangle, label: str, bg: rl.Color, pressed: bool) -> None:
    rl.draw_rectangle_rounded(rect, 0.4, 10, bg)
    if pressed:
      rl.draw_rectangle_rounded(rect, 0.4, 10, PRESSED)
    size = measure_text_cached(self._title_font, label, BUTTON_TEXT)
    rl.draw_text_ex(self._title_font, label, rl.Vector2(rect.x + (rect.width - size.x) / 2, rect.y + (rect.height - size.y) / 2),
                    BUTTON_TEXT, 0, TITLE_COLOR)

  def render(self, rect: rl.Rectangle) -> None:
    if not self.showing():
      self._card = self._now_rect = self._later_rect = None
      return
    lines_h = len(self._lines) * (LINE_SIZE + LINE_GAP)
    card_h = min(rect.height - 2 * MARGIN, PAD + TITLE_SIZE + 8 + lines_h + 6 + BUTTON_H + PAD)
    card = rl.Rectangle(rect.x + MARGIN, rect.y + MARGIN, rect.width - 2 * MARGIN, card_h)
    self._card = card
    rl.draw_rectangle_rounded(card, 0.12, 10, CARD_BG)
    rl.draw_rectangle_rounded_lines_ex(card, 0.12, 10, 2, CARD_EDGE)
    x, y = card.x + PAD, card.y + PAD
    rl.draw_text_ex(self._title_font, TITLE, rl.Vector2(x, y), TITLE_SIZE, 0, TITLE_COLOR)
    y += TITLE_SIZE + 8
    max_w = card.width - 2 * PAD
    for line in self._lines:
      text = line
      while len(text) > 4 and measure_text_cached(self._line_font, text, LINE_SIZE).x > max_w:
        text = text[:-2].rstrip() + "…"
      rl.draw_text_ex(self._line_font, text, rl.Vector2(x, y), LINE_SIZE, 0, LINE_COLOR)
      y += LINE_SIZE + LINE_GAP
    bw = (card.width - 2 * PAD - BUTTON_GAP) / 2
    by = card.y + card.height - PAD - BUTTON_H
    self._now_rect = rl.Rectangle(x, by, bw, BUTTON_H)
    self._later_rect = rl.Rectangle(x + bw + BUTTON_GAP, by, bw, BUTTON_H)
    self._button(self._now_rect, NOW_LABEL, NOW_BG, self._pressed == remote_settingsd.NOW)
    self._button(self._later_rect, LATER_LABEL, LATER_BG, self._pressed == remote_settingsd.AT_START)
