"""Settings from camry-settings.txt on GitHub: the file, its checks, and how changes are applied."""
import io
import json
import re
import urllib.error
from pathlib import Path

import pytest

from openpilot.sunnypilot.fork import remote_settingsd as rsd
from openpilot.sunnypilot.fork import settings_file as sf

OPENPILOT = Path(__file__).resolve().parents[3]
REPO_ROOT = OPENPILOT.parent
PARAMS_KEYS = OPENPILOT / "common" / "params_keys.h"
KEY_LINE = re.compile(r'\{"(\w+)", \{([^,]+), (STRING|BOOL|INT|FLOAT|TIME|JSON|BYTES)(?:, "([^"]*)")?\}\}')


def _keys() -> dict[str, tuple[str, str | None]]:
  return {k: (t, d) for k, _flags, t, d in KEY_LINE.findall(PARAMS_KEYS.read_text())}


def _fork_settings() -> dict[str, tuple[str, str | None]]:
  return {k: v for k, v in _keys().items() if k.startswith("Fork") and v[0] in ("BOOL", "INT", "FLOAT")}


class DeviceParams:
  """Like the real Params: keys and types from params_keys.h, put() refuses a value of the wrong Python type,
  get() returns typed values, and only the real methods exist."""
  def __init__(self):
    self.types = {k: kind for k, (kind, _d) in _keys().items()}
    self.store: dict[str, bytes] = {}
    for k, (_t, d) in _keys().items():
      if d and k.startswith("Fork"):
        self.store[k] = d.encode()
    self.writes: list[str] = []

  def __getattr__(self, name):
    raise AttributeError(f"Params has no {name}")

  def check_key(self, key):
    if key not in self.types:
      raise KeyError(f"unknown param {key}")
    return key

  def get(self, key, block=False, return_default=False):
    t = self.types[self.check_key(key)]
    raw = self.store.get(key)
    if raw is None:
      return None
    return {"STRING": lambda v: v.decode(), "BOOL": lambda v: v == b"1", "INT": int, "FLOAT": float}[t](raw)

  def get_bool(self, key, block=False):
    return self.store.get(self.check_key(key)) == b"1"

  def put(self, key, dat, block=False):
    t = self.types[self.check_key(key)]
    ok = {"STRING": str, "INT": int, "BOOL": bool, "FLOAT": float}[t]
    if type(dat) is not ok:
      raise TypeError(f"Type mismatch while writing param {key}: {type(dat)} for {t}")
    self.store[key] = (("1" if dat else "0") if t == "BOOL" else str(dat)).encode()
    self.writes.append(key)

  def remove(self, key):
    self.store.pop(self.check_key(key), None)

  def put_bool(self, key, val, block=False):
    self.check_key(key)
    self.store[key] = b"1" if val else b"0"
    self.writes.append(key)


class Response(io.BytesIO):
  def __init__(self, body: bytes, status=200, etag=None):
    super().__init__(body)
    self.status = status
    self.headers = {"ETag": etag} if etag else {}

  def __enter__(self):
    return self

  def __exit__(self, *a):
    self.close()


class FakeGitHub:
  """Answers like api.github.com (raw media type, ETag/304) and raw.githubusercontent.com."""
  def __init__(self, text: str):
    self.text = text
    self.api_status: int | None = None  # force an error status from the API
    self.offline = False
    self.requests: list[tuple[str, dict]] = []

  def etag(self):
    return f'"{hash(self.text) & 0xffffffff:x}"'

  def __call__(self, request, timeout=None):
    url = request.full_url
    headers = {k.lower(): v for k, v in request.header_items()}
    self.requests.append((url, headers))
    assert timeout and timeout <= 30
    assert "authorization" not in headers  # no token on the device
    if self.offline:
      raise urllib.error.URLError("no route")
    if url.startswith("https://api.github.com/"):
      if self.api_status:
        raise urllib.error.HTTPError(url, self.api_status, "refused", {}, None)
      assert headers.get("accept") == "application/vnd.github.raw"
      if headers.get("if-none-match") == self.etag():
        raise urllib.error.HTTPError(url, 304, "not modified", {}, None)
      return Response(self.text.encode(), etag=self.etag())
    assert url.startswith("https://raw.githubusercontent.com/")
    return Response(self.text.encode())


def _edit(text: str, **changes) -> str:
  for key, value in changes.items():
    text, n = re.subn(rf"^{key} = .*$", f"{key} = {value}", text, flags=re.M)
    assert n == 1, key
  return text


def _rs(text=None):
  gh = FakeGitHub(text if text is not None else sf.render())
  params = DeviceParams()
  return rsd.RemoteSettings(params, opener=gh, clock=lambda: 1_000_000.), params, gh


# ---------- the file and the fork's param list stay in step ----------

def test_file_lists_every_fork_setting():
  fork = _fork_settings()
  listed = {s.key for s in sf.SETTINGS}
  assert listed == set(fork) - sf.NOT_IN_FILE, "add the new fork setting to settings_file.SETTINGS (or NOT_IN_FILE)"
  for s in sf.SETTINGS:
    kind, default = fork[s.key]
    assert s.is_bool == (kind == "BOOL"), s.key
    assert s.tenths == (kind == "FLOAT"), s.key
    parsed = (default == "1") if s.is_bool else float(default) if s.tenths else int(default)
    assert sf.Setting.show(s, s.default) == sf.Setting.show(s, parsed), s.key


def test_secret_and_state_params_never_in_the_file():
  for key in ("ForkFootagePin", "ForkCruiseClassic", "ForkCruiseModeTap", "ForkRemoteSettings", "ForkRemoteSettingsState"):
    assert key not in sf.BY_KEY
  assert _keys()["ForkRemoteSettingsState"][0] == "STRING"


def test_repo_file_has_every_setting_once_and_reads_cleanly():
  text = (REPO_ROOT / sf.FILE_NAME).read_text()
  parsed = sf.parse(text)
  assert parsed.rejected == [] and parsed.ignored == []
  assert set(parsed.values) == set(sf.BY_KEY)
  for s in sf.SETTINGS:
    assert len(re.findall(rf"^{s.key}\s*=", text, flags=re.M)) == 1, s.key
  assert parsed.sync is not None


def test_render_matches_defaults_and_marks_nothing_as_driving():
  """Every line goes in at once in any gear (user, 23 Dec), so no line is marked (driving) any more."""
  text = sf.render()
  parsed = sf.parse(text)
  assert parsed.values == {s.key: s.default for s in sf.SETTINGS}
  assert "(driving)" not in text and "disengage" not in text


def test_ranges_match_the_fork():
  from openpilot.sunnypilot.fork import cruise_modes
  from openpilot.sunnypilot.fork import time_settings as ts
  coast = sf.BY_KEY["ForkCoastLeadTime"]
  assert (coast.low, coast.high, coast.default, coast.tenths) == (ts.COAST_LEAD_TIME_MIN, ts.COAST_LEAD_TIME_MAX,
                                                                  ts.COAST_LEAD_TIME_DEFAULT, True)
  assert (coast.low, coast.high, coast.default) == (0.1, 10.0, 6.0)
  from openpilot.sunnypilot.fork import comfort
  level = sf.BY_KEY["ForkComfortLevel"]
  assert (level.low, level.high, level.default, level.zero_word) == (comfort.LEVEL_MIN, comfort.LEVEL_MAX,
                                                                     comfort.LEVEL_DEFAULT, "auto")
  ttc = sf.BY_KEY["ForkComfortTtc"]
  assert (ttc.low, ttc.high, ttc.default, ttc.tenths) == (comfort.TTC_MIN, comfort.TTC_MAX, comfort.TTC_DEFAULT, True)
  assert (ttc.low, ttc.high, ttc.default) == (1.0, 10.0, 4.0)
  classic = sf.BY_KEY["ForkClassicMinSpeed"]
  assert (classic.low, classic.high, classic.step) == (cruise_modes.CLASSIC_MIN_SPEED_MIN, cruise_modes.CLASSIC_MIN_SPEED_MAX,
                                                       cruise_modes.CLASSIC_MIN_SPEED_STEP)
  page = (OPENPILOT / "selfdrive/ui/sunnypilot/mici/layouts/fork.py").read_text()
  for key in ("ForkAccelProfile", "ForkDecelProfile", "ForkNudgePoint", "ForkNudgeStrength"):
    options = re.search(rf'"{key}", \[([^\]]*)\]', page).group(1)
    assert options.count('"') // 2 == len(sf.BY_KEY[key].words), key


# ---------- reading the file ----------

@pytest.mark.parametrize("text,value", [("on", True), ("OFF", False), (" yes ", True), ("0", False), ("true", True)])
def test_switch_words(text, value):
  assert sf.BY_KEY["ForkBrakeGlow"].check(text) == (value, "")


def test_named_choices_and_numbers():
  accel = sf.BY_KEY["ForkAccelProfile"]
  assert accel.check("Sport")[0] == 3 and accel.check("1")[0] == 1 and accel.check("4")[0] is None
  assert sf.BY_KEY["ForkDecelProfile"].check("eco+ coast")[0] == 2
  assert sf.BY_KEY["ForkNudgePoint"].check("at the line")[0] == 1
  assert sf.BY_KEY["ForkCoastLeadTime"].check("8 s")[0] == 8
  assert sf.BY_KEY["ForkCoastLeadTime"].check("16")[0] is None


@pytest.mark.parametrize("text,value", [("0.1", 0.1), ("6", 6.0), ("6.0 s", 6.0), ("2,5", 2.5), ("10", 10.0), (".5", 0.5),
                                        ("0", None), ("0.05", None), ("10.1", None), ("auto", None), ("-1", None), ("fast", None)])
def test_coasting_starts_in_tenths(text, value):
  assert sf.BY_KEY["ForkCoastLeadTime"].check(text)[0] == value


@pytest.mark.parametrize("text,value", [("auto", 0), ("AUTO", 0), ("0", 0), ("1", 1), ("5", 5), ("9", 9),
                                        ("10", None), ("4.5", None), ("-1", None), ("close", None)])
def test_comfort_band_level_or_auto(text, value):
  assert sf.BY_KEY["ForkComfortLevel"].check(text)[0] == value


@pytest.mark.parametrize("text,value", [("1", 1.0), ("4.0 s", 4.0), ("2,5", 2.5), ("10", 10.0),
                                        ("0.9", None), ("10.1", None), ("1.25", None), ("auto", None)])
def test_collision_time_in_tenths(text, value):
  assert sf.BY_KEY["ForkComfortTtc"].check(text)[0] == value


def test_tenths_settings_write_one_decimal():
  level, ttc, coast = sf.BY_KEY["ForkComfortLevel"], sf.BY_KEY["ForkComfortTtc"], sf.BY_KEY["ForkCoastLeadTime"]
  assert (level.show(0), level.show(5), level.show(9)) == ("auto", "5", "9")
  assert (ttc.show(4.0), ttc.show(1.5), ttc.show(10.0)) == ("4.0", "1.5", "10.0")
  assert (coast.show(6.0), coast.show(2), coast.show(0.1)) == ("6.0", "2.0", "0.1")
  assert ttc.allowed() == "1.0 to 10.0 s, steps of 0.1"
  assert level.allowed().startswith("auto or 1 to 9")
  assert coast.allowed() == "0.1 to 10.0 s, steps of 0.1"


def test_old_whole_second_value_reads_the_same():
  """The comma kept ForkCoastLeadTime as a whole number before (INT "2"); the file's "2" or "2.0" offers nothing."""
  rs, params, gh = _rs(_edit(sf.render(), ForkCoastLeadTime="2"))
  params.store["ForkCoastLeadTime"] = b"2"
  rs.check(0.)
  gh.text = _edit(sf.render(), ForkCoastLeadTime="2.0")
  rs.check(200.)
  assert rs.state["pending"] == {} and rs.state["differs"] == []


def test_comfort_settings_are_written_with_their_types():
  rs, params, gh = _rs()
  rs.check(0.)
  gh.text = _edit(sf.render(), ForkComfortTtc="2.3", ForkComfortLevel="7")
  rs.check(200.)
  _answer(rs, rsd.NOW)
  assert params.get("ForkComfortTtc") == 2.3 and params.get("ForkComfortLevel") == 7
  gh.text = _edit(sf.render(), ForkComfortLevel="auto")
  rs.check(400.)
  _answer(rs, rsd.NOW)
  assert params.get("ForkComfortLevel") == 0
  assert sf.BY_KEY["ForkClassicMinSpeed"].check("45 km/h")[0] == 45
  assert sf.BY_KEY["ForkClassicMinSpeed"].check("47")[0] is None  # off the 5 km/h steps
  assert sf.BY_KEY["ForkClassicMinSpeed"].check("fast")[0] is None


def test_bad_lines_are_reported_and_the_rest_still_counts():
  text = "\n".join([
    "sync = 2",
    "ForkBrakeGlow = off   # trailing note",
    "ForkAccelProfile = turbo",
    "ForkFootagePin = 123456",
    "ForkTimeGap = off",
    "ForkTimeGap = on",
    "just words",
    "# ForkLeadSpeed = off",
  ])
  p = sf.parse(text)
  assert p.sync == 2
  assert p.values == {"ForkBrakeGlow": False}
  names = [r[1] for r in p.rejected]
  assert "ForkAccelProfile" in names and names.count("ForkTimeGap") == 2 and "just words" in names
  assert p.ignored == [(4, "ForkFootagePin")]


# ---------- asking, then applying ----------

def _answer(rs, choice, offroad=False):
  assert rs.take_answer(f"{rs.state['offer']}:{choice}")
  rs.step(offroad)


def test_nothing_applies_before_the_driver_answers():
  rs, params, _gh = _rs(_edit(sf.render(), ForkBrakeGlow="off"))
  assert rs.check(0.)
  for _ in range(5):
    rs.step(offroad=False)
  assert params.get_bool("ForkBrakeGlow") is True and params.writes == []
  assert rsd.prompt_offer(rs.state) == rs.state["offer"]
  assert rsd.prompt_lines(rs.state) == ["brake glow: off"]
  _answer(rs, rsd.NOW)
  assert params.get_bool("ForkBrakeGlow") is False
  assert rsd.prompt_offer(rs.state) is None and rs.state["decision"] is None


def test_first_check_offers_only_lines_that_differ_from_defaults():
  rs, params, _gh = _rs(_edit(sf.render(), ForkBrakeGlow="off"))
  params.put("ForkAccelProfile", 1)  # changed on the comma's screen earlier; the file still says the default
  rs.check(0.)
  assert rs.state["pending"] == {"ForkBrakeGlow": False}
  _answer(rs, rsd.NOW)
  assert params.get("ForkAccelProfile") == 1  # left alone
  assert rs.state["differs"] == ["ForkAccelProfile"]


def test_unchanged_file_asks_nothing():
  rs, _params, _gh = _rs()
  rs.check(0.)
  rs.check(200.)
  assert rs.state["pending"] == {} and rsd.prompt_offer(rs.state) is None


def test_unchanged_lines_never_overwrite_the_comma():
  rs, params, gh = _rs()
  rs.check(0.)
  params.put_bool("ForkLeadSpeed", False)  # driver turns it off on the screen
  gh.text = _edit(gh.text, ForkTimeGap="off")  # unrelated line changed at home
  rs.check(200.)
  _answer(rs, rsd.NOW)
  assert params.get_bool("ForkLeadSpeed") is False
  assert params.get_bool("ForkTimeGap") is False


def test_install_now_applies_driving_settings_at_once_in_any_gear():
  rs, params, gh = _rs()
  rs.check(0.)
  gh.text = _edit(gh.text, ForkAccelProfile="sport", ForkNudgeStrength="strong", ForkBrakeGlow="off", ForkComfortTtc="2.0")
  rs.check(200.)
  _answer(rs, rsd.NOW)
  assert params.get_bool("ForkBrakeGlow") is False
  assert params.get("ForkAccelProfile") == 3 and params.get("ForkNudgeStrength") == 2 and params.get("ForkComfortTtc") == 2.0
  assert rs.state["pending"] == {} and rs.state["decision"] is None
  assert rsd.prompt_offer(rs.state) is None


def test_every_setting_goes_in_at_once():
  for s in sf.SETTINGS:
    rs, params, gh = _rs()
    rs.check(0.)
    if s.is_bool:
      new = not s.default
    elif s.tenths:
      new = 2.0 if s.default != 2.0 else 3.0
    else:
      new = s.low if not s.words and s.default != s.low else (0 if s.default != 0 else 1)
    gh.text = _edit(gh.text, **{s.key: s.show(new)})
    rs.check(200.)
    _answer(rs, rsd.NOW)
    assert s.key not in rs.state["pending"], s.key
    assert rsd.current_value(params, s) == new, s.key


def test_at_next_start_waits_for_a_new_boot():
  rs, params, gh = _rs(_edit(sf.render(), ForkHighCruise="off", ForkBrakeGlow="off"))
  rs.boot_id = "boot-1"
  rs.check(0.)
  _answer(rs, rsd.AT_START)
  for _ in range(3):
    rs.step(offroad=False)
  assert params.get_bool("ForkHighCruise") is True and params.get_bool("ForkBrakeGlow") is True
  assert rsd.status_lines(rs.state, 1_000_000.)[1] == "2 to install at next start"
  rs.save()
  after = rsd.RemoteSettings(params, opener=gh, boot_id="boot-2")
  after.step(offroad=False)
  assert params.get_bool("ForkHighCruise") is False and params.get_bool("ForkBrakeGlow") is False


def test_at_next_start_also_counts_the_car_going_from_off_to_on():
  rs, params, _gh = _rs(_edit(sf.render(), ForkBrakeGlow="off"))
  rs.boot_id = None  # boot id unreadable
  rs.check(0.)
  rs.step(offroad=True)
  _answer(rs, rsd.AT_START, offroad=True)
  rs.step(offroad=True)
  assert params.get_bool("ForkBrakeGlow") is True
  rs.step(offroad=False)
  assert params.get_bool("ForkBrakeGlow") is False


def test_at_next_start_applies_driving_settings_right_after_the_start():
  rs, params, gh = _rs(_edit(sf.render(), ForkNudgeLaneKeep="off"))
  rs.boot_id = "a"
  rs.check(0.)
  _answer(rs, rsd.AT_START)
  assert params.get_bool("ForkNudgeLaneKeep") is True
  rs.save()
  after = rsd.RemoteSettings(params, opener=gh, boot_id="b")
  after.step(offroad=False)
  assert params.get_bool("ForkNudgeLaneKeep") is False


def test_new_change_while_waiting_asks_again_and_old_answers_are_ignored():
  rs, params, gh = _rs(_edit(sf.render(), ForkBrakeGlow="off"))
  rs.check(0.)
  old = rs.state["offer"]
  gh.text = _edit(gh.text, ForkTimeGap="off")
  rs.check(200.)
  assert rs.state["offer"] == old + 1
  assert not rs.take_answer(f"{old}:now")  # the screen showed the older list
  assert rsd.prompt_lines(rs.state) == ["brake glow: off", "time gap on driving screen: off"]
  _answer(rs, rsd.NOW)
  assert params.get_bool("ForkBrakeGlow") is False and params.get_bool("ForkTimeGap") is False


def test_answer_given_then_file_changes_asks_about_the_whole_list():
  rs, _params, gh = _rs(_edit(sf.render(), ForkHighCruise="off"))
  rs.check(0.)
  _answer(rs, rsd.AT_START)
  gh.text = _edit(gh.text, ForkBrakeGlow="off")
  rs.check(200.)
  assert rs.state["decision"] is None and set(rs.state["pending"]) == {"ForkHighCruise", "ForkBrakeGlow"}


def test_bad_answers_are_ignored():
  rs, _params, _gh = _rs(_edit(sf.render(), ForkBrakeGlow="off"))
  rs.check(0.)
  for bad in ("", None, "x", f"{rs.state['offer']}:later", "99:now"):
    assert not rs.take_answer(bad)
  assert rs.state["decision"] is None


def test_change_back_before_it_applied_cancels_it():
  rs, params, gh = _rs()
  rs.check(0.)
  rs.boot_id = "a"
  gh.text = _edit(sf.render(), ForkHighCruise="off")
  rs.check(200.)
  _answer(rs, rsd.AT_START)
  assert "ForkHighCruise" in rs.state["pending"]
  gh.text = sf.render()
  rs.check(400.)
  assert rs.state["pending"] == {} and rsd.prompt_offer(rs.state) is None
  rs.step(False)
  assert params.get_bool("ForkHighCruise") is True and "ForkHighCruise" not in params.writes


def test_sync_number_offers_every_line_once():
  rs, params, gh = _rs()
  rs.check(0.)
  params.put_bool("ForkLeadSpeed", False)
  params.put("ForkCoastLeadTime", 9.0)
  gh.text = gh.text.replace("sync = 0", "sync = 1")
  rs.check(200.)
  assert set(rs.state["pending"]) == {"ForkLeadSpeed", "ForkCoastLeadTime"}  # lines equal to the comma aren't listed
  _answer(rs, rsd.NOW)
  assert params.get_bool("ForkLeadSpeed") is True and params.get("ForkCoastLeadTime") == 6
  params.put_bool("ForkLeadSpeed", False)
  rs.check(400.)  # same sync number again: nothing more
  assert rs.state["pending"] == {}


def test_bad_value_is_not_offered_and_is_picked_up_once_fixed():
  rs, params, gh = _rs()
  rs.check(0.)
  gh.text = _edit(sf.render(), ForkCoastLeadTime="40")
  rs.check(200.)
  assert rs.state["pending"] == {}
  assert rsd.status_lines(rs.state, 1_000_000.)[1].startswith("line ")
  gh.text = _edit(sf.render(), ForkCoastLeadTime="2.5")
  rs.check(400.)
  _answer(rs, rsd.NOW)
  assert params.get("ForkCoastLeadTime") == 2.5 and rs.state["rejected"] == []


def _older_build(monkeypatch, **replace):
  """This process as an older build: without the settings given as None, or with the older form given."""
  older = [replace.get(s.key, s) for s in sf.SETTINGS if replace.get(s.key, s) is not None]
  monkeypatch.setattr(sf, "SETTINGS", older)
  monkeypatch.setattr(sf, "BY_KEY", {s.key: s for s in older})
  import hashlib
  monkeypatch.setattr(rsd, "SETTINGS_VERSION", hashlib.sha256(sf.render().encode()).hexdigest()[:12])


@pytest.mark.parametrize("older", ["unknown", "narrower range"])
def test_line_an_older_build_skipped_is_offered_after_the_update(monkeypatch, older):
  import dataclasses
  gh = FakeGitHub(_edit(sf.render(), ForkCoastLeadTime="9.0"))
  params = DeviceParams()
  form = None if older == "unknown" else dataclasses.replace(sf.BY_KEY["ForkCoastLeadTime"], high=8.0)
  with monkeypatch.context() as m:
    _older_build(m, ForkCoastLeadTime=form)
    old = rsd.RemoteSettings(params, opener=gh, clock=lambda: 1_000_000., boot_id="a")
    assert old.check(0.) and old.state["pending"] == {} and old.state["etag"]
    old.save()
    again = rsd.RemoteSettings(params, opener=gh, clock=lambda: 1_000_000., boot_id="b")
    assert again.state["etag"] == old.state["etag"]   # same build: still asks only for changes
  new = rsd.RemoteSettings(params, opener=gh, clock=lambda: 1_000_000., boot_id="c")
  assert new.check(0.)                                # the file on GitHub hasn't changed since
  assert new.state["pending"] == {"ForkCoastLeadTime": 9.0} and new.state["rejected"] == [] and new.state["ignored"] == []


def test_first_start_on_this_build_reads_again_and_offers_nothing_already_seen():
  rs, params, gh = _rs(_edit(sf.render(), ForkBrakeGlow="off"))
  rs.check(0.)
  _answer(rs, rsd.NOW)
  params.put_bool("ForkBrakeGlow", True)   # changed back on the comma's screen
  del rs.state["reader"]                   # as saved by builds before this one
  rs.save()
  after = rsd.RemoteSettings(params, opener=gh, boot_id="b")
  n = len(gh.requests)
  after.check(0.)
  assert "if-none-match" not in gh.requests[n][1]
  assert after.state["pending"] == {} and params.get_bool("ForkBrakeGlow") is True


def test_waiting_list_and_answer_survive_a_restart():
  rs, params, gh = _rs()
  rs.check(0.)
  rs.boot_id = "a"
  gh.text = _edit(sf.render(), ForkNoLeadCoast="off")
  rs.check(200.)
  _answer(rs, rsd.AT_START)
  rs.save()
  again = rsd.RemoteSettings(params, opener=gh, boot_id="b")
  assert again.state["pending"] == {"ForkNoLeadCoast": False} and again.state["decision"] == rsd.AT_START
  again.step(False)
  assert params.get_bool("ForkNoLeadCoast") is False


def test_values_written_with_the_right_types():
  rs, params, _gh = _rs(_edit(sf.render(), ForkClassicMinSpeed="60", ForkDecelProfile="eco+", ForkPhoneView="off"))
  rs.check(0.)
  _answer(rs, rsd.NOW)
  rs.save()
  assert params.get("ForkClassicMinSpeed") == 60 and params.get("ForkDecelProfile") == 2
  assert params.store["ForkPhoneView"] == b"0"
  json.loads(params.get(rsd.STATE_PARAM))
  params.put(rsd.ANSWER_PARAM, "3:now")  # STRING param, as the screen writes it


def test_prompt_lines_follow_the_file_order_and_stay_short():
  state = {"pending": {"ForkTimeGap": False, "ForkStagedDM": False, "ForkBrakeGlow": False, "ForkAccelProfile": 3}}
  assert rsd.prompt_lines(state) == ["staged driver monitoring: off", "acceleration profile: sport", "+2 more"]
  assert rsd.prompt_lines({"pending": {}}) == []


# ---------- fetching ----------

def test_unchanged_file_is_a_304_and_costs_nothing():
  rs, _params, gh = _rs()
  assert rs.check(0.)
  assert rs.check(200.)
  assert gh.requests[-1][1]["if-none-match"] == gh.etag()
  assert rs.state["error"] is None


def test_api_refusal_falls_back_to_the_plain_file_address_and_pauses_the_api():
  rs, _params, gh = _rs(_edit(sf.render(), ForkBrakeGlow="off"))
  gh.api_status = 403
  assert rs.check(0.)
  assert rs.state["pending"] == {"ForkBrakeGlow": False}
  assert gh.requests[-1][0] == rsd.RAW_URL
  n = len(gh.requests)
  rs.check(100.)
  assert len(gh.requests) == n + 1 and gh.requests[-1][0] == rsd.RAW_URL  # API skipped while paused
  rs.check(100. + rsd.API_PAUSE)
  assert gh.requests[-1][0] == rsd.API_URL or gh.requests[-2][0] == rsd.API_URL


def test_no_internet_is_reported_and_nothing_changes():
  rs, params, gh = _rs()
  gh.offline = True
  assert not rs.check(0.)
  assert rs.state["error"] == "no internet"
  assert rsd.status_lines(rs.state, 1_000_000.)[0] == "waiting for internet"
  assert list(params.writes) == []


def test_oversized_file_is_refused():
  rs, _params, gh = _rs("ForkBrakeGlow = off\n" + "#" * (sf.MAX_FILE_BYTES + 10))
  gh.api_status = None
  assert not rs.check(0.)
  assert rs.state["error"] == "file unreadable"
  assert rs.state["pending"] == {}


def test_urls_point_at_the_public_fork_file():
  assert rsd.API_URL == "https://api.github.com/repos/Abebooks1/sunnypilot/contents/camry-settings.txt?ref=camry-custom"
  assert rsd.RAW_URL == "https://raw.githubusercontent.com/Abebooks1/sunnypilot/camry-custom/camry-settings.txt"


# ---------- wiring ----------

def test_process_runs_with_its_switch_and_cannot_affect_driving():
  cfg = (OPENPILOT / "system/manager/process_config.py").read_text()
  assert 'PythonProcess("fork_remote_settings", "openpilot.sunnypilot.fork.remote_settingsd", fork_remote_settings)' in cfg
  assert 'return params.get_bool("ForkRemoteSettings")' in cfg
  sd = (OPENPILOT / "selfdrive/selfdrived/selfdrived.py").read_text()
  assert "'fork_remote_settings'" in re.search(r"self\.ignored_processes = \{[^}]*\}", sd).group(0)
  src = (OPENPILOT / "sunnypilot/fork/remote_settingsd.py").read_text()
  assert "os.nice(19)" in src and "panda" not in src.lower()


def test_status_lines():
  assert rsd.status_lines({}, 0.)[0] == "not checked yet"
  assert rsd.status_lines({}, 0., enabled=False) == ("turned off", "toggle is below")
  s = {"checked": 1000., "applied": [[1000, "ForkBrakeGlow", "off"]]}
  assert rsd.status_lines(s, 1300.) == ("checked 5 min ago", "last: brake glow off")
  assert rsd.status_lines({"checked": 1000., "error": "no internet"}, 1030.)[0] == "checked just now, now no internet"


def test_screen_card_wiring():
  view = (OPENPILOT / "selfdrive/ui/mici/onroad/augmented_road_view.py").read_text()
  assert "SettingsPrompt()" in view and "self._settings_prompt.update()" in view
  assert "self._render_settings_prompt(alert_to_render)" in view
  assert "self._settings_prompt_drawn = alert is None and self._settings_prompt.showing()" in view  # never over alerts
  # whole screen, drawn after everything else in the road view
  assert "self._settings_prompt.render(self.rect)" in view
  body = view[view.index("  def _render(self, rect: rl.Rectangle):"):view.index("  def _render_settings_prompt(")]
  assert body.rstrip().endswith("self._render_settings_prompt(alert_to_render)  # camry fork: whole screen, drawn last")
  card = (OPENPILOT / "selfdrive/ui/sunnypilot/mici/onroad/settings_prompt.py").read_text()
  assert "card = rl.Rectangle(rect.x, rect.y, rect.width, rect.height)" in card
  assert "remote_settingsd.ANSWER_PARAM" in card and "remote_settingsd.prompt_offer" in card
  # the screen's answer format is the one the background process takes
  m = re.search(r'return f"\{offer\}:\{choice\}"', card)
  assert m
  rs, _params, _gh = _rs(_edit(sf.render(), ForkBrakeGlow="off"))
  rs.check(0.)
  assert rs.take_answer(f"{rs.state['offer']}:{rsd.AT_START}")
  assert _keys()[rsd.ANSWER_PARAM][0] == "STRING"


def test_full_screen_card_layout_fits_the_comma_four_screen():
  card = (OPENPILOT / "selfdrive/ui/sunnypilot/mici/onroad/settings_prompt.py").read_text()
  v = {k: int(re.search(rf"^{k} = (\d+)", card, flags=re.M).group(1))
       for k in ("PAD", "TITLE_SIZE", "LINE_SIZE", "LINE_GAP", "BUTTON_H", "MAX_LINES")}
  height = 240  # comma four screen (system/ui/lib/application.py)
  text_bottom = v["PAD"] + v["TITLE_SIZE"] + 10 + v["MAX_LINES"] * (v["LINE_SIZE"] + v["LINE_GAP"])
  assert text_bottom <= height - v["PAD"] - v["BUTTON_H"]
  state = {"pending": {s.key: s.default for s in sf.SETTINGS}}
  assert len(rsd.prompt_lines(state, v["MAX_LINES"])) == v["MAX_LINES"]
