"""
Camry fork: optional seatbelt check (param ForkSeatbeltOptional, default on, changes in Park only).

Stock openpilot refuses to engage (noEntry) and soft-disables when the driver's belt is unlatched. The Toyota's own
cruise and lane tracing don't, and the user asked for the same: with the setting on, an unlatched belt neither blocks
engaging nor disengages steering or cruise. The user also asked for no seatbelt message under any circumstances, so
nothing is shown with the setting on, and with it off the stock check still blocks and disengages, silently
(seatbeltNotLatched / silentSeatbeltNotLatched alerts are blank and soundless).
Software side only: the panda's Toyota safety never looks at the seatbelt. Every other engagement check is unchanged.
"""


def seatbelt_blocks(unlatched: bool, optional: bool) -> bool:
  """True when the stock seatbeltNotLatched event (refuse to engage, disengage) should be raised."""
  return unlatched and not optional
