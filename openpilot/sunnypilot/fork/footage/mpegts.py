"""
Minimal MPEG-TS reader for the preview video (qcamera.ts): H.264 video, and AAC audio when the comma
records sound. Only what the comma's own muxer writes is supported: one program, one PES per frame.
"""
from dataclasses import dataclass, field

PACKET = 188
SYNC = 0x47
STREAM_H264 = 0x1B
STREAM_AAC = 0x0F
PTS_HZ = 90000


@dataclass
class Pes:
  pts: int | None
  data: bytes


@dataclass
class TsStreams:
  video: list[Pes] = field(default_factory=list)
  audio: list[Pes] = field(default_factory=list)


def _first_sync(data) -> int:
  for i in range(min(len(data), PACKET)):
    if data[i] == SYNC and (i + PACKET >= len(data) or data[i + PACKET] == SYNC):
      return i
  raise ValueError("not an MPEG-TS stream")


def _payload(pkt) -> tuple[int, bool, int]:
  """(pid, payload_unit_start, payload offset in packet) or offset -1 when there is no payload."""
  pid = ((pkt[1] & 0x1F) << 8) | pkt[2]
  pusi = bool(pkt[1] & 0x40)
  afc = (pkt[3] >> 4) & 3
  off = 4
  if afc in (2, 3):
    off += 1 + pkt[4]
  if afc == 2 or off >= PACKET:
    off = -1
  return pid, pusi, off


def parse_pts(b) -> int:
  return (((b[0] >> 1) & 7) << 30) | (b[1] << 22) | ((b[2] >> 1) << 15) | (b[3] << 7) | (b[4] >> 1)


def _pes(buf: bytes) -> Pes | None:
  if len(buf) < 9 or buf[:3] != b"\x00\x00\x01":
    return None
  flags = buf[7]
  hdr_len = buf[8]
  pts = parse_pts(buf[9:14]) if flags & 0x80 and len(buf) >= 14 else None
  return Pes(pts, bytes(buf[9 + hdr_len:]))


def _pmt_streams(section: bytes) -> dict[int, int]:
  """pid -> stream_type from a PMT section (starting at table_id)."""
  length = ((section[1] & 0x0F) << 8) | section[2]
  end = min(3 + length - 4, len(section))
  info_len = ((section[10] & 0x0F) << 8) | section[11]
  pos = 12 + info_len
  streams = {}
  while pos + 5 <= end:
    stype = section[pos]
    pid = ((section[pos + 1] & 0x1F) << 8) | section[pos + 2]
    es_len = ((section[pos + 3] & 0x0F) << 8) | section[pos + 4]
    streams[pid] = stype
    pos += 5 + es_len
  return streams


def demux(data) -> TsStreams:
  out = TsStreams()
  start = _first_sync(data)
  pmt_pid = None
  streams: dict[int, int] = {}
  bufs: dict[int, bytearray] = {}

  def flush(pid):
    buf = bufs.pop(pid, None)
    if buf is None:
      return
    pes = _pes(buf)
    if pes is None or not pes.data:
      return
    stype = streams.get(pid)
    if stype == STREAM_H264:
      out.video.append(pes)
    elif stype == STREAM_AAC:
      out.audio.append(pes)

  for p in range(start, len(data) - PACKET + 1, PACKET):
    pkt = data[p:p + PACKET]
    if pkt[0] != SYNC:
      continue
    pid, pusi, off = _payload(pkt)
    if off < 0:
      continue
    if pid == 0 and pusi:
      sec = pkt[off + 1 + pkt[off]:]
      if len(sec) >= 12 and sec[0] == 0:
        length = ((sec[1] & 0x0F) << 8) | sec[2]
        for e in range(8, min(3 + length - 4, len(sec) - 3), 4):
          if (sec[e] << 8) | sec[e + 1]:  # program 0 is the network table, not a program
            pmt_pid = ((sec[e + 2] & 0x1F) << 8) | sec[e + 3]
            break
      continue
    if pid == pmt_pid and pusi:
      sec = pkt[off + 1 + pkt[off]:]
      if len(sec) >= 12 and sec[0] == 2:
        streams = _pmt_streams(sec)
      continue
    if pid not in streams:
      continue
    if pusi:
      flush(pid)
      bufs[pid] = bytearray(pkt[off:])
    elif pid in bufs:
      bufs[pid] += pkt[off:]
  for pid in list(bufs):
    flush(pid)
  return out


@dataclass
class AdtsInfo:
  object_type: int
  sample_rate_index: int
  channels: int

  @property
  def sample_rate(self) -> int:
    rates = (96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000, 7350)
    return rates[self.sample_rate_index] if self.sample_rate_index < len(rates) else 0

  def audio_specific_config(self) -> bytes:
    v = (self.object_type << 11) | (self.sample_rate_index << 7) | (self.channels << 3)
    return v.to_bytes(2, "big")


def split_adts(data: bytes) -> tuple[AdtsInfo | None, list[bytes]]:
  """Raw AAC frames (ADTS headers removed) from an audio PES payload."""
  info = None
  frames = []
  pos = 0
  while pos + 7 <= len(data):
    if data[pos] != 0xFF or (data[pos + 1] & 0xF0) != 0xF0:
      break
    protection_absent = data[pos + 1] & 1
    flen = ((data[pos + 3] & 3) << 11) | (data[pos + 4] << 3) | (data[pos + 5] >> 5)
    hdr = 7 if protection_absent else 9
    if flen < hdr or pos + flen > len(data):
      break
    if info is None:
      info = AdtsInfo(((data[pos + 2] >> 6) & 3) + 1, (data[pos + 2] >> 2) & 0xF,
                      ((data[pos + 2] & 1) << 2) | (data[pos + 3] >> 6))
    frames.append(bytes(data[pos + hdr:pos + flen]))
    pos += flen
  return info, frames
