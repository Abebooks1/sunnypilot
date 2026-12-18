"""H.264 helpers for the small preview video (qcamera.ts): SPS size parsing and the avcC record."""
from openpilot.sunnypilot.fork.footage.bitstream import BitReader, unescape_rbsp

SLICE, IDR, SEI, SPS, PPS, AUD = 1, 5, 6, 7, 8, 9
HIGH_PROFILES = (100, 110, 122, 244, 44, 83, 86, 118, 128, 138, 139, 134, 135)


def nal_type(first_byte: int) -> int:
  return first_byte & 0x1F


def _skip_scaling_list(r: BitReader, size: int) -> None:
  last = nxt = 8
  for _ in range(size):
    if nxt != 0:
      nxt = (last + r.se() + 256) % 256
    last = nxt if nxt != 0 else last


def parse_sps(sps: bytes) -> dict:
  """width, height, chroma_format_idc and bit depths from an H.264 SPS."""
  r = BitReader(unescape_rbsp(sps[1:]))
  profile = r.u(8)
  r.u(16)  # constraint flags, level
  r.ue()  # seq_parameter_set_id
  chroma = 1
  depth_luma = depth_chroma = 0
  if profile in HIGH_PROFILES:
    chroma = r.ue()
    if chroma == 3:
      r.u(1)
    depth_luma = r.ue()
    depth_chroma = r.ue()
    r.u(1)
    if r.u(1):  # seq_scaling_matrix_present_flag
      for i in range(8 if chroma != 3 else 12):
        if r.u(1):
          _skip_scaling_list(r, 16 if i < 6 else 64)
  r.ue()  # log2_max_frame_num_minus4
  poc_type = r.ue()
  if poc_type == 0:
    r.ue()
  elif poc_type == 1:
    r.u(1)
    r.se()
    r.se()
    for _ in range(r.ue()):
      r.se()
  r.ue()  # max_num_ref_frames
  r.u(1)
  width_mbs = r.ue() + 1
  height_units = r.ue() + 1
  frame_mbs_only = r.u(1)
  if not frame_mbs_only:
    r.u(1)
  r.u(1)  # direct_8x8_inference_flag
  width = width_mbs * 16
  height = (2 - frame_mbs_only) * height_units * 16
  if r.u(1):  # frame_cropping_flag
    left, right, top, bottom = r.ue(), r.ue(), r.ue(), r.ue()
    crop_x = 2 if chroma in (1, 2) else 1
    crop_y = (2 if chroma == 1 else 1) * (2 - frame_mbs_only)
    width -= crop_x * (left + right)
    height -= crop_y * (top + bottom)
  return {"width": width, "height": height, "profile": profile, "chroma": chroma,
          "depth_luma": depth_luma, "depth_chroma": depth_chroma}


def parse_sps_size(sps: bytes) -> tuple[int, int]:
  info = parse_sps(sps)
  return info["width"], info["height"]


def avcc(sps: bytes, pps: bytes) -> bytes:
  out = (bytes([1, sps[1], sps[2], sps[3], 0xFF, 0xE1]) + len(sps).to_bytes(2, "big") + sps +
         b"\x01" + len(pps).to_bytes(2, "big") + pps)
  if sps[1] in (100, 110, 122, 144):
    # High profiles carry chroma format and bit depths too (ISO/IEC 14496-15 5.3.3.1.2); strict players expect them
    info = parse_sps(sps)
    out += bytes([0xFC | info["chroma"], 0xF8 | info["depth_luma"], 0xF8 | info["depth_chroma"], 0])
  return out
