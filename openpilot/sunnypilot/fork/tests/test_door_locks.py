"""Automatic door locks (ForkDoorLocks): lock once at 20 km/h, unlock once in Park, the driver's buttons always win."""
import ast
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from opendbc.car.toyota.values import ToyotaFlags
from opendbc.sunnypilot.car.toyota.values import ToyotaSafetyFlagsSP
from openpilot.sunnypilot.fork import door_locks as dl
from openpilot.sunnypilot.fork.door_locks import LOCK_CMD, UNLOCK_CMD, DoorLocks, wants_door_locks
from openpilot.sunnypilot.fork.door_report import Seen, analyse, frame

OPENPILOT = Path(__file__).resolve().parents[3]
REPO = OPENPILOT.parent
KPH = 1 / 3.6


class Drive:
  def __init__(self, enabled=True, param=ToyotaSafetyFlagsSP.DOOR_LOCKS):
    self.d = DoorLocks("toyota", param)
    self.d.enabled = enabled

  def go(self, gear="drive", kph=0., secs=1., door=False, valid=True, standstill=None):
    """Runs the step for a while and returns the commands sent."""
    cs = NS(gearShifter=gear, vEgoCluster=kph * KPH, standstill=kph == 0 if standstill is None else standstill, doorOpen=door, canValid=valid)
    out = []
    for _ in range(round(secs * 100)):
      out += self.d.update(cs)
    assert all(m.address == 0x750 and m.src == 0 for m in out)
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
  t.d.enabled = True                          # no late unlock, works from the next shift
  assert t.go("park", 0) == []
  assert t.go("drive", 50) == [LOCK_CMD]


@pytest.mark.parametrize("brand,param", [("toyota", 0), ("toyota", 8), ("honda", 16)])
def test_never_sends_without_the_panda_flag(brand, param):
  d = DoorLocks(brand, param)
  t = Drive()
  t.d = d
  d.enabled = True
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


def test_card_sets_the_flag_before_making_the_door_locks():
  src = (OPENPILOT / "selfdrive/car/card.py").read_text()
  ast.parse(src)
  assert src.index("set_car_specific_params(self.CP") < src.index("DoorLocks(self.CP.brand") < src.index("self.CP_SP_capnp = convert")
  assert src.index("self.CI.apply(") < src.index("self.fork_door_locks.update(CS)") < src.index("self.pm.send('sendcan'")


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
