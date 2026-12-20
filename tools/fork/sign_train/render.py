#!/usr/bin/env python3
"""
Camry fork: synthetic training pictures for the Kuwait speed sign reader (sunnypilot/fork/sign_reader/kuwait).

Draws round speed limit signs the way they look in Kuwait and the rest of the GCC (white disc, red ring, black number
in km/h): Western digits alone, Arabic-Indic digits underneath (Kuwait, UAE), Arabic-Indic digits on top (older Saudi
signs), Arabic-Indic digits alone, a small unit line, on backing plates or next to another sign (Saudi per-vehicle
boards), at the small sizes and poor quality a dashcam sees, plus
things that must NOT be read as a speed: other round red signs (no entry, weight, height, no overtaking, no parking,
blank ring), blue minimum speed discs, tail lights, red/white barriers and random background. Each picture is cropped
the way the ring finder crops a found ring (a square a little larger than the ring, slightly off centre).

Only fonts installed on this computer are used; none are shipped.
"""
import io
import math

import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

SPEEDS = [20, 25, 30, 40, 45, 50, 60, 70, 80, 90, 100, 110, 120, 130, 140]
CLASSES = [str(s) for s in SPEEDS] + ["none"]
NONE = len(CLASSES) - 1

TRAIN_FONTS = [
  "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
  "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
  "/usr/share/fonts/truetype/crosextra/Carlito-Bold.ttf",
  "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
  "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
  "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
  "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
  "/usr/share/fonts/truetype/crosextra/Carlito-Regular.ttf",
]
TEST_FONTS = ["/usr/share/fonts/opentype/inter/Inter-Bold.otf"]  # never used for training: tests fonts it hasn't seen
ARABIC_FONTS = ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/usr/share/fonts/truetype/freefont/FreeSerifBold.ttf",
                "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/freefont/FreeSerif.ttf"]
ARABIC_DIGITS = str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")

S = 192          # drawing canvas
D = 128          # sign diameter on the canvas
_font_cache: dict = {}


def font(path, size):
  key = (path, size)
  if key not in _font_cache:
    _font_cache[key] = ImageFont.truetype(path, size)
  return _font_cache[key]


def background(rng):
  kind = rng.random()
  if kind < 0.45:   # sky
    top, bot = [rng.randint(120, 215) for _ in range(3)], [rng.randint(170, 245) for _ in range(3)]
    t = np.linspace(0, 1, S)[:, None, None]
    img = (np.array(top) * (1 - t) + np.array(bot) * t) * np.ones((S, S, 3))
  elif kind < 0.75:  # buildings, desert, trees: blocks of colour
    img = np.ones((S, S, 3)) * np.array([rng.randint(60, 220) for _ in range(3)])
    for _ in range(rng.randint(2, 8)):
      x0, y0 = rng.randint(0, S), rng.randint(0, S)
      img[y0:y0 + rng.randint(10, 120), x0:x0 + rng.randint(10, 120)] = [rng.randint(30, 230) for _ in range(3)]
  else:              # textured noise
    img = np.random.default_rng(rng.randint(0, 1 << 30)).normal(rng.randint(60, 200), rng.randint(10, 50), (S, S, 1)) * np.ones(3)
  return Image.fromarray(np.clip(img, 0, 255).astype(np.uint8))


def red(rng):
  return (rng.randint(170, 235), rng.randint(0, 50), rng.randint(15, 60))


def white(rng):
  v = rng.randint(200, 250)
  return (v, v - rng.randint(0, 12), v - rng.randint(0, 25))


def disc(dr, c, r, fill):
  dr.ellipse([c - r, c - r, c + r, c + r], fill=fill)


def draw_text(img, text, path, height, cx, cy, max_w, rng, colour):
  f = font(path, 100)
  mask = f.getmask(text)
  bw, bh = mask.size
  m = Image.frombytes("L", (bw, bh), bytes(mask))
  # vary the letter shapes beyond the installed fonts: stroke weight, slant
  r = rng.random()
  if r < 0.25:
    m = m.filter(ImageFilter.MaxFilter(rng.choice([3, 5])))      # bolder
  elif r < 0.4:
    m = m.filter(ImageFilter.MinFilter(3))                        # lighter
  if rng.random() < 0.2:
    sh = rng.uniform(-0.18, 0.18)
    m = m.transform((bw + int(abs(sh) * bh), bh), Image.AFFINE, (1, sh, -max(sh, 0) * bh, 0, 1, 0), resample=Image.BILINEAR)
    bw = m.size[0]
  scale = height / bh
  w = max(1, int(bw * scale * rng.uniform(0.72, 1.08)))
  w = min(w, int(max_w))
  m = m.resize((w, max(1, int(height))), Image.LANCZOS)
  layer = Image.new("RGB", m.size, colour)
  img.paste(layer, (int(cx - m.size[0] / 2), int(cy - m.size[1] / 2)), m)


def mounting(img, rng):
  """Backing plates and neighbouring signs seen around a sign in the GCC (e.g. Saudi per-vehicle speed boards)."""
  dr = ImageDraw.Draw(img)
  c = S // 2
  r = rng.random()
  if r < 0.15:    # white or yellow rectangular backing plate
    col = rng.choice([(235, 235, 230), (230, 200, 40), (40, 90, 170)])
    dr.rectangle([c - D * 0.62, c - D * 0.62, c + D * 0.62, c + D * 0.62 + rng.randint(0, 60)], fill=col)
  elif r < 0.27:  # the next sign on a per-vehicle board, left or right
    side = rng.choice([-1, 1])
    dr.rectangle([0, c - D * 0.6, S, c + D * 0.6], fill=(235, 235, 230))
    x = c + side * D * rng.uniform(1.08, 1.2)
    disc(dr, x, D / 2, red(rng))
    disc(dr, x, D / 2 * 0.78, white(rng))
  return img


def speed_sign(rng, value, fonts):
  img = mounting(background(rng), rng)
  dr = ImageDraw.Draw(img)
  c = S // 2
  ring = rng.uniform(0.09, 0.14)
  disc(dr, c, D / 2, red(rng))
  disc(dr, c, D / 2 * (1 - 2 * ring), white(rng))
  inner = D * (1 - 2 * ring)
  txt = str(value)
  colour = (rng.randint(0, 40),) * 3
  fnt = rng.choice(fonts)
  ar = txt.translate(ARABIC_DIGITS)
  layout = rng.random()
  if layout < 0.17:     # Kuwait / UAE: Western number, Arabic-Indic digits small underneath
    draw_text(img, txt, fnt, inner * rng.uniform(0.30, 0.36), c, c - inner * 0.13, inner * 0.78, rng, colour)
    draw_text(img, ar, rng.choice(ARABIC_FONTS), inner * rng.uniform(0.18, 0.24), c, c + inner * 0.22, inner * 0.6, rng, colour)
  elif layout < 0.32:   # Saudi (older signs): Arabic-Indic digits on top, Western number underneath
    draw_text(img, ar, rng.choice(ARABIC_FONTS), inner * rng.uniform(0.26, 0.32), c, c - inner * 0.15, inner * 0.7, rng, colour)
    draw_text(img, txt, fnt, inner * rng.uniform(0.22, 0.28), c, c + inner * 0.2, inner * 0.7, rng, colour)
  elif layout < 0.40:   # Arabic-Indic digits only (older Saudi / Oman signs)
    draw_text(img, ar, rng.choice(ARABIC_FONTS), inner * rng.uniform(0.38, 0.48), c, c, inner * 0.8, rng, colour)
  elif layout < 0.45:   # number with a small unit line (km/h or its Arabic short form)
    draw_text(img, txt, fnt, inner * rng.uniform(0.34, 0.4), c, c - inner * 0.08, inner * 0.8, rng, colour)
    draw_text(img, rng.choice(["km/h", "km", "كم/س", "كم"]), rng.choice(ARABIC_FONTS), inner * rng.uniform(0.1, 0.14),
              c, c + inner * 0.26, inner * 0.5, rng, colour)
  else:
    h = inner * rng.uniform(0.40, 0.52) * (0.9 if len(txt) == 3 else 1.0)
    draw_text(img, txt, fnt, h, c, c + rng.uniform(-0.03, 0.03) * inner, inner * (0.86 if len(txt) == 3 else 0.75), rng, colour)
  return img


def other_round_sign(rng, fonts):
  img = mounting(background(rng), rng)
  dr = ImageDraw.Draw(img)
  c = S // 2
  ring = rng.uniform(0.09, 0.14)
  inner = D * (1 - 2 * ring)
  kind = rng.randint(0, 9)
  if kind == 0:   # no entry
    disc(dr, c, D / 2, red(rng))
    dr.rectangle([c - inner * 0.4, c - inner * 0.1, c + inner * 0.4, c + inner * 0.1], fill=white(rng))
    return img
  if kind == 1:   # blue minimum speed disc with a white number (Western or Arabic-Indic digits)
    disc(dr, c, D / 2, (rng.randint(0, 40), rng.randint(60, 110), rng.randint(150, 210)))
    num = str(rng.choice(SPEEDS))
    if rng.random() < 0.3:
      num, f = num.translate(ARABIC_DIGITS), rng.choice(ARABIC_FONTS)
    else:
      f = rng.choice(fonts)
    draw_text(img, num, f, inner * 0.45, c, c, inner * 0.8, rng, (240, 240, 240))
    return img
  if kind == 2:   # no parking / no stopping (blue with red ring and slash)
    disc(dr, c, D / 2, red(rng))
    disc(dr, c, D / 2 * (1 - 2 * ring), (rng.randint(0, 40), rng.randint(60, 110), rng.randint(150, 210)))
    dr.line([c - inner * 0.35, c - inner * 0.35, c + inner * 0.35, c + inner * 0.35], fill=red(rng), width=int(D * ring))
    if rng.random() < 0.5:
      dr.line([c - inner * 0.35, c + inner * 0.35, c + inner * 0.35, c - inner * 0.35], fill=red(rng), width=int(D * ring))
    return img
  disc(dr, c, D / 2, red(rng))
  disc(dr, c, D / 2 * (1 - 2 * ring), white(rng))
  k = (0, 0, 0)
  if kind == 3:   # weight / height / width limits: a number with a unit
    txt = rng.choice([f"{rng.randint(2, 40)}t", f"{rng.randint(2, 5)}.{rng.randint(0, 9)}m", f"{rng.randint(2, 5)}m",
                      f"{rng.randint(2, 15)}T"])
    draw_text(img, txt, rng.choice(fonts), inner * 0.38, c, c, inner * 0.8, rng, k)
  elif kind == 4:  # blank ring (no vehicles)
    pass
  elif kind == 5:  # vehicle shapes (no trucks, no overtaking): blobs
    for _ in range(rng.randint(1, 2)):
      x = c + rng.uniform(-0.25, 0.1) * inner
      dr.rounded_rectangle([x - inner * 0.18, c - inner * 0.15, x + inner * 0.18, c + inner * 0.15], radius=6,
                           fill=rng.choice([k, red(rng)]))
      dr.ellipse([x - inner * 0.14, c + inner * 0.1, x - inner * 0.06, c + inner * 0.2], fill=k)
      dr.ellipse([x + inner * 0.06, c + inner * 0.1, x + inner * 0.14, c + inner * 0.2], fill=k)
  elif kind == 6:  # turn arrows with a slash
    dr.line([c, c + inner * 0.3, c, c - inner * 0.1], fill=k, width=int(inner * 0.08))
    dr.line([c, c - inner * 0.1, c + rng.choice([-1, 1]) * inner * 0.25, c - inner * 0.1], fill=k, width=int(inner * 0.08))
    dr.line([c - inner * 0.35, c - inner * 0.35, c + inner * 0.35, c + inner * 0.35], fill=red(rng), width=int(D * ring))
  elif kind == 7:  # letters (e.g. a horn, "P", text)
    draw_text(img, rng.choice(["P", "STOP", "X", "H", "A", "!", "km"]), rng.choice(fonts), inner * 0.4, c, c, inner * 0.8, rng, k)
  else:            # end of limit: grey number with a diagonal bar
    disc(dr, c, D / 2, white(rng))
    dr.ellipse([c - D / 2, c - D / 2, c + D / 2, c + D / 2], outline=(0, 0, 0), width=2)
    draw_text(img, str(rng.choice(SPEEDS)), rng.choice(fonts), inner * 0.45, c, c, inner * 0.8, rng, (120, 120, 120))
    dr.line([c - inner * 0.4, c + inner * 0.4, c + inner * 0.4, c - inner * 0.4], fill=(40, 40, 40), width=int(inner * 0.06))
  return img


def clutter(rng):
  """Red things a red-ring finder can land on that are not signs."""
  img = background(rng)
  dr = ImageDraw.Draw(img)
  c = S // 2
  kind = rng.randint(0, 3)
  if kind == 0:    # tail light / brake light: red blob on a car body
    dr.rectangle([0, c - 50, S, c + 60], fill=(rng.randint(20, 230),) * 3)
    for x in (c - 60, c + 60):
      dr.ellipse([x - 25, c - 15, x + 25, c + 15], fill=red(rng))
  elif kind == 1:  # red/white barrier
    for i in range(-S, S, 30):
      dr.polygon([(i, c - 30), (i + 15, c - 30), (i + 45, c + 30), (i + 30, c + 30)], fill=red(rng))
  elif kind == 2:  # red ring with a partial sign: ring cut by the crop
    disc(dr, c + D * 0.6, D / 2, red(rng))
    disc(dr, c + D * 0.6, D / 2 * 0.78, white(rng))
  else:            # traffic light housing with a red lamp
    dr.rectangle([c - 25, c - 70, c + 25, c + 70], fill=(30, 30, 30))
    disc(dr, c, 18, (255, rng.randint(40, 100), rng.randint(40, 90)))
  return img


def degrade(img, rng, apparent):
  """Warp, crop like the ring finder, shrink to the dashcam size, blur, noise. Returns a grey uint8 crop."""
  a = math.radians(rng.uniform(-8, 8))
  squeeze = rng.uniform(0.7, 1.0) if rng.random() < 0.5 else 1.0   # sign seen from the side
  shear = rng.uniform(-0.12, 0.12)
  ca, sa = math.cos(a), math.sin(a)
  m = np.array([[ca / squeeze, sa + shear, 0], [-sa, ca, 0]])
  c = S / 2
  m[:, 2] = [c - m[0, 0] * c - m[0, 1] * c, c - m[1, 0] * c - m[1, 1] * c]
  img = img.transform((S, S), Image.AFFINE, data=tuple(m.ravel()), resample=Image.BILINEAR)
  side = D * 1.1 * rng.uniform(0.9, 1.15)
  ox, oy = rng.uniform(-0.08, 0.08) * D, rng.uniform(-0.08, 0.08) * D
  box = (c + ox - side / 2, c + oy - side / 2, c + ox + side / 2, c + oy + side / 2)
  img = img.crop(tuple(int(round(v)) for v in box))
  px = max(6, int(round(apparent * 1.1)))
  img = img.resize((px, px), Image.BOX)
  img = ImageEnhance.Brightness(img).enhance(rng.uniform(0.45, 1.35))
  img = ImageEnhance.Contrast(img).enhance(rng.uniform(0.6, 1.2))
  if rng.random() < 0.6:
    img = img.filter(ImageFilter.GaussianBlur(rng.uniform(0.2, 0.9)))
  if rng.random() < 0.3:  # compression blocks, like the footage
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=rng.randint(30, 80))
    img = Image.open(buf).convert("RGB")
  g = np.asarray(img).astype(np.float32) @ np.array([0.299, 0.587, 0.114], np.float32)
  g += np.random.default_rng(rng.randint(0, 1 << 30)).normal(0, rng.uniform(1, 6), g.shape)
  return np.clip(g, 0, 255).astype(np.uint8)


def sample(rng, fonts, label=None):
  """(grey crop, class index). label None: random class, a quarter of them 'none'."""
  if label is None:
    label = NONE if rng.random() < 0.28 else rng.randrange(len(SPEEDS))
  apparent = rng.choice([rng.uniform(9, 20), rng.uniform(14, 40), rng.uniform(30, 80)])
  if label == NONE:
    img = other_round_sign(rng, fonts) if rng.random() < 0.7 else clutter(rng)
  else:
    img = speed_sign(rng, SPEEDS[label], fonts)
  return degrade(img, rng, apparent), label
