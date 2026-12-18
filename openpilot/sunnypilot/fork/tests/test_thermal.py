from types import SimpleNamespace as NS

from openpilot.sunnypilot.fork.thermal import heat_summary


def _ds(cpu, gpu, mem, mx, status):
  return NS(cpuTempC=cpu, gpuTempC=gpu, memoryTempC=mem, maxTempC=mx, thermalStatus=status)


def test_normal():
  s = heat_summary(_ds([50.0, 55.0], [48.0], 45.0, 55.0, 0))
  assert s.max_c == 55.0 and s.cpu_c == 55.0 and s.status == "normal"


def test_warm_from_temperature():
  assert heat_summary(_ds([72.0], [60.0], 50.0, 72.0, 0)).status == "warm"


def test_status_from_device():
  assert heat_summary(_ds([90.0], [85.0], 70.0, 90.0, 2)).status == "hot"
  assert heat_summary(_ds([99.0], [95.0], 80.0, 99.0, 3)).status == "critical"


def test_empty_lists():
  s = heat_summary(_ds([], [], 0.0, 0.0, 0))
  assert s.max_c == 0.0 and s.status == "normal"


class _CapnpEnum:
  """Like pycapnp's _DynamicEnum: has .raw, compares, but int() on it raises TypeError."""
  def __init__(self, raw):
    self.raw = raw


def test_capnp_enum_status():
  assert heat_summary(_ds([90.0], [85.0], 70.0, 90.0, _CapnpEnum(3))).status == "critical"
