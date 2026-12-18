"""
HEVC (H.265) Annex-B parsing for the comma's raw camera files (fcamera, ecamera, dcamera .hevc).

encoderd writes the parameter sets at the start of every segment file and then one access unit per
frame, with no B-frames and every intra frame an IDR, at a fixed 20 frames per second.
"""
import struct
from dataclasses import dataclass, field

from openpilot.sunnypilot.fork.footage.bitstream import BitReader, iter_nals, unescape_rbsp

VPS, SPS, PPS, AUD = 32, 33, 34, 35
PREFIX_SEI, SUFFIX_SEI = 39, 40
PARAMETER_SETS = (VPS, SPS, PPS)


def nal_type(first_byte: int) -> int:
  return (first_byte >> 1) & 0x3F


def is_vcl(t: int) -> bool:
  return t < 32


def is_irap(t: int) -> bool:
  return 16 <= t <= 23


def starts_new_au(t: int) -> bool:
  # non-VCL NAL units that may only come before the first slice of an access unit
  return t in (VPS, SPS, PPS, AUD, PREFIX_SEI) or 41 <= t <= 44 or 48 <= t <= 55


@dataclass
class HevcSample:
  nals: list[tuple[int, int]] = field(default_factory=list)  # (offset, length) in the file
  keyframe: bool = False

  @property
  def size(self) -> int:
    return sum(4 + n for _, n in self.nals)


@dataclass
class HevcIndex:
  vps: bytes
  sps: bytes
  pps: bytes
  samples: list[HevcSample]


def index_stream(buf) -> HevcIndex:
  """Split a raw HEVC stream into frames. Parameter sets are kept apart (they go in the MP4 header)."""
  params: dict[int, bytes] = {}
  samples: list[HevcSample] = []
  cur: HevcSample | None = None
  cur_has_vcl = False
  for off, length in iter_nals(buf):
    if length < 3:
      continue
    t = nal_type(buf[off])
    if t in PARAMETER_SETS:
      params.setdefault(t, bytes(buf[off:off + length]))
    if is_vcl(t):
      first_slice = buf[off + 2] >> 7
      if cur is None or (first_slice and cur_has_vcl):
        cur = HevcSample()
        samples.append(cur)
        cur_has_vcl = False
      cur.nals.append((off, length))
      cur_has_vcl = True
      if is_irap(t):
        cur.keyframe = True
    elif starts_new_au(t):
      if cur is not None and cur_has_vcl:
        cur = None  # the next slice opens a new frame
      if t in (PREFIX_SEI,):
        if cur is None:
          cur = HevcSample()
          samples.append(cur)
          cur_has_vcl = False
        cur.nals.append((off, length))
    elif t == SUFFIX_SEI and cur is not None:
      cur.nals.append((off, length))
  missing = [n for n, t in (("VPS", VPS), ("SPS", SPS), ("PPS", PPS)) if t not in params]
  if missing:
    raise ValueError(f"no {', '.join(missing)} in stream")
  samples = [s for s in samples if any(is_vcl(nal_type(buf[o])) for o, _ in s.nals)]
  # a file must start on a keyframe to decode on its own; drop anything before the first one
  while samples and not samples[0].keyframe:
    samples.pop(0)
  return HevcIndex(params[VPS], params[SPS], params[PPS], samples)


@dataclass
class HevcSps:
  width: int
  height: int
  chroma_format_idc: int
  bit_depth_luma_minus8: int
  bit_depth_chroma_minus8: int
  max_sub_layers_minus1: int
  temporal_id_nesting: int
  ptl: bytes  # 12 bytes: profile space/tier/idc, compatibility flags, constraint flags, level


def parse_sps(sps: bytes) -> HevcSps:
  rbsp = unescape_rbsp(sps[2:])  # skip the 2 byte NAL header
  r = BitReader(rbsp)
  r.u(4)  # sps_video_parameter_set_id
  max_sub_layers_minus1 = r.u(3)
  nesting = r.u(1)
  ptl = rbsp[1:13]
  r.skip(96)  # general profile_tier_level
  sub_profile, sub_level = [], []
  for _ in range(max_sub_layers_minus1):
    sub_profile.append(r.u(1))
    sub_level.append(r.u(1))
  if max_sub_layers_minus1 > 0:
    r.skip(2 * (8 - max_sub_layers_minus1))
  for i in range(max_sub_layers_minus1):
    if sub_profile[i]:
      r.skip(88)
    if sub_level[i]:
      r.skip(8)
  r.ue()  # sps_seq_parameter_set_id
  chroma = r.ue()
  if chroma == 3:
    r.u(1)  # separate_colour_plane_flag
  width = r.ue()
  height = r.ue()
  if r.u(1):  # conformance_window_flag
    sub_w = 2 if chroma in (1, 2) else 1
    sub_h = 2 if chroma == 1 else 1
    left, right, top, bottom = r.ue(), r.ue(), r.ue(), r.ue()
    width -= sub_w * (left + right)
    height -= sub_h * (top + bottom)
  depth_luma = r.ue()
  depth_chroma = r.ue()
  return HevcSps(width, height, chroma, depth_luma, depth_chroma, max_sub_layers_minus1, nesting, ptl)


def hvcc(vps: bytes, sps: bytes, pps: bytes) -> tuple[bytes, HevcSps]:
  """HEVCDecoderConfigurationRecord for an 'hvc1' sample entry (parameter sets only in the header)."""
  info = parse_sps(sps)
  out = bytearray([1])
  out += info.ptl
  out += struct.pack(">HBBBBH", 0xF000, 0xFC, 0xFC | info.chroma_format_idc, 0xF8 | info.bit_depth_luma_minus8,
                     0xF8 | info.bit_depth_chroma_minus8, 0)
  out.append(((info.max_sub_layers_minus1 + 1) << 3) | (info.temporal_id_nesting << 2) | 3)
  out.append(3)
  for t, nal in ((VPS, vps), (SPS, sps), (PPS, pps)):
    out += struct.pack(">BHH", 0x80 | t, 1, len(nal)) + nal
  return bytes(out), info
