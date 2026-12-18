"""The comma's addresses on the local network, for the address shown on its screen."""
import fcntl
import ipaddress
import socket
import struct
import time

PORT = 5050
SIOCGIFADDR = 0x8915
SKIP_PREFIXES = ("lo", "rmnet", "ccmni", "wwan", "dummy", "docker", "tun")

_cache: tuple[float, list[str]] = (-1e9, [])


def _iface_ip(name: str) -> str | None:
  try:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
      res = fcntl.ioctl(s.fileno(), SIOCGIFADDR, struct.pack("256s", name[:15].encode()))
    return socket.inet_ntoa(res[20:24])
  except OSError:
    return None


def lan_addresses() -> list[str]:
  """Private IPv4 addresses, Wi-Fi first. Cached for a few seconds (the settings screen asks every frame)."""
  global _cache
  now = time.monotonic()
  if now - _cache[0] < 5:
    return _cache[1]
  found: list[tuple[int, str]] = []
  try:
    names = [n for _, n in socket.if_nameindex()]
  except OSError:
    names = []
  for name in names:
    if name.startswith(SKIP_PREFIXES):
      continue
    ip = _iface_ip(name)
    if ip and ipaddress.ip_address(ip).is_private:
      found.append((0 if name.startswith("wlan") else 1, ip))
  ips = [ip for _, ip in sorted(found)]
  _cache = (now, ips)
  return ips


def page_url() -> str | None:
  ips = lan_addresses()
  return f"http://{ips[0]}:{PORT}" if ips else None


def client_allowed(address: str) -> bool:
  """Only answer devices on the local network (or the comma itself)."""
  try:
    ip = ipaddress.ip_address(address)
  except ValueError:
    return False
  if ip.version == 6 and ip.ipv4_mapped:
    ip = ip.ipv4_mapped
  return ip.is_private or ip.is_loopback or ip.is_link_local


def host_allowed(host: str | None) -> bool:
  """Refuse requests sent under an outside web name (protects against DNS rebinding from a web page)."""
  if not host:
    return False
  h = host.strip().lower()
  if h.startswith("["):
    h = h[1:h.find("]")] if "]" in h else h
  elif h.count(":") == 1:
    h = h.rsplit(":", 1)[0]
  try:
    ipaddress.ip_address(h)
    return True
  except ValueError:
    pass
  return h == "localhost" or h.endswith(".local") or ("." not in h and h != "")
