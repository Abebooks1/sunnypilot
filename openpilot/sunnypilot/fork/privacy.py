"""
Camry fork: keep cabin (driver) camera video on the device.

With ForkCabinCamLocalOnly on (the default in this fork), driver camera
video files are never offered to the comma or sunnylink uploaders, are
refused when an upload is requested remotely, and can't be cut into clips
remotely. Recording itself is unchanged, so the files stay available on the
device (for example over SSH). The fork's footage page leaves cabin video out
while this is on. Driver monitoring is not
affected: it runs on the device and only its results go into the logs.
"""
import os

from openpilot.common.params import Params

PARAM = "ForkCabinCamLocalOnly"
CABIN_PREFIX = "dcamera"


def is_cabin_file(fn: str) -> bool:
  return os.path.basename(fn).startswith(CABIN_PREFIX)


def cabin_local_only(params: Params | None = None) -> bool:
  try:
    return (params or Params()).get_bool(PARAM)
  except Exception:
    return True  # if the setting can't be read, keep the video on the device


def blocked(fn: str, params: Params | None = None) -> bool:
  return is_cabin_file(fn) and cabin_local_only(params)
