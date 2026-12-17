from openpilot.sunnypilot.fork import privacy


class _Params:
  def __init__(self, value):
    self.value = value

  def get_bool(self, key):
    assert key == privacy.PARAM
    return self.value


class _Broken:
  def get_bool(self, key):
    raise OSError


def test_cabin_files_detected():
  assert privacy.is_cabin_file("dcamera.hevc")
  assert privacy.is_cabin_file("2026-12-17--10-00-00--3/dcamera.hevc")
  for name in ("fcamera.hevc", "ecamera.hevc", "qcamera.ts", "qlog.zst", "rlog.zst"):
    assert not privacy.is_cabin_file(name)


def test_blocked_follows_param():
  assert privacy.blocked("dcamera.hevc", _Params(True))
  assert not privacy.blocked("dcamera.hevc", _Params(False))
  assert not privacy.blocked("fcamera.hevc", _Params(True))


def test_unreadable_setting_keeps_video_local():
  assert privacy.blocked("dcamera.hevc", _Broken())
