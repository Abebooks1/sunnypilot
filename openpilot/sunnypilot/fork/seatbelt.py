"""
Camry fork: optional seatbelt check (param ForkSeatbeltOptional, default on, changes in Park only).

Stock openpilot refuses to engage (noEntry) and soft-disables when the driver's belt is unlatched. The Toyota's own
cruise and lane tracing don't, and the user asked for the same: with the setting on, an unlatched belt neither blocks
engaging nor disengages steering or cruise; a silent "Fasten Seatbelt" notice shows on the screen instead.
Software side only: the panda's Toyota safety never looks at the seatbelt. Every other engagement check is unchanged.
"""


def seatbelt_events(unlatched: bool, optional: bool) -> tuple[bool, bool]:
  """Returns (block, remind): block raises the stock seatbeltNotLatched event, remind the fork's on-screen notice."""
  if not unlatched:
    return False, False
  return (False, True) if optional else (True, False)
