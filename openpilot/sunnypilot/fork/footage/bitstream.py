"""Bit reading and Annex-B helpers shared by the H.264, HEVC and MPEG-TS code."""
from collections.abc import Iterator

START_CODE = b"\x00\x00\x01"


def unescape_rbsp(data: bytes) -> bytes:
  """Drop emulation prevention bytes (00 00 03 -> 00 00) so header fields can be read."""
  return bytes(data).replace(b"\x00\x00\x03", b"\x00\x00")


class BitReader:
  def __init__(self, data: bytes):
    self.data = data
    self.pos = 0  # in bits

  def u(self, n: int) -> int:
    value = 0
    for _ in range(n):
      byte = self.data[self.pos >> 3]
      value = (value << 1) | ((byte >> (7 - (self.pos & 7))) & 1)
      self.pos += 1
    return value

  def skip(self, n: int) -> None:
    self.pos += n

  def ue(self) -> int:
    zeros = 0
    while self.u(1) == 0:
      zeros += 1
      if zeros > 31:
        raise ValueError("bad exp-golomb code")
    return (1 << zeros) - 1 + (self.u(zeros) if zeros else 0)

  def se(self) -> int:
    k = self.ue()
    return (k + 1) // 2 if k & 1 else -(k // 2)


def iter_nals(buf, start: int = 0, end: int | None = None) -> Iterator[tuple[int, int]]:
  """Yield (offset, length) of each NAL unit in an Annex-B byte stream (bytes, bytearray or mmap)."""
  end = len(buf) if end is None else end
  pos = buf.find(START_CODE, start, end)
  while pos != -1:
    nal_start = pos + 3
    nxt = buf.find(START_CODE, nal_start, end)
    nal_end = end if nxt == -1 else nxt
    # zero bytes before the next start code belong to it (4-byte start codes, trailing_zero_8bits)
    while nal_end > nal_start and buf[nal_end - 1] == 0:
      nal_end -= 1
    if nal_end > nal_start:
      yield nal_start, nal_end - nal_start
    pos = nxt
