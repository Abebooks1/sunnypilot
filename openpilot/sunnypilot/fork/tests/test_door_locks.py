"""Automatic door locks (ForkDoor...). By default they lock once at 20 km/h and unlock once in Park; every other choice, and
that no command goes out where the panda refuses it."""
import ast
import random
import re
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from opendbc.car.toyota.values import ToyotaFlags
from opendbc.sunnypilot.car.toyota.values import ToyotaSafetyFlagsSP
from openpilot.sunnypilot.fork import door_locks as dl, door_settings as ds, settings_file
from openpilot.sunnypilot.fork.door_locks import LOCK_CMD, UNLOCK_CMD, DoorLocks, driver_door_open, wants_door_locks
from openpilot.sunnypilot.fork.door_report import Seen, analyse, frame

OPENPILOT = Path(__file__).resolve().parents[3]
REPO = OPENPILOT.parent
KPH = 1 / 3.6


class Drive:
  def __init__(self, enabled=True, param=ToyotaSafetyFlagsSP.DOOR_LOCKS, **settings):
    self.d = DoorLocks("toyota", param)
    self.set(enabled=enabled, **settings)

  def set(self, **settings):
    self.d.settings = ds.DoorSettings(**{"enabled": True, **settings})

  def go(self, gear="drive", kph=0., secs=1., door=False, driver_door=False, valid=True, standstill=None, brake=False, unbelted=False):
    """Runs the step for a while and returns the commands sent. Every command must be one the panda lets through."""
    stand = kph == 0 if standstill is None else standstill
    cs = NS(gearShifter=gear, vEgo=kph * KPH, vEgoCluster=kph * KPH, standstill=stand, doorOpen=door or driver_door, canValid=valid,
            parkingBrake=brake, seatbeltUnlatched=unbelted)
    out = []
    self.at = []
    for i in range(round(secs * 100)):
      sent = self.d.update(cs, driver_door)
      out += sent
      self.at += [i / 100] * len(sent)
    assert all(m.address == 0x750 and m.src == 0 for m in out)
    assert not any(m.dat == UNLOCK_CMD for m in out) or stand
    return [m.dat for m in out]


def test_a_normal_trip():
  t = Drive()
  assert t.go("park", secs=5) == []          # comma starts in Park: nothing
  assert t.go("reverse", 5) == []
  assert t.go("drive", 19.9) == []
  assert t.go("drive", 20.1, secs=60) == [LOCK_CMD]   # once
  assert t.go("drive", 0, secs=60) == []     # traffic light
  assert t.go("drive", 80, secs=60) == []    # not again, also if the driver unlocked by hand
  assert t.go("drive", 0) == []
  assert t.go("park", 0, secs=60) == [UNLOCK_CMD]     # once, a lock by hand after it stays


def test_leaving_park_again():
  t = Drive()
  t.go("park")
  assert t.go("drive", 50) == [LOCK_CMD]
  assert t.go("park", 0) == [UNLOCK_CMD]
  assert t.go("drive", 5) == []
  assert t.go("drive", 30) == [LOCK_CMD]
  assert t.go("park", 0) == [UNLOCK_CMD]


def test_unlock_waits_for_standstill_and_gives_up():
  t = Drive()
  t.go("drive", 5)
  assert t.go("park", 1, secs=1) == []       # still rolling
  assert t.go("park", 0, secs=0.15) == []    # not long enough
  assert t.go("park", 0, secs=0.1) == [UNLOCK_CMD]
  t.go("drive", 5)
  assert t.go("park", 1, secs=4) == []       # never came to rest in time
  assert t.go("park", 0, secs=10) == []


def test_through_park_too_fast_does_not_unlock_later():
  t = Drive()
  t.go("reverse", 3)
  assert t.go("park", 0, secs=0.1, standstill=False) == []
  assert t.go("drive", 0, secs=5) == []


def test_door_opened_at_a_stop_locks_again():
  t = Drive()
  t.go("park")
  assert t.go("drive", 40) == [LOCK_CMD]
  t.go("drive", 0, door=True)
  assert t.go("drive", 0) == []
  assert t.go("drive", 25) == [LOCK_CMD]


def test_waits_while_a_door_is_open():
  t = Drive()
  t.go("park")
  assert t.go("drive", 30, door=True) == []
  assert t.go("drive", 30) == [LOCK_CMD]


def test_comma_restart_while_moving_locks_once():
  assert Drive().go("drive", 100, secs=30) == [LOCK_CMD]


def test_unknown_gear_and_bad_can_change_nothing():
  t = Drive()
  t.go("park")
  assert t.go("unknown", 0) == []
  assert t.go("park", 0) == []               # a gear dropout in Park isn't a shift into Park
  assert t.go("drive", 50, valid=False) == []
  assert t.go("park", 0) == []
  assert t.go("drive", 50) == [LOCK_CMD]
  assert t.go("park", 0, valid=False) == []
  assert t.go("park", 0) == [UNLOCK_CMD]     # seen late, still done


def test_toggle():
  t = Drive(enabled=False)
  t.go("park")
  assert t.go("drive", 50) + t.go("park", 0) == []
  t.set()                                     # no late unlock, works from the next shift
  assert t.go("park", 0) == []
  assert t.go("drive", 50) == [LOCK_CMD]


# ---- locking ----
def test_defaults_are_the_first_build():
  assert ds.DoorSettings() == ds.DoorSettings(True, ds.BY_SPEED, 20, False, 0., ds.RELOCK_DOOR, True, False, False, False, ds.DOOR_OFF, 0.)


@pytest.mark.parametrize("speed", [5, 20, 60, 120])
def test_locking_speed(speed):
  t = Drive(lock_speed=speed)
  t.go("park", secs=5)
  assert t.go("drive", speed - 0.1, secs=20) == []
  assert t.go("drive", speed + 0.1) == [LOCK_CMD]


def test_lock_off_still_unlocks():
  t = Drive(lock_by=ds.BY_OFF)
  t.go("park", secs=5)
  assert t.go("drive", 0) + t.go("drive", 100, secs=60) == []
  assert t.go("park", 0) == [UNLOCK_CMD]


def test_gear_locks_before_the_car_moves():
  t = Drive(lock_by=ds.BY_GEAR)
  assert t.go("park", secs=5) == []
  assert t.go("drive", 0) == [LOCK_CMD]
  assert t.at[0] <= 0.25
  assert t.go("drive", 80, secs=30) + t.go("drive", 0, secs=30) == []
  assert t.go("park", 0, secs=5) == [UNLOCK_CMD]
  assert t.go("reverse", 0) == [LOCK_CMD]


def test_gear_lock_after_a_short_park_waits_until_the_car_rolls():
  t = Drive(lock_by=ds.BY_GEAR)
  t.go("park", secs=2)                       # the panda may not have seen Park yet
  assert t.go("drive", 0, secs=10) == []
  assert t.go("drive", 1) == []
  assert t.go("drive", 3) == [LOCK_CMD]


def test_gear_lock_when_the_comma_starts_out_of_park():
  t = Drive(lock_by=ds.BY_GEAR)
  assert t.go("drive", 0, secs=10) == []     # at a full stop only when it saw the car leave Park
  assert t.go("drive", 3) == [LOCK_CMD]


@pytest.mark.parametrize("gap", [{"gear": "unknown"}, {"valid": False}])
def test_no_lock_at_a_stop_after_a_gap_in_the_messages(gap):
  t = Drive(lock_by=ds.BY_GEAR, lock_wait=5)
  t.go("park", secs=5)
  assert t.go("drive", 0) + t.go(kph=30, **gap) + t.go("drive", 0, secs=20) == []   # driven meanwhile
  assert t.go("drive", 10) == [LOCK_CMD]


def test_gear_lock_waits_for_the_doors():
  t = Drive(lock_by=ds.BY_GEAR)
  t.go("park", secs=5)
  assert t.go("drive", 0, secs=10, door=True) == []
  assert t.go("drive", 0) == [LOCK_CMD]


def test_wait_after_the_shift():
  t = Drive(lock_by=ds.BY_GEAR, lock_wait=10)
  t.go("park", secs=5)
  assert t.go("drive", 0, secs=9.9) == []
  assert t.go("drive", 0, secs=0.2) == [LOCK_CMD]
  t.go("park", secs=5)
  assert t.go("drive", 30, secs=9.9) == []   # driving off doesn't shorten it: only "either" looks at the speed
  assert t.go("drive", 30, secs=0.2) == [LOCK_CMD]


def test_either_is_whichever_comes_first():
  t = Drive(lock_by=ds.BY_EITHER, lock_wait=10)
  t.go("park", secs=5)
  assert t.go("drive", 15, secs=5) == []
  assert t.go("drive", 25, secs=20) == [LOCK_CMD]
  t.go("park", secs=5)
  assert t.go("drive", 15, secs=20) == [LOCK_CMD]
  assert t.go("drive", 25, secs=20) == []


@pytest.mark.parametrize("lock_by", [ds.BY_SPEED, ds.BY_GEAR, ds.BY_EITHER])
def test_drive_only(lock_by):
  t = Drive(lock_by=lock_by, drive_only=True)
  t.go("park", secs=5)
  assert t.go("reverse", 0) + t.go("reverse", 25) + t.go("neutral", 25) == []
  assert t.go("drive", 25) == [LOCK_CMD]
  assert Drive(lock_by=lock_by, drive_only=True).go("sport", 25) == [LOCK_CMD]


# ---- locking again in the same trip ----
@pytest.mark.parametrize("lock_by", [ds.BY_SPEED, ds.BY_GEAR])
def test_lock_again(lock_by):
  for relock, after_stop, after_door in ((ds.RELOCK_NEVER, 0, 0), (ds.RELOCK_DOOR, 0, 1), (ds.RELOCK_STOP, 1, 1)):
    t = Drive(lock_by=lock_by, relock=relock)
    t.go("park", secs=5)
    assert t.go("drive", 0) + t.go("drive", 40) == [LOCK_CMD]
    assert t.go("drive", 0) == []
    assert t.go("drive", 40, secs=20) == [LOCK_CMD] * after_stop
    t.go("drive", 0, door=True)
    assert t.go("drive", 0, secs=10) == []                 # a full stop out on the road: never there
    assert t.go("drive", 40, secs=20) == [LOCK_CMD] * after_door


def test_creeping_is_not_a_stop():
  t = Drive(relock=ds.RELOCK_STOP, unlock_stop=True)
  t.go("park", secs=5)
  assert t.go("drive", 40) == [LOCK_CMD]
  for _ in range(20):
    assert t.go("drive", 1, secs=1) + t.go("drive", 0, secs=0.1) == []
  assert t.go("drive", 40) == []


# ---- unlocking ----
def test_unlock_in_park_off():
  t = Drive(unlock_park=False)
  t.go("drive", 40)
  assert t.go("park", 0, secs=60) == []


@pytest.mark.parametrize("setting,event", [("unlock_brake", {"brake": True}), ("unlock_belt", {"unbelted": True})])
def test_unlock_by_parking_brake_or_belt(setting, event):
  t = Drive(**{setting: True})
  t.go("drive", 40)
  assert t.go("drive", 0) == []
  assert t.go("drive", 0, secs=10, **event) == [UNLOCK_CMD]
  assert t.go("park", 0, secs=10, **event) == []           # already unlocked at this stop
  assert t.go("drive", 0) == []
  assert t.go("drive", 40) == [LOCK_CMD]
  assert t.go("drive", 40, secs=10, **event) == []         # never while driving, and not later either
  assert t.go("drive", 0, secs=10, **event) == []
  off = Drive()
  off.go("drive", 40)
  assert off.go("drive", 0) + off.go("drive", 0, secs=10, **event) == []


def test_already_on_at_the_start_is_no_reason_to_unlock():
  t = Drive(unlock_brake=True, unlock_belt=True, unlock_stop=True, unlock_door=ds.DOOR_ANY)
  assert t.go("park", secs=10, brake=True, unbelted=True, door=True) == []


def test_unlock_in_park_and_the_brake_the_car_sets_itself_is_one_unlock():
  t = Drive(unlock_brake=True)
  t.go("drive", 40)
  assert t.go("park", 0, secs=0.5) + t.go("park", 0, secs=10, brake=True) == [UNLOCK_CMD]
  t = Drive(unlock_brake=True, unlock_park=False)
  t.go("drive", 40)
  assert t.go("park", 0, secs=0.5) + t.go("park", 0, secs=10, brake=True) == [UNLOCK_CMD]


def test_unlock_at_every_stop_and_lock_again():
  t = Drive(unlock_stop=True, relock=ds.RELOCK_NEVER)
  t.go("park", secs=5)
  for _ in range(3):
    assert t.go("drive", 40) == [LOCK_CMD]
    assert t.go("drive", 0, secs=30) == [UNLOCK_CMD]       # what the comma unlocked it locks again, "never" or not
  assert t.go("park", 0, secs=10) == []


@pytest.mark.parametrize("choice,driver,passenger", [(ds.DOOR_OFF, 0, 0), (ds.DOOR_DRIVER, 1, 0), (ds.DOOR_ANY, 1, 1)])
def test_unlock_when_a_door_opens(choice, driver, passenger):
  for kind, count in (("driver_door", driver), ("door", passenger)):
    t = Drive(unlock_door=choice, unlock_wait=20)
    t.go("drive", 40)
    assert t.go("drive", 0) == []
    assert t.go("drive", 0, secs=5, **{kind: True}) == [UNLOCK_CMD] * count   # no wait
    assert not count or t.at[0] < 0.05
    t.go("drive", 0)
    assert t.go("drive", 40) == [LOCK_CMD]


def test_a_door_counts_after_the_unlock_in_park():
  t = Drive(unlock_door=ds.DOOR_DRIVER)
  t.go("drive", 40)
  assert t.go("park", 0, secs=10) == [UNLOCK_CMD]          # then locked by hand
  assert t.go("park", 0, secs=10, driver_door=True) == [UNLOCK_CMD]


def test_door_opened_while_moving_never_unlocks():
  t = Drive(unlock_door=ds.DOOR_ANY)
  t.go("drive", 40)
  assert t.go("drive", 40, secs=2, door=True) + t.go("drive", 0, secs=10, door=True) == []


def test_unlock_wait():
  t = Drive(unlock_wait=5)
  t.go("drive", 40)
  assert t.go("park", 0, secs=5.1) == []
  assert t.go("park", 0, secs=0.3) == [UNLOCK_CMD]
  t.go("drive", 40)
  assert t.go("park", 0, secs=3) + t.go("drive", 0) + t.go("drive", 40, secs=10) == [LOCK_CMD]   # left again: cancelled
  t = Drive(unlock_wait=5, unlock_stop=True)
  t.go("drive", 40)
  assert t.go("drive", 0, secs=4) + t.go("drive", 10, secs=1) + t.go("drive", 0, secs=4) == []   # driving off cancels it
  assert t.go("drive", 0, secs=2) == [UNLOCK_CMD]


def test_settings_change_at_once():
  t = Drive()
  t.go("park", secs=5)
  assert t.go("drive", 15) == []
  t.set(lock_speed=10)
  assert t.go("drive", 15) == [LOCK_CMD]
  t.set(unlock_park=False)
  assert t.go("park", 0) == []
  t.set(lock_by=ds.BY_OFF)
  assert t.go("drive", 50) == []
  t.set(lock_by=ds.BY_GEAR)
  assert t.go("drive", 50) == [LOCK_CMD]


def test_switched_off_during_the_wait():
  t = Drive(unlock_wait=5)
  t.go("drive", 40)
  t.go("park", 0, secs=2)
  t.set(enabled=False)
  t.go("park", 0, secs=1)
  t.set()
  assert t.go("park", 0, secs=20) == []


# ---- a command the panda refused ----
def refused(dat, src=192):
  return [(0, [(0x750, dat, src), (0xAA, bytes(8), 0)])]


def test_refused_lock_goes_out_again_once_rolling():
  t = Drive(lock_by=ds.BY_GEAR)
  t.go("park", secs=5)
  assert t.go("drive", 0) == [LOCK_CMD]
  t.d.see_refusals(refused(LOCK_CMD))
  assert t.go("drive", 0, secs=10) == []
  assert t.go("drive", 5, secs=10) == [LOCK_CMD]


def test_refused_unlock_goes_out_again():
  t = Drive()
  t.go("drive", 40)
  assert t.go("park", 0, secs=0.5) == [UNLOCK_CMD]
  t.d.see_refusals(refused(UNLOCK_CMD))
  assert t.go("park", 0, secs=10) == [UNLOCK_CMD]


def test_refusals_end_after_a_few_tries():
  t = Drive()
  sent = t.go("drive", 40, secs=0.5)
  for _ in range(20):
    t.d.see_refusals(refused(LOCK_CMD))
    again = t.go("drive", 40, secs=1.2)
    sent += again
  assert sent == [LOCK_CMD] * (1 + dl.MAX_TRIES)


@pytest.mark.parametrize("frames", [[], refused(LOCK_CMD, 128), refused(LOCK_CMD, 0), refused(UNLOCK_CMD), refused(b"\x0f\x02\x3e" + bytes(5))])
def test_other_frames_are_no_refusal(frames):
  t = Drive()
  assert t.go("drive", 40, secs=0.5) == [LOCK_CMD]
  t.d.see_refusals(frames)
  assert t.go("drive", 40, secs=10) == []


def test_late_refusal_is_ignored():
  t = Drive()
  assert t.go("drive", 40, secs=3) == [LOCK_CMD]
  t.d.see_refusals(refused(LOCK_CMD))
  assert t.go("drive", 40, secs=10) == []


# ---- what the panda lets through ----
def test_random_trips_only_send_what_the_panda_allows():
  """The panda's own rule (toyota.h): unlock at a full stop; lock while moving, or at a full stop out of Park before 5 km/h."""
  rnd = random.Random(1)
  sent = {LOCK_CMD: 0, UNLOCK_CMD: 0}
  at_a_stop = 0
  for _ in range(300):
    d = DoorLocks("toyota", ToyotaSafetyFlagsSP.DOOR_LOCKS)
    kph, gear, was_park, left_park = 0., rnd.choice(["park", "drive"]), False, False
    for _ in range(40):
      if rnd.random() < 0.3:
        d.settings = ds.DoorSettings(True, rnd.randrange(4), rnd.choice([5, 20, 60]), rnd.random() < 0.5, rnd.choice([0, 1, 3]), rnd.randrange(3),
                                     *(rnd.random() < 0.5 for _ in range(4)), rnd.randrange(3), rnd.choice([0, 1, 3]))
      target = rnd.choice([0, 0, 0, 1, 3, 6, 30, 80])
      if kph < 3:
        gear = rnd.choice(["park", "park", "reverse", "neutral", "drive", "drive", "unknown"])
      if gear == "park":
        target = 0
      door, driver_door, brake, belt = (rnd.random() < 0.3 for _ in range(4))
      for _ in range(rnd.choice([10, 50, 200, 400, 400])):
        kph += max(-0.4, min(0.15, target - kph))
        kph = 0. if kph < 0.05 else kph
        cs = NS(gearShifter=gear, vEgo=kph * KPH, vEgoCluster=kph * KPH, standstill=kph == 0, doorOpen=door or driver_door, canValid=True,
                parkingBrake=brake, seatbeltUnlatched=belt)
        # the panda sees the same messages first
        if gear != "unknown":
          left_park = gear != "park" and (left_park or was_park)
          was_park = gear == "park"
        left_park = left_park and kph <= 5
        for m in d.update(cs, driver_door):
          sent[m.dat] += 1
          at_a_stop += m.dat == LOCK_CMD and kph == 0
          assert kph == 0 if m.dat == UNLOCK_CMD else (kph > 0 or left_park)
          assert not (m.dat == LOCK_CMD and (door or driver_door or gear == "park"))
  assert min(sent.values()) > 200 and at_a_stop > 20


# ---- settings ----
class P:
  def __init__(self, **values): self.values = values
  def get_bool(self, k): return self.values[k]
  def get(self, k): return self.values[k]


def test_settings_match_the_file_and_the_defaults():
  keys = [s for s in settings_file.SETTINGS if s.key.startswith("ForkDoor")]
  assert [s.key for s in keys][0] == "ForkDoorLocks" and len(keys) == 12
  assert ds.read_settings(P(**{s.key: s.default for s in keys})) == ds.DoorSettings()
  other = {s.key: (not s.default if s.is_bool else s.high or len(s.words) - 1) for s in keys} | {"ForkDoorLocks": True, "ForkDoorLockGears": 1}
  got = ds.read_settings(P(**other))
  assert got == ds.DoorSettings(True, ds.BY_EITHER, 120, True, 30, ds.RELOCK_STOP, False, True, True, True, ds.DOOR_ANY, 30)
  source = Path(ds.__file__).read_text()
  assert sorted(re.findall(r'"(ForkDoor\w+)"', source)) == sorted(s.key for s in keys)


def test_unreadable_settings():
  assert ds.read_settings(P()) == ds.DoorSettings(enabled=False)      # not known: hands off
  bad = P(ForkDoorLocks=True, ForkDoorLockBy=7, ForkDoorLockSpeed=0, ForkDoorLockWait=-1, ForkDoorRelock="x", ForkDoorUnlockWait=None)
  assert ds.read_settings(bad) == ds.DoorSettings()


def test_driver_door_signal():
  from opendbc.car import Bus
  for fl, fr, want in ((0, 0, False), (1, 0, True), (0, 1, False)):
    vl = {"BODY_CONTROL_STATE": {"DOOR_OPEN_FL": fl, "DOOR_OPEN_FR": fr}}
    assert driver_door_open({Bus.pt: NS(vl=vl)}) is want
  assert driver_door_open({Bus.pt: NS(vl={})}) is False and driver_door_open({}) is False
  dbc = (REPO / "opendbc_repo/opendbc/dbc/generator/toyota/_toyota_2017.dbc").read_text()
  assert "SG_ DOOR_OPEN_FL " in dbc[dbc.index("BO_ 1568 BODY_CONTROL_STATE"):dbc.index("BO_ 1570 ")]


@pytest.mark.parametrize("brand,param", [("toyota", 0), ("toyota", 8), ("honda", 16)])
def test_never_sends_without_the_panda_flag(brand, param):
  d = DoorLocks(brand, param)
  t = Drive()
  d.settings = t.d.settings
  t.d = d
  assert t.go("drive", 50) + t.go("park", 0) == []


def test_wanted_only_on_tss2_with_openpilot_longitudinal():
  tss2 = int(ToyotaFlags.TSS2)
  assert wants_door_locks("toyota", tss2, True, True)
  assert not wants_door_locks("toyota", tss2, True, False)
  assert not wants_door_locks("toyota", tss2, False, True)
  assert not wants_door_locks("toyota", 0, True, True)
  assert not wants_door_locks("toyota", tss2 | int(ToyotaFlags.SECOC), True, True)
  assert not wants_door_locks("honda", tss2, True, True)


def test_commands_and_flag_match_the_panda():
  assert dl.DOOR_LOCKS == 16
  toyota_h = (REPO / "opendbc_repo/opendbc/safety/modes/toyota.h").read_text()
  assert "TOYOTA_PARAM_SP_DOOR_LOCKS = 16;" in toyota_h
  for name, cmd in (("lock", LOCK_CMD), ("unlock", UNLOCK_CMD)):
    assert f"bool {name} = door_msg == 0x{int.from_bytes(cmd, 'little'):016X}ULL;" in toyota_h
  # the lock at a full stop: the panda's limit has to stay above the one here
  limit = float(re.search(r"\(wheel_speed > (\d+)\)", toyota_h).group(1)) / 100
  assert limit == 5 and dl.FRESH_SPEED / KPH < limit - 1


def test_card_sets_the_flag_before_making_the_door_locks():
  src = (OPENPILOT / "selfdrive/car/card.py").read_text()
  ast.parse(src)
  assert src.index("set_car_specific_params(self.CP") < src.index("DoorLocks(self.CP.brand") < src.index("self.CP_SP_capnp = convert")
  assert src.index("self.CI.apply(") < src.index("self.fork_door_locks.update(CS, ") < src.index("self.pm.send('sendcan'")
  assert src.count("self.fork_door_locks.settings = read_settings(self.params)") == 2   # at the start, and once a second


def test_gear_names_exist_in_the_schema():
  schema = (REPO / "opendbc_repo/opendbc/car/car.capnp").read_text()
  enum = schema[schema.index("enum GearShifter"):]
  enum = enum[:enum.index("}")]
  assert "park @" in enum and "unknown @" in enum


def test_report_reads_the_frames():
  assert frame(1, 0x750, LOCK_CMD, 128, 21).kind == "sent"
  assert frame(1, 0x750, LOCK_CMD, 192, 21).kind == "blocked"
  assert frame(1, 0x750, b"\x0f\x02\x3e\x00\x00\x00\x00\x00", 128, 21) is None
  assert frame(1, 0x758, b"\x40\x02\x70\x11\x00\x00\x00\x00", 0, 0).what == "accepted"
  assert frame(1, 0x758, b"\x40\x03\x7f\x30\x12\x00\x00\x00", 0, 0).what == "refused (code 12)"
  assert frame(1, 0x758, b"\x0f\x02\x7e\x00\x00\x00\x00\x00", 0, 0) is None
  assert frame(1, 0x638, b"\x00\x00\x10\x00\x00\x00\x00\x00", 0, 0).what == "unlocked"
  assert frame(1, 0x638, bytes(8), 0, 0).what == "locked"


def test_report_text():
  seen = [Seen(10, "status", "unlocked"), Seen(70, "command", "lock", 20.4), Seen(70.01, "sent", "lock"), Seen(70.03, "reply", "accepted"),
          Seen(70.2, "status", "locked"), Seen(130, "park"), Seen(130.3, "command", "unlock"), Seen(130.31, "blocked", "unlock")]
  text = analyse(seen, 0.)
  assert "1:10, 20 km/h, lock: sent to the car; body computer: accepted; car says locked" in text
  assert "2:10, 0 km/h, unlock: BLOCKED by the panda; body computer: no answer seen" in text
  assert "SHIFTS INTO PARK: 1 (at 2:10)" in text
  assert "None." in analyse([], 0.) and "doesn't send that message" in analyse([], 0.)
