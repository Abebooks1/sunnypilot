"""Footage page: the MP4 re-wrapping must give back exactly the recorded frames, readable in any byte range."""
import os
import random
import shutil
import struct
import subprocess

import pytest

from openpilot.sunnypilot.fork.footage import h264, hevc, media, mp4, mpegts
from openpilot.sunnypilot.fork.footage.bitstream import BitReader, iter_nals, unescape_rbsp
from openpilot.sunnypilot.fork.tests import footage_fixtures as fx


def boxes(data: bytes, start: int = 0, end: int | None = None):
  end = len(data) if end is None else end
  pos = start
  while pos < end:
    size, typ = struct.unpack(">I4s", data[pos:pos + 8])
    hdr = 8
    if size == 1:
      size = struct.unpack(">Q", data[pos + 8:pos + 16])[0]
      hdr = 16
    yield typ, pos + hdr, pos + size
    pos += size


def find(data: bytes, path: list[bytes], start=0, end=None):
  for typ, a, b in boxes(data, start, end):
    if typ == path[0]:
      if len(path) == 1:
        return a, b
      inner = a + (4 if typ in (b"stsd",) else 0)
      if typ == b"stsd":
        inner = a + 8
      return find(data, path[1:], inner, b)
  return None


def track_tables(data: bytes, trak_index: int = 0):
  traks = [(a, b) for typ, a, b in boxes(data, *find(data, [b"moov"])) if typ == b"trak"]
  a, b = traks[trak_index]
  stbl = find(data, [b"mdia", b"minf", b"stbl"], a, b)
  sa, _sb = find(data, [b"stsz"], *stbl)
  count = struct.unpack(">I", data[sa + 8:sa + 12])[0]
  sizes = struct.unpack(f">{count}I", data[sa + 12:sa + 12 + 4 * count])
  ca, _cb = find(data, [b"co64"], *stbl)
  n = struct.unpack(">I", data[ca + 4:ca + 8])[0]
  offsets = struct.unpack(f">{n}Q", data[ca + 8:ca + 8 + 8 * n])
  qa, _qb = find(data, [b"stsc"], *stbl)
  m = struct.unpack(">I", data[qa + 4:qa + 8])[0]
  stsc = [struct.unpack(">III", data[qa + 8 + 12 * k:qa + 20 + 12 * k]) for k in range(m)]
  stss = find(data, [b"stss"], *stbl)
  syncs = None
  if stss:
    k = struct.unpack(">I", data[stss[0] + 4:stss[0] + 8])[0]
    syncs = struct.unpack(f">{k}I", data[stss[0] + 8:stss[0] + 8 + 4 * k])
  # expand chunk table into per-sample offsets
  per_chunk = []
  for idx, (first, spc, _) in enumerate(stsc):
    last = stsc[idx + 1][0] - 1 if idx + 1 < len(stsc) else n
    per_chunk += [spc] * (last - first + 1)
  sample_offsets = []
  for off, spc in zip(offsets, per_chunk, strict=True):
    for _ in range(spc):
      sample_offsets.append(off)
      off += sizes[len(sample_offsets) - 1]
  return sizes, sample_offsets, syncs


def test_iter_nals_and_rbsp():
  data = b"\x00\x00\x00\x01\x40\x01\x00\x00\x01\x42\x01\xaa\x00\x00\x00\x01\x44"
  assert [data[o:o + n] for o, n in iter_nals(data)] == [b"\x40\x01", b"\x42\x01\xaa", b"\x44"]
  assert unescape_rbsp(b"\x00\x00\x03\x01\x00\x00\x03\x00") == b"\x00\x00\x01\x00\x00\x00"
  r = BitReader(bytes([0b10100110, 0b01000000]))
  assert [r.ue(), r.ue(), r.ue(), r.se()] == [0, 1, 2, 2]  # 1 010 011 00100


def test_parameter_set_sizes():
  assert hevc.parse_sps(fx.HEVC_SPS).width == 526
  assert hevc.parse_sps(fx.HEVC_SPS).height == 330
  assert h264.parse_sps_size(fx.H264_SPS) == (526, 330)


@pytest.mark.parametrize("slices", [1, 3])
def test_hevc_frames_split(slices):
  data = fx.hevc_stream(frames=45, gop=20, slices=slices)
  idx = hevc.index_stream(data)
  assert len(idx.samples) == 45
  assert [k for k, s in enumerate(idx.samples) if s.keyframe] == [0, 20, 40]
  assert all(len(s.nals) == slices for s in idx.samples)
  assert (idx.vps, idx.sps, idx.pps) == (fx.HEVC_VPS, fx.HEVC_SPS, fx.HEVC_PPS)


def test_hevc_mp4_holds_every_frame(tmp_path):
  dirs = [fx.make_segment(str(tmp_path), f"0000001a--1234567890--{n}", frames=40, seed=n) for n in range(3)]
  vf = media.build_video(dirs, "road", 1766000000)
  data = vf.read(0, vf.size)
  assert data[4:8] == b"ftyp"
  assert find(data, [b"moov", b"trak", b"mdia", b"minf", b"stbl", b"stsd", b"hvc1"]) is not None
  sizes, offsets, syncs = track_tables(data)
  assert len(sizes) == 120
  assert syncs == (1, 21, 41, 61, 81, 101)
  expected = []
  for d in dirs:
    raw = open(f"{d}/fcamera.hevc", "rb").read()
    for s in hevc.index_stream(raw).samples:
      expected.append(b"".join(n.to_bytes(4, "big") + raw[o:o + n] for o, n in s.nals))
  assert [data[o:o + s] for o, s in zip(offsets, sizes, strict=True)] == expected
  rng = random.Random(1)
  for _ in range(100):
    a = rng.randrange(vf.size)
    b = min(vf.size, a + rng.randrange(1, 50000))
    assert vf.read(a, b) == data[a:b]


def test_unreadable_or_mismatched_minutes_left_out(tmp_path):
  a = fx.make_segment(str(tmp_path), "0000001a--1234567890--0")
  b = fx.make_segment(str(tmp_path), "0000001a--1234567890--1")
  c = fx.make_segment(str(tmp_path), "0000001a--1234567890--2")
  d = fx.make_segment(str(tmp_path), "0000001a--1234567890--3")
  raw = open(f"{b}/fcamera.hevc", "rb").read().replace(fx.HEVC_PPS, fx.HEVC_PPS[:-1] + b"\x41")
  open(f"{b}/fcamera.hevc", "wb").write(raw)
  open(f"{c}/fcamera.hevc", "wb").write(b"\x00\x00\x01\x40")  # cut off by a power loss
  open(f"{c}/qcamera.ts", "wb").write(b"\x47" + b"\x00" * 50)
  skipped: list[str] = []
  vf = media.build_video([a, b, c, d], "road", skipped=skipped)
  assert sorted(skipped) == [f"{b}/fcamera.hevc", f"{c}/fcamera.hevc"]
  assert len(track_tables(vf.read(0, vf.size))[0]) == 80
  skipped = []
  vf = media.build_video([a, c, d], "preview", skipped=skipped)
  assert skipped == [f"{c}/qcamera.ts"]
  with pytest.raises(ValueError):
    media.build_video([c], "road")


def test_long_clip_sound_stays_in_step(tmp_path):
  dirs = [fx.make_segment(str(tmp_path), f"0000001e--1234567890--{n}", frames=30, seed=n) for n in range(5)]
  tracks = media.preview_tracks([f"{d}/qcamera.ts" for d in dirs])
  video, audio = tracks
  # each minute: 30 frames = 1.5 s of picture, 30 AAC frames of 1024 samples at 16 kHz = 1.92 s of sound
  assert video.duration / video.timescale == pytest.approx(7.5)
  assert audio.duration / audio.timescale == pytest.approx(7.5, abs=0.07)


def test_ts_demux_and_preview_mp4(tmp_path):
  ts = fx.ts_stream(frames=30, gop=15, audio=True)
  streams = mpegts.demux(ts)
  assert len(streams.video) == 30
  assert streams.video[1].pts - streams.video[0].pts == 4500
  info, frames = mpegts.split_adts(streams.audio[0].data)
  assert (info.sample_rate, info.channels, len(frames)) == (16000, 1, 2)

  dirs = [fx.make_segment(str(tmp_path), f"0000001b--1234567890--{n}", frames=30, seed=n) for n in range(2)]
  vf = media.build_video(dirs, "preview")
  data = vf.read(0, vf.size)
  assert find(data, [b"moov", b"trak", b"mdia", b"minf", b"stbl", b"stsd", b"avc1"]) is not None
  vsizes, voffsets, vsync = track_tables(data, 0)
  asizes, aoffsets, _ = track_tables(data, 1)
  assert len(vsizes) == 60 and vsync == (1, 16, 31, 46)
  assert 40 < len(asizes) < 60  # sound past the end of each minute's picture is trimmed
  first = data[voffsets[0]:voffsets[0] + vsizes[0]]
  assert h264.nal_type(first[4]) == h264.IDR  # AUD, SPS and PPS moved to the header
  assert data[aoffsets[0]:aoffsets[0] + asizes[0]] == fx.adts_frame(40, 0)[7:]


def test_hls_playlist(tmp_path):
  dirs = [fx.make_segment(str(tmp_path), f"0000001c--1234567890--{n}", frames=40, seed=n) for n in (0, 1, 3)]
  playlist, durations = media.hls_playlist([(n, f"{d}/qcamera.ts", f"/ts/{n}.ts") for n, d in zip((0, 1, 3), dirs, strict=True)])
  assert durations == [pytest.approx(2.0)] * 3
  lines = playlist.splitlines()
  assert lines[0] == "#EXTM3U" and lines[-1] == "#EXT-X-ENDLIST"
  # the timestamps run on from 0 to 1, minute 2 is missing: one break, before minute 3
  assert lines.count("#EXT-X-DISCONTINUITY") == 1
  assert lines.index("#EXT-X-DISCONTINUITY") == lines.index("/ts/3.ts") - 2


@pytest.mark.skipif(shutil.which("ffprobe") is None, reason="ffprobe not installed")
def test_ffprobe_reads_output(tmp_path):
  dirs = [fx.make_segment(str(tmp_path), f"0000001d--1234567890--{n}", frames=40, seed=n) for n in range(2)]
  for cam in ("road", "preview"):
    vf = media.build_video(dirs, cam)
    out = tmp_path / f"{cam}.mp4"
    out.write_bytes(vf.read(0, vf.size))
    res = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_tag_string,width,height,nb_frames",
                          "-of", "csv=p=0", str(out)], capture_output=True, text=True, check=True)
    first = res.stdout.splitlines()[0]
    assert first == ("hvc1,526,330,80" if cam == "road" else "avc1,526,330,80")


def test_virtual_file_parts(tmp_path):
  f = tmp_path / "x.bin"
  f.write_bytes(bytes(range(256)) * 4)
  vf = mp4.VirtualFile([("b", b"head"), ("f", str(f), 10, 20), ("k", "blob", 5, 6), ("n", str(f), 300, 9),
                        ("f", str(f), 1000, 24)], blob_source=lambda key: b"0123456789abcdef")
  raw = bytes(range(256)) * 4
  full = b"head" + raw[10:30] + b"56789a" + b"\x00\x00\x00\x09" + raw[300:309] + raw[1000:1024]
  assert vf.size == len(full)
  for a in range(len(full)):
    for b in range(a, len(full) + 1, 7):
      assert vf.read(a, b) == full[a:b]


def test_download_survives_the_cleaner(tmp_path):
  dirs = [fx.make_segment(str(tmp_path), f"0000001f--1234567890--{n}", frames=40, seed=n) for n in range(3)]
  vf = media.build_video(dirs, "road")
  expected = vf.read(0, vf.size)
  pieces = vf.iter_range(0, vf.size, block=1000)
  got = [next(pieces)]
  shutil.rmtree(dirs[2])  # the space cleaner removes the last minute while the download runs
  got.extend(pieces)
  assert b"".join(got) == expected


def test_cut_starts_on_a_key_frame_and_ends_on_the_exact_frame():
  times = [i / 20 for i in range(100)]
  keys = [i % 20 == 0 for i in range(100)]
  assert media.cut_frames(times, keys, (0., None)) == (0, 100)
  assert media.cut_frames(times, keys, (2.5, 3.2)) == (40, 64)
  assert media.cut_frames(times, keys, (3.0, None)) == (60, 100)
  assert media.cut_frames(times, keys, (2.99, None)) == (60, 100)  # rounding beside a frame
  assert media.cut_frames(times, keys, (4.99, None)) == (80, 100)
  assert media.cut_frames(times, keys, (0., 60.)) == (0, 100)  # a minute that was cut short
  assert media.cut_frames(times, keys, (7., None)) == (0, 0)  # past its end
  assert media.cut_frames([], [], (0., None)) == (0, 0)


def test_clip_cut_inside_minutes(tmp_path):
  segs = [fx.make_segment(str(tmp_path), f"0000002a--abcdef1234--{n}", frames=100, seed=n) for n in range(3)]
  whole = media.hevc_track([os.path.join(s, "fcamera.hevc") for s in segs])
  vf = media.build_video(segs, "road", cuts={segs[0]: (3.4, None), segs[2]: (0., 1.5)})
  track = media.hevc_track([os.path.join(s, "fcamera.hevc") for s in segs],
                           cuts={os.path.join(segs[0], "fcamera.hevc"): (3.4, None), os.path.join(segs[2], "fcamera.hevc"): (0., 1.5)})
  assert [s.parts for s in track.samples] == [s.parts for s in whole.samples[60:230]]
  assert track.samples[0].sync
  data = vf.read(0, vf.size)
  assert len(data) == vf.size and data.endswith(whole_bytes(track))
  # one minute, cut on both sides
  one = media.hevc_track([os.path.join(segs[1], "fcamera.hevc")], cuts={os.path.join(segs[1], "fcamera.hevc"): (1.0, 2.0)})
  assert [s.parts for s in one.samples] == [s.parts for s in whole.samples[120:140]]
  with pytest.raises(ValueError):
    media.build_video(segs[:1], "road", cuts={segs[0]: (9., None)})


def whole_bytes(track):
  out = b""
  for s in track.samples[-3:]:
    for _, path, off, length in s.parts:
      with open(path, "rb") as f:
        f.seek(off)
        out += length.to_bytes(4, "big") + f.read(length)
  return out


def test_preview_cut_keeps_sound_with_the_picture(tmp_path):
  seg = fx.make_segment(str(tmp_path), "0000002a--abcdef1234--0", frames=300, seed=4)
  ts = os.path.join(seg, "qcamera.ts")
  video, audio = media.preview_tracks([ts])
  cut_video, cut_audio = media.preview_tracks([ts], cuts={ts: (6.2, 9.0)})
  # the preview has a key frame every 15 frames: 6.0 s to 9.0 s
  assert [s.parts for s in cut_video.samples] == [s.parts for s in video.samples[120:180]]
  first = next(i for i, s in enumerate(audio.samples) if s.parts == cut_audio.samples[0].parts)
  assert abs(first * 1024 / audio.timescale - 6.0) <= 0.5 * 1024 / audio.timescale + 1e-6
  assert abs(cut_audio.duration / cut_audio.timescale - 3.0) < 0.05
  assert cut_audio.samples[1].parts == audio.samples[first + 1].parts
