"""
Camry fork: offline speed limit maps for Kuwait and the rest of the GCC (param ForkGccMaps).

sunnypilot's map speed limits come from pfeiferj's mapd, which needs the country's OpenStreetMap data downloaded to the
comma. sunnypilot only offers that download on the comma 3X settings screen; the comma four screen has no page for it,
so on this car no map was ever downloaded and the map speed limit (and the sign slot's map fallback) stayed empty.

With ForkGccMaps on, mapd_manager asks mapd (once a second, cheap) to download Kuwait, Saudi Arabia, the UAE, Qatar
and Oman (Bahrain isn't in mapd's map list), retries every RETRY_S while nothing has arrived (no internet yet), and
downloads them again every REFRESH_DAYS so speed limits stay current. Kuwait is set as the map country, which is what
sunnypilot's own update check refreshes. The download uses the comma's Wi-Fi or hotspot; nothing else is sent.
"""
import json
import os
import time
from datetime import datetime

NATIONS = ["KW", "SA", "AE", "QA", "OM"]   # keys in mapd's nation_bounding_boxes.json; Bahrain has none
HOME = ("KW", "Kuwait")
RETRY_S = 600.
REFRESH_DAYS = 30


def offline_has_data(root: str) -> bool:
  path = os.path.join(root, "offline")
  if not os.path.isdir(path):
    return False
  for _, _, files in os.walk(path):
    if files:
      return True
  return False


def downloading(progress) -> bool:
  if not progress:
    return False
  if isinstance(progress, (bytes, str)):
    try:
      progress = json.loads(progress)
    except ValueError:
      return False
  total, done = int(progress.get("total_files", 0) or 0), int(progress.get("downloaded_files", 0) or 0)
  return total > 0 and done < total


class GccMaps:
  def __init__(self):
    self.last_request = -1e9

  def tick(self, params, mem_params, root: str, request, now: float | None = None, wall: float | None = None) -> bool:
    """request(nations) starts a download (mapd_manager.request_refresh_osm_location_data). True when it asked."""
    if not params.get_bool("ForkGccMaps"):
      return False
    now = time.monotonic() if now is None else now
    wall = datetime.now().timestamp() if wall is None else wall  # OsmDownloadedDate is a wall-clock timestamp
    if params.get("OsmLocationName") != HOME[0] or not params.get_bool("OsmLocal"):
      params.put_bool("OsmLocal", True)
      params.put("OsmLocationName", HOME[0])
      params.put("OsmLocationTitle", HOME[1])
      params.remove("OsmStateName")
      params.remove("OsmStateTitle")
    if downloading(params.get("OSMDownloadProgress")) or downloading(mem_params.get("OSMDownloadProgress")):
      return False
    try:
      age = wall - float(params.get("OsmDownloadedDate") or 0)
    except (TypeError, ValueError):
      age = 1e12
    asked_nations = params.get("ForkGccMapsNations") or ""
    if offline_has_data(root) and asked_nations == ",".join(NATIONS) and age < REFRESH_DAYS * 86400:
      return False
    if now - self.last_request < RETRY_S:
      return False
    self.last_request = now
    request(list(NATIONS))
    params.put("ForkGccMapsNations", ",".join(NATIONS))
    return True
