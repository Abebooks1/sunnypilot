"""
Camry fork: optional seatbelt check (param ForkSeatbeltOptional, default on, changes in Park only).

Stock openpilot refuses to engage (noEntry) and soft-disables when the driver's belt is unlatched. The Toyota's own
cruise and lane tracing don't, and the user asked for the same: with the setting on, an unlatched belt neither blocks
engaging nor disengages steering or cruise, and no seatbelt message is shown. With it off the stock check blocks and
disengages, and its "Seatbelt Unlatched" message shows only then (on an engage attempt or the disengage), the one case
the user wants a reason shown. No notice at car start in either case.
Software side only: the panda's Toyota safety never looks at the seatbelt. Every other engagement check is unchanged.
"""


def seatbelt_blocks(unlatched: bool, optional: bool) -> bool:
  """True when the stock seatbeltNotLatched event (refuse to engage, disengage) should be raised."""
  return unlatched and not optional
