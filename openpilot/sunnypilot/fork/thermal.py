"""
Camry fork: read the comma's own temperature figures for the screen.

Only reads deviceState; it does not change fan, throttling or shutdown
behaviour, which stay with hardwared.
"""
from dataclasses import dataclass

# deviceState.thermalStatus enum order: ok, warmDEPRECATED, overheated, critical
STATUS_NAMES = ("normal", "warm", "hot", "critical")
WARM_C = 70.0  # readout turns amber from here even while status is still ok


@dataclass
class HeatSummary:
  max_c: float
  cpu_c: float
  gpu_c: float
  memory_c: float
  level: int  # 0 normal, 1 warm, 2 hot, 3 critical

  @property
  def status(self) -> str:
    return STATUS_NAMES[self.level]


def _hottest(values) -> float:
  values = [float(v) for v in values]
  return max(values) if values else 0.0


def heat_summary(device_state) -> HeatSummary:
  cpu = _hottest(device_state.cpuTempC)
  gpu = _hottest(device_state.gpuTempC)
  mem = float(device_state.memoryTempC)
  max_c = max(float(device_state.maxTempC), cpu, gpu, mem)
  status = device_state.thermalStatus
  # pycapnp enum fields have no int() conversion (only .raw), so int(status) would raise every frame
  level = min(max(int(getattr(status, "raw", status)), 0), 3)
  if level == 0 and max_c >= WARM_C:
    level = 1
  return HeatSummary(max_c, cpu, gpu, mem, level)
