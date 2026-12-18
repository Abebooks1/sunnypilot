"""
Camry fork: the car's own report that cruise is braking, for the brake glow (param ForkBrakeGlow).

Toyota's powertrain bus carries two bits for this, both already parsed by opendbc's Toyota car state
(it reads other signals from the same messages), so reading them here changes nothing in opendbc or
the panda:
  * PCM_CRUISE (0x1D2) ACC_BRAKING: the brakes are being applied for the cruise command,
  * ESP_CONTROL (0x3B7) BRAKE_LIGHTS_ACC: the brake lights are on because cruise is slowing the car.
Either one counts. On other makes, or if the messages are missing, this reports False.
"""
from opendbc.car import Bus

SIGNALS = (("PCM_CRUISE", "ACC_BRAKING"), ("ESP_CONTROL", "BRAKE_LIGHTS_ACC"))


def acc_braking(CP, can_parsers) -> bool:
  if getattr(CP, "brand", "") != "toyota":
    return False
  cp = can_parsers.get(Bus.pt) if can_parsers else None
  if cp is None:
    return False
  vl = cp.vl
  for msg, sig in SIGNALS:
    # plain dict lookups: opendbc's parser adds a message on a missing [] lookup, which must not happen here
    if dict.__contains__(vl, msg) and dict.__getitem__(vl, msg).get(sig, 0.):
      return True
  return False
