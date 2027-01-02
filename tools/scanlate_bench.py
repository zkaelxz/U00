"""Scanlate quality bench: `python -m tools.scanlate_bench [--pages N] [--langs ja,zh,ko]
[--kinds all|none|KIND,...] [--kind-pages N] [--ocr BACKEND] [--detect cv|ml|auto]
[--set NAME=VALUE ...] [--save-baseline FILE] [--baseline FILE] [--out DIR]`.

Draws a fixed, seeded set of synthetic comic pages whose answers are known
(panels, screentone and line art, speech balloons with vertical and horizontal
CJK lettering, some pages degraded like a scan) and runs them through the app's
own Scanlate code: bubble detection, reading order, OCR, text cleanup and
typesetting. Each stage is scored against the known answer and the results go
to one markdown report and one JSON file. Nothing in the library is read or
changed. `--set` overrides a value in scanlate_tuning for this run only, so two
runs compare a change before it is made.

Besides the plain pages, one page kind per bug class seen on real pages (see
KINDS). `--save-baseline` keeps every page's and balloon's numbers;
`--baseline` compares this run with them and exits 1 when any got worse by more
than its margin, naming the page, balloon and measure. The CI baseline is
tools/scanlate_bench_baseline.json.

Synthetic pages measure the pipeline's mechanics, not how it does on a given
real series.
"""
import argparse
import dataclasses
import json
import math
import os
import random
import statistics
import sys
import tempfile
import time
import unicodedata
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
# Run as `python tools/scanlate_bench.py` sys.path[0] is tools/, not the repo.
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

import memory_headroom
import whisper_models

PAGE_W, PAGE_H = 1100, 1600
REPORT_NAME = "scanlate-bench-report.md"
JSON_NAME = "scanlate-bench.json"
LANGS = ("ja", "zh", "ko")
# How each source language's comics are read: Japanese manga right to left,
# Chinese manhua and Korean manhwa left to right. The pages are drawn to this.
READS_RIGHT_TO_LEFT = {"ja": True, "zh": False, "ko": False}
MATCH_IOU = 0.5
# A balloon counts as found when a predicted box covers this much of its lettering
# and sits inside the balloon: a text-only box is a usable region too.
MATCH_TEXT_COVER = 0.8
OVERFLOW_PIXELS = 12
# A balloon's ground counts as changed when cleanup moves its median tone this far (40 of 255 levels).
GROUND_CHANGED = 40 / 255
# A shift under this is never a regression: it is a fade or a little noise, not a different tone.
GROUND_SHIFT_GOOD_ENOUGH = 0.08
# Tallest-letter height (the 90th percentile of the English ink's glyph heights)
# below which a phone screen makes a balloon hard to read.
TINY_LETTER_PX = 13
# Change in any channel that marks a pixel as coloured, light or haloed lettering:
# above a degraded scan's tone and noise, below the faintest ink a kind draws.
STYLED_INK_STEP = 60

# Phrases avoid punctuation that vertical lettering rotates or moves; the
# scorer ignores punctuation anyway.
PHRASES = {
    "ja": ["今日は雨が降っている", "どこへ行くつもりなの", "早く逃げて", "私は知らない", "それは本当か",
           "先生が呼んでいるよ", "明日また会おう", "絶対に負けない", "何を言っているんだ", "ここは危ない",
           "お腹がすいた", "約束を忘れないで", "大丈夫だから", "夢を見ていた", "あの人は誰",
           "もう一度だけ", "静かにしなさい", "信じているよ", "私の名前は花子", "電車に乗り遅れた",
           "本を読んでいる", "海が見たい", "ありがとう", "待っていたよ", "それは秘密です"],
    "zh": ["今天下雨了", "你要去哪里", "快点跑", "我不知道", "这是真的吗", "老师在叫你",
           "明天再见", "我绝对不会输", "你在说什么", "这里很危险", "我肚子饿了", "别忘了约定",
           "没关系的", "我做了一个梦", "那个人是谁", "再来一次", "请安静", "我相信你",
           "我的名字叫小花", "我错过了火车", "他在看书", "我想去看海", "谢谢你", "我一直在等你",
           "这是秘密"],
    "ko": ["오늘은 비가 온다", "어디 가려고", "빨리 도망쳐", "나는 몰라", "그게 정말이야",
           "선생님이 부르셔", "내일 또 만나", "절대 지지 않아", "무슨 소리야", "여기는 위험해",
           "배고파", "약속 잊지 마", "괜찮아", "꿈을 꾸었어", "저 사람은 누구야", "한 번만 더",
           "조용히 해", "너를 믿어", "내 이름은 하나야", "기차를 놓쳤어", "책을 읽고 있어",
           "바다가 보고 싶어", "고마워", "기다리고 있었어", "그건 비밀이야"],
}

# English lines of a typical scanlation length, from short to long, plus the
# shapes that break naive wrapping (one long word, a name with a hyphen).
ENGLISH = [
    "No way!", "Run!", "Who is that?", "I don't know.", "Thank you.",
    "See you tomorrow.", "It's raining today.", "Where are you going?",
    "The teacher is calling you.", "I will never lose to you.", "What are you even saying?",
    "Don't forget our promise, okay?", "I missed the last train home again.",
    "I've been waiting for you this whole time.", "This place is dangerous, we have to leave now!",
    "Unbelievable!", "Hanako-san, wait for me!", "Absolutely-not-happening.",
    "If you really believe that, then why are you still standing here?",
]

# English runs about this many letters per source character in a scanlation.
ENGLISH_PER_SOURCE_CHAR = {"ja": 3.0, "zh": 3.5, "ko": 2.0}


def english_for(source: str, lang: str, rng) -> str:
    """An English line about as long as a translation of `source` would be."""
    target = len(source) * ENGLISH_PER_SOURCE_CHAR[lang] * rng.uniform(0.75, 1.3)
    return min(ENGLISH, key=lambda e: (abs(len(e) - target), e))


# Noto Sans CJK JP (OFL, licence beside it), cut to the characters the bench draws, so every
# machine draws the same glyphs and one committed baseline holds on all of them. A phrase with
# a new character needs the font cut again (pip install fonttools, then from the repo root):
#   pyftsubset NotoSansCJKjp-Regular.otf --name-IDs=0,1,2,3,4,5,6,13,14 \
#     --text="$(python -c 'from tools.scanlate_bench import drawn_characters as d; print(d())')" \
#     --output-file=tools/scanlate_bench_font/NotoSansCJKjp-bench.otf
BUNDLED_FONT = REPO_ROOT / "tools" / "scanlate_bench_font" / "NotoSansCJKjp-bench.otf"


class BenchError(RuntimeError):
    """A problem the person running the bench can fix (no font, no OCR)."""


def drawn_characters() -> str:
    return "".join(sorted({ch for texts in PHRASES.values() for t in texts for ch in t} | set(RUBY_CANDIDATES)))


def find_font(lang: str, override: str = None) -> str:
    if override:
        if not os.path.exists(override):
            raise BenchError(f"Font not found: {override}")
        return override
    return str(BUNDLED_FONT)


# ---------------------------------------------------------------------------
# Synthetic pages
# ---------------------------------------------------------------------------

@dataclasses.dataclass
class Balloon:
    x: int
    y: int
    w: int
    h: int
    text: str
    vertical: bool
    glyph: int
    text_box: tuple          # (x, y, w, h) of the lettering
    shape: str               # "ellipse", "round", "burst", "cloud" (a thought), "rect" (a narration box),
                             # "flat" (a rectangle with no outline) or "free" (no balloon)
    order: int = 0
    ruby: str = ""           # furigana drawn beside the first column, not part of the answer
    fill: int = 255          # grey level inside the balloon, or of the art under free lettering
    ink: tuple = (0, 0, 0)   # RGB of the lettering
    halo: bool = False       # lettering with a white halo round it
    angle: float = 0.0       # degrees the lettering is turned, anticlockwise
    spikes: int = 0          # points on a burst, bumps on a cloud
    ordered: bool = True     # has a place in the reading order; a sign in the art has none

    @property
    def dark_on_white(self) -> bool:
        return self.fill == 255 and self.ink == (0, 0, 0) and not self.halo


@dataclasses.dataclass
class Page:
    name: str
    lang: str
    image: Image.Image       # RGB
    balloons: list
    clean: Image.Image       # the same page with every balloon left empty
    degraded: bool
    kind: str = "plain"
    # Boxes handed to the app beside the detector's own, as the ML detector returns them: its guesses at art,
    # and black boxes. The OpenCV detector only finds light shapes with lettering-like marks inside, so without
    # these no page would test what the app does with a guess.
    guesses: list = dataclasses.field(default_factory=list)
    censored: np.ndarray | None = None      # the pixels of the bars and mosaic, less the rim a scan blurs


# Page kinds after the plain pages, one per bug class fixed on real pages, and the
# languages each is drawn for. Every kind draws from its own random streams, so a
# new kind, appended here, never moves a page that already exists.
KINDS = {
    "dark": LANGS,                 # near-black balloons with white lettering, grey ones with black
    "halo": LANGS,                 # lettering with a white halo straight on dark, toned art
    "colour": LANGS,               # faint coloured lettering, the leftovers mop-up has to catch
    "tilt": ("zh", "ko"),          # horizontal lettering set at an angle
    "burst": LANGS,                # spiky shout balloons, every one breaking the panel border
    "narration": ("zh", "ko"),     # square narration boxes along the panel's edge
    "thought": LANGS,              # cloud balloons with a trail of circles, lettered as thoughts
    "decoy": LANGS,                # drawings an unsure detector takes for lettering, among signs it is as unsure of
    "censor": LANGS,               # black bars and mosaic, among dark and toned art that is neither
}
# Light enough to leave faint leftovers, dark enough in one channel to be lettering.
FAINT_INKS = [(240, 150, 185), (140, 185, 240), (150, 215, 150), (235, 175, 110)]
BURST_NOTCH = 0.84
CLOUD_DENT = 0.9
DECOYS = ("eyes", "strokes", "curl", "leaves", "lattice", "waves")


def _lettering_size(text: str, glyph: int, vertical: bool, per_col: int) -> tuple:
    step = int(glyph * 1.15)
    if vertical:
        cols = [text[i:i + per_col] for i in range(0, len(text), per_col)]
        return cols, len(cols) * step, max(len(c) for c in cols) * glyph
    words = text.split(" ") if " " in text else None
    if words:      # Korean breaks between words
        lines, cur = [], ""
        for w in words:
            trial = (cur + " " + w).strip()
            if cur and len(trial) > per_col:
                lines.append(cur)
                cur = w
            else:
                cur = trial
        lines.append(cur)
    else:
        lines = [text[i:i + per_col] for i in range(0, len(text), per_col)]
    return lines, max(len(t) for t in lines) * glyph, len(lines) * step


def _draw_lettering(draw, font, lines, x, y, glyph, vertical, fill=0):
    step = int(glyph * 1.15)
    if vertical:
        # Columns run right to left.
        for ci, col in enumerate(lines):
            cx = x + (len(lines) - 1 - ci) * step
            for ri, ch in enumerate(col):
                draw.text((cx, y + ri * glyph), ch, font=font, fill=fill)
    else:
        for li, line in enumerate(lines):
            draw.text((x, y + li * step), line, font=font, fill=fill)


def _letter_styled(img, font, b: Balloon, lines):
    """Lettering of a page kind: drawn as a mask so it can be coloured, haloed and
    turned, then pasted centred in the balloon. Sets the balloon's text_box to
    where the ink (and its halo) landed."""
    tw, th = b.text_box[2], b.text_box[3]
    pad = b.glyph
    mask = Image.new("L", (tw + 2 * pad, th + 2 * pad), 0)
    _draw_lettering(ImageDraw.Draw(mask), font, lines, pad, pad, b.glyph, b.vertical, fill=255)
    halo = mask.filter(ImageFilter.MaxFilter(7)) if b.halo else None
    if b.angle:
        mask = mask.rotate(b.angle, resample=Image.BICUBIC, expand=True)
        halo = halo.rotate(b.angle, resample=Image.BICUBIC, expand=True) if halo else None
    ox, oy = b.x + (b.w - mask.width) // 2, b.y + (b.h - mask.height) // 2
    if halo:
        img.paste((255, 255, 255), (ox, oy), halo)
    img.paste(b.ink, (ox, oy), mask)
    x0, y0, x1, y1 = (halo or mask).getbbox()
    b.text_box = (ox + x0, oy + y0, x1 - x0, y1 - y0)


def _burst_points(b: Balloon, inset: int) -> list:
    cx, cy = b.x + (b.w - 1) / 2, b.y + (b.h - 1) / 2
    rx, ry = (b.w - 1) / 2 - inset, (b.h - 1) / 2 - inset
    return [(cx + rx * r * math.cos(a), cy + ry * r * math.sin(a))
            for k in range(2 * b.spikes)
            for a, r in [(math.pi * k / b.spikes, 1.0 if k % 2 == 0 else BURST_NOTCH)]]


def _cloud_points(b: Balloon, inset: int) -> list:
    cx, cy = b.x + (b.w - 1) / 2, b.y + (b.h - 1) / 2
    rx, ry = (b.w - 1) / 2 - inset, (b.h - 1) / 2 - inset
    steps = 8 * b.spikes
    return [(cx + rx * r * math.cos(a), cy + ry * r * math.sin(a))
            for a in (2 * math.pi * k / steps for k in range(steps))
            for r in [CLOUD_DENT + (1 - CLOUD_DENT) * abs(math.sin(b.spikes * a / 2))]]


def _draw_shape(draw, b: Balloon, inset: int, **style):
    box = (b.x + inset, b.y + inset, b.x + b.w - 1 - inset, b.y + b.h - 1 - inset)
    if b.shape == "ellipse":
        draw.ellipse(box, **style)
    elif b.shape == "round":
        draw.rounded_rectangle(box, radius=max(1, min(b.w, b.h) // 3 - inset), **style)
    elif b.shape == "burst":
        draw.polygon(_burst_points(b, inset), **style)
    elif b.shape == "cloud":
        draw.polygon(_cloud_points(b, inset), **style)
    else:
        draw.rectangle(box, **style)


def _draw_art(draw, rng, x0, y0, x1, y1):
    kind = rng.choice(["tone", "hatch", "white", "dark"])
    if kind == "tone":
        for yy in range(y0 + 4, y1 - 4, 7):
            for xx in range(x0 + 4 + (yy // 7 % 2) * 3, x1 - 4, 7):
                draw.ellipse((xx, yy, xx + 2, yy + 2), fill=150)
    elif kind == "hatch":
        for k in range(x0 - (y1 - y0), x1, 11):
            draw.line((k, y1, k + (y1 - y0), y0), fill=110, width=1)
        draw.rectangle((x0 - 20, y0 - 20, x0 - 1, y1 + 20), fill=255)   # hatch spill is cropped below
    elif kind == "dark":
        top = rng.randint(y0, (y0 + y1) // 2)
        draw.rectangle((x0, top, x1, y1), fill=rng.randint(40, 90))
    # Line art: a few outlines and strokes, as a figure or background would have.
    for _ in range(rng.randint(2, 5)):
        cx, cy = rng.randint(x0, x1), rng.randint(y0, y1)
        r = rng.randint(20, 90)
        draw.ellipse((cx - r, cy - r // 2, cx + r, cy + r), outline=0, width=3)
    for _ in range(rng.randint(2, 6)):
        draw.line((rng.randint(x0, x1), rng.randint(y0, y1), rng.randint(x0, x1), rng.randint(y0, y1)),
                  fill=0, width=rng.randint(2, 4))


def _draw_balloon(draw, rng, b: Balloon, panel):
    if b.shape == "free":
        # No balloon: a patch of dark art with a toned glow, as haloed lettering sits on.
        draw.rectangle((b.x, b.y, b.x + b.w - 1, b.y + b.h - 1), fill=b.fill)
        for yy in range(b.y + 3, b.y + b.h - 3, 6):
            for xx in range(b.x + 3 + (yy // 6 % 2) * 3, b.x + b.w - 3, 6):
                draw.ellipse((xx, yy, xx + 1, yy + 1), fill=min(255, b.fill + 70))
        return
    if b.shape == "flat":
        _draw_shape(draw, b, 0, fill=b.fill)
        return
    # Near-black balloons keep a light rim inside their outline, as printed ones do.
    rimmed = b.fill < 80
    if b.shape in ("burst", "rect"):
        _draw_shape(draw, b, 0, fill=255 if rimmed else b.fill, outline=0, width=3)
        if rimmed:
            _draw_shape(draw, b, 6, fill=b.fill)
        return
    x0, y0, x1, y1 = b.x, b.y, b.x + b.w - 1, b.y + b.h - 1
    cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
    # Tail toward the panel's middle, drawn under the balloon so only its tip shows.
    px, py = (panel[0] + panel[2]) // 2, (panel[1] + panel[3]) // 2
    dx, dy = px - cx, py - cy
    norm = max((dx * dx + dy * dy) ** 0.5, 1)
    if b.shape == "cloud":
        _draw_shape(draw, b, 0, fill=b.fill, outline=0, width=3)
        ux, uy = (dx / norm, dy / norm) if dx or dy else (0.0, 1.0)
        rim = 1 / math.hypot(ux / (b.w / 2), uy / (b.h / 2))
        for away, r in ((16, 11), (36, 8), (52, 5)):
            tx, ty = cx + ux * (rim + away), cy + uy * (rim + away)
            draw.ellipse((tx - r, ty - r, tx + r, ty + r), fill=b.fill, outline=0, width=3)
        return
    tip = (int(cx + dx / norm * (b.w / 2 + 30)), int(cy + dy / norm * (b.h / 2 + 30)))
    base = [(int(cx - dy / norm * 14), int(cy + dx / norm * 14)),
            (int(cx + dy / norm * 14), int(cy - dx / norm * 14))]
    draw.polygon(base + [tip], fill=b.fill, outline=0, width=3)
    _draw_shape(draw, b, 0, fill=255 if rimmed else b.fill, outline=0, width=3)
    if rimmed:
        _draw_shape(draw, b, 6, fill=b.fill)
    # Open the outline where the tail joins.
    draw.polygon([base[0], base[1], (int(cx + dx / norm * (b.w / 2)), int(cy + dy / norm * (b.h / 2)))],
                 fill=b.fill)


def _plan_balloon(rng, lang, panel, slot, font_size, vertical):
    text = rng.choice(PHRASES[lang])
    per = rng.randint(4, 6) if vertical else rng.randint(5, 8)
    lines, tw, th = _lettering_size(text, font_size, vertical, per)
    w, h = _balloon_size(tw, th, vertical)
    return text, lines, tw, th, w, h


def _balloon_size(tw: int, th: int, vertical: bool) -> tuple:
    pad_x, pad_y = (0.32, 0.22) if vertical else (0.28, 0.40)
    return int(tw * (1 + 2 * pad_x)) + 16, int(th * (1 + 2 * pad_y)) + 16


def _kind_style(kind: str, srng, tw: int, th: int, vertical: bool, nth: int) -> tuple:
    """(Balloon fields, w, h) of a page kind's `nth` balloon round tw x th of lettering."""
    style, scale = {}, 1.0
    if kind == "dark":
        if srng.random() < 0.5:
            style.update(fill=srng.randint(15, 40), ink=(255, 255, 255))
        else:
            style.update(fill=srng.randint(120, 175))
    elif kind == "halo":
        style.update(shape="free", fill=srng.randint(25, 70), halo=True)
    elif kind == "colour":
        style.update(ink=srng.choice(FAINT_INKS))
    elif kind == "tilt":
        angle = srng.choice([-14, -10, -7, 7, 10, 14])
        r = math.radians(abs(angle))
        tw, th = int(tw * math.cos(r) + th * math.sin(r)), int(tw * math.sin(r) + th * math.cos(r))
        style.update(angle=float(angle))
    elif kind == "burst":
        # Larger than an oval would be, so the lettering clears the notches between the spikes.
        style.update(shape="burst", spikes=srng.randint(14, 22))
        scale = 1.2
    elif kind == "narration":
        style.update(shape="rect")
    elif kind == "thought":
        # Larger than an oval would be, so the lettering clears the dents between the bumps.
        style.update(shape="cloud", spikes=srng.randint(9, 14))
        scale = 1.15
    elif kind == "censor" and nth % 3 == 1:
        # A black narration box: as dark and straight-edged as a bar, but lettered.
        style.update(shape="flat", fill=srng.randint(8, 30), ink=(255, 255, 255))
    w, h = _balloon_size(tw, th, vertical)
    return style, int(w * scale), int(h * scale)


def _guess(rng, box: tuple, high: float = 0.6) -> dict:
    """`box` as the ML detector returns lettering outside any balloon that it is unsure of."""
    return {**dict(zip("xywh", box)), "label": "text_free", "confidence": round(rng.uniform(0.3, high), 2)}


def _free_spot(rng, panel, w: int, h: int, taken: list):
    """Where a w x h box fits in `panel` clear of the `taken` boxes, or None. The gap is wide enough
    that the app does not join two guesses as pieces of one line."""
    if panel[2] - panel[0] < w + 24 or panel[3] - panel[1] < h + 24:
        return None
    for _attempt in range(40):
        x = rng.randint(panel[0] + 12, panel[2] - w - 12)
        y = rng.randint(panel[1] + 12, panel[3] - h - 12)
        if not any(_overlaps((x, y, w, h), box, pad=40) for box in taken):
            return x, y
    return None


def _draw_decoy(draw, rng, shape: str, box: tuple, ink: int):
    """Art that fills its box much as lettering does, with no letter in it."""
    x, y, w, h = box
    if shape == "eyes":
        ew = w * 4 // 9
        for ex in (x, x + w - ew):
            draw.arc((ex, y, ex + ew, y + h // 2), 200, 340, fill=ink, width=4)
            draw.ellipse((ex, y + h // 3, ex + ew, y + h - 1), outline=ink, width=3)
            r, cx, cy = max(3, h // 9), ex + ew // 2, y + h * 2 // 3
            draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=ink)
    elif shape == "strokes":
        for sx in range(x, x + w - h // 3, rng.randint(9, 14)):
            draw.line((sx + h // 3, y, sx, y + h - 1), fill=ink, width=rng.randint(1, 4))
    elif shape == "curl":
        turns = rng.uniform(2.0, 3.0)
        draw.line([(x + w / 2 * (1 + t * math.cos(2 * math.pi * turns * t)),
                    y + h / 2 * (1 + t * math.sin(2 * math.pi * turns * t)))
                   for t in (k / 80 for k in range(81))], fill=ink, width=4)
    elif shape == "leaves":
        for _leaf in range(rng.randint(7, 12)):
            lw, lh = rng.randint(8, w // 4), rng.randint(6, h // 4)
            lx, ly = rng.randint(x, x + w - lw), rng.randint(y, y + h - lh)
            draw.ellipse((lx, ly, lx + lw, ly + lh), fill=ink)
    elif shape == "lattice":
        step = rng.randint(18, 30)
        for sx in range(x, x + w, step):
            draw.line((sx, y, sx, y + h - 1), fill=ink, width=3)
        for sy in range(y, y + h, step):
            draw.line((x, sy, x + w - 1, sy), fill=ink, width=3)
    else:
        swell, bends = h / 12, rng.uniform(1.0, 2.5)
        for k in range(1, 5):
            draw.line([(x + t * (w - 1), y + k * h / 5 + swell * math.sin(2 * math.pi * bends * t + k))
                       for t in (n / 40 for n in range(41))], fill=ink, width=rng.randint(2, 6))


def _add_decoys(draw, rng, lang: str, panels: list, balloons: list, letterings: list) -> list:
    """Draws up to two things a detector is unsure of into each panel, by turns a drawing and a sign with real
    lettering, on the same grounds and in the same ink. The signs join `balloons`, so an app that drops
    guesses loses recall with every sign it drops. Returns the guesses."""
    guesses, taken = [], [(b.x, b.y, b.w, b.h) for b in balloons]
    for n, panel in enumerate(p for p in panels for _again in range(2)):
        # White art; a flat tone that runs on past the guess; a plate of that tone ending where the guess does.
        ground, past = rng.choice([(255, 14), (rng.randint(168, 180), 14), (rng.randint(168, 180), 0)])
        ink = rng.randint(50, 90)
        if n % 2:
            glyph, vertical = rng.choice([20, 24, 28]), lang == "ja" and rng.random() < 0.4
            text, lines, tw, th, _w, _h = _plan_balloon(rng, lang, panel, 0, glyph, vertical)
            w, h = tw + 12, th + 12
        else:
            w, h = rng.randint(70, 170), rng.randint(40, 120)
        spot = _free_spot(rng, panel, w + 2 * past, h + 2 * past, taken)
        if spot is None:
            continue
        x, y = spot[0] + past, spot[1] + past
        plate = (*spot, w + 2 * past, h + 2 * past)
        draw.rectangle((plate[0], plate[1], plate[0] + plate[2] - 1, plate[1] + plate[3] - 1), fill=ground)
        if n % 2:
            sign = Balloon(*plate, text.replace(" ", ""), vertical, glyph, (x + 6, y + 6, tw, th), "flat",
                           fill=ground, ink=(ink,) * 3, ordered=False)
            balloons.append(sign)
            letterings.append((sign, lines))
        else:
            _draw_decoy(draw, rng, rng.choice(DECOYS), (x, y, w, h), ink)
        # Surer than 0.49 on white art, the app takes a guess for floating text, not for a guess.
        guesses.append(_guess(rng, (x, y, w, h), high=0.49 if ground == 255 else 0.6))
        taken.append(plate)
    return guesses


def _draw_dark_art(draw, rng, panels: list) -> tuple:
    """Draws what is easily mistaken for censorship: a solid black panel, a black gutter right across the page, a
    curved black shape and a screentone as fine as a mosaic. Returns (the other panels, the boxes drawn in them)."""
    black = rng.choice(panels)
    draw.rectangle(black, fill=rng.randint(0, 12))
    rows = sorted({(p[1], p[3]) for p in panels})
    above = rng.randrange(len(rows) - 1)
    draw.rectangle((0, rows[above][1] + 1, PAGE_W - 1, rows[above + 1][0] - 1), fill=rng.randint(0, 12))
    rest, boxes = [p for p in panels if p is not black], []
    spot = _free_spot(rng, rest[0], 130, 90, boxes)
    if spot:
        x, y = spot
        tone = rng.randint(0, 12)
        draw.ellipse((x, y, x + 95, y + 60), fill=tone)
        draw.ellipse((x + 40, y + 20, x + 129, y + 89), fill=tone)
        boxes.append((x, y, 130, 90))
    spot = _free_spot(rng, rest[-1], 140, 100, boxes)
    if spot:
        x, y = spot
        step = rng.randint(4, 7)
        draw.rectangle((x, y, x + 139, y + 99), fill=255)
        for yy in range(y, y + 98, step):
            for xx in range(x, x + 138, step):
                draw.ellipse((xx, yy, xx + 2, yy + 2), fill=130)
        boxes.append((x, y, 140, 100))
    return rest, boxes


def _across_the_rim(b: Balloon, panel, w: int, h: int, overlap: int, taken: list):
    """Where a w x h patch lies over the left or right rim of balloon `b`, in its panel and clear of the `taken`
    boxes, or None."""
    y = b.y + (b.h - h) // 2
    for x in (b.x + b.w - overlap, b.x - w + overlap):
        if (panel[0] + 4 < x < panel[2] - 4 - w and panel[1] + 4 < y < panel[3] - 4 - h
                and not any(_overlaps((x, y, w, h), box, pad=4) for box in taken)):
            return x, y
    return None


def _bar_corners(length: int, thick: int, degrees: float) -> list:
    """The corners of a bar turned about the point (0, 0)."""
    c, s = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
    return [(a * c - b * s, a * s + b * c) for a, b in ((-length / 2, -thick / 2), (length / 2, -thick / 2),
                                                        (length / 2, thick / 2), (-length / 2, thick / 2))]


def _draw_mosaic(draw, rng, x: int, y: int, w: int, h: int):
    cell = rng.choice([4, 6, 8, 12, 16])
    across, down = rng.uniform(0.4, 1.1), rng.uniform(0.4, 1.1)
    for r in range(math.ceil(h / cell)):
        for c in range(math.ceil(w / cell)):
            tone = 140 + 70 * math.sin(c * across) * math.cos(r * down) + rng.randint(-25, 25)
            draw.rectangle((x + c * cell, y + r * cell, min(x + w, x + (c + 1) * cell) - 1,
                            min(y + h, y + (r + 1) * cell) - 1), fill=int(min(240, max(20, tone))))


def _add_censorship(img, rng, panels: list, homes: list, taken: list) -> tuple:
    """Draws black bars and mosaic patches on the art: two of each, one lying across a balloon's rim (the bar over
    the balloon, the mosaic under it) and one clear of them, the bar turned. `homes`: each balloon with its
    panel, as drawn. Returns (a guess on each patch, the mask of the pixels that show them)."""
    guesses, shown = [], Image.new("L", img.size, 0)
    boxes = {id(b): (b.x, b.y, b.w, b.h) for b, _panel in homes}
    taken = taken + list(boxes.values())
    # The last balloon of its panel can be drawn again over a mosaic without covering another one.
    last = [(b, p) for (b, p), after in zip(homes, homes[1:] + [(None, None)])
            if after[1] is not p and p in panels and b.shape in ("ellipse", "round")]
    rng.shuffle(last)
    for bar, beside in ((True, True), (False, True), (True, False), (False, False)):
        if bar:
            corners = _bar_corners(rng.randint(60, 200), rng.randint(18, 40),
                                   0 if beside else rng.choice([-20, -12, 12, 20]))
            w, h = (math.ceil(2 * max(point[axis] for point in corners)) for axis in (0, 1))
        else:
            w, h = rng.randint(70, 140), rng.randint(60, 110)
        spot = home = None
        if beside:
            for b, panel in last:
                # A bar over the balloon stays off its lettering.
                overlap = min(20, (b.w - b.text_box[2]) // 5) if bar else b.w // 5
                spot = _across_the_rim(b, panel, w, h, overlap, [t for t in taken if t != boxes[id(b)]])
                if spot:
                    home = (b, panel)
                    break
        else:
            for panel in rng.sample(panels, len(panels)):
                spot = _free_spot(rng, panel, w, h, taken)
                if spot:
                    break
        if not spot:
            continue
        x, y = spot
        mask, draw = Image.new("L", img.size, 0), ImageDraw.Draw(img)
        if bar:
            ImageDraw.Draw(mask).polygon([(x + w / 2 + cx, y + h / 2 + cy) for cx, cy in corners], fill=255)
            img.paste(rng.randint(4, 14), (0, 0), mask)
        else:
            ImageDraw.Draw(mask).rectangle((x, y, x + w - 1, y + h - 1), fill=255)
            _draw_mosaic(draw, rng, x, y, w, h)
            if home:
                patch = np.asarray(img).copy()
                _draw_balloon(draw, rng, *home)
                mask = Image.fromarray(np.where(np.asarray(img) == patch, np.asarray(mask), 0).astype(np.uint8))
        shown.paste(255, (0, 0), mask)
        taken.append((x, y, w, h))
        guesses.append(_guess(rng, (x, y, w, h)))
    return guesses, np.asarray(shown.filter(ImageFilter.MinFilter(5))) > 0


# Hiragana picked so that a drawn ruby character is never also in the balloon's
# own text: finding one in the OCR output then can only be furigana pollution.
RUBY_CANDIDATES = "ぬねゆるめぬぷぺ"


def _draw_ruby(draw, font, b: Balloon, lines, rng):
    n = min(len(lines[0]) // 2 + 1, rng.randint(2, 4))
    pool = [c for c in RUBY_CANDIDATES if c not in b.text]
    b.ruby = "".join(rng.choice(pool) for _ in range(n)) if pool else ""
    # Half-size glyphs just right of the first column, as ruby sits beside its base.
    step = int(b.glyph * 1.15)
    x = b.text_box[0] + (len(lines) - 1) * step + b.glyph + 2
    for i, ch in enumerate(b.ruby):
        draw.text((x, b.text_box[1] + i * b.glyph // 2), ch, font=font, fill=0)


def make_page(index: int, lang: str, fonts: dict, seed: int = 0, ruby: bool = False,
              kind: str = "plain") -> Page:
    """One synthetic page. Same (index, lang, seed, kind) -> same pixels and answers.
    `ruby` adds furigana beside vertical Japanese lettering on a plain page; it
    draws from its own random stream so the layout is the same with or without it.
    `kind`: "plain" or one of KINDS."""
    if kind != "plain" and kind not in KINDS:
        raise ValueError(f"Unknown page kind: {kind}")
    stem = f"{seed}-{lang}-{index}" if kind == "plain" else f"{seed}-{lang}-{kind}-{index}"
    rng = random.Random(stem)
    srng = random.Random(f"{stem}-style")
    rtl = READS_RIGHT_TO_LEFT[lang]
    img, panels = _draw_panels(rng, rtl)
    draw = ImageDraw.Draw(img)
    guesses, censored = [], None
    if kind == "censor":
        open_panels, dark_art = _draw_dark_art(draw, srng, panels)

    balloons, letterings, homes = [], [], []
    for p in panels:
        pw, ph = p[2] - p[0], p[3] - p[1]
        n = rng.choice([1, 1, 2, 2]) if pw > 300 else 1
        side_by_side = n == 2 and rng.random() < 0.4
        placed = []
        for k in range(n):
            vertical = lang == "ja" or (lang == "zh" and rng.random() < 0.3)
            if kind in ("tilt", "narration"):
                vertical = False
            glyph = rng.choice([20, 22, 24, 26, 28, 32])
            style = {}
            for _attempt in range(12):
                text, lines, tw, th, w, h = _plan_balloon(rng, lang, p, k, glyph, vertical)
                if kind != "plain":
                    style, w, h = _kind_style(kind, srng, tw, th, vertical, len(balloons) + len(placed))
                if w < pw - 30 and h < ph - 30:
                    break
                glyph = max(16, glyph - 3)
            else:
                continue
            # Reading order inside a panel: the first balloon sits on the starting side
            # (right for right-to-left), and higher unless the two share a row.
            start_side = (k == 0) == rtl
            x = (p[2] - w - rng.randint(10, 40)) if start_side else (p[0] + rng.randint(10, 40))
            # Breaks the panel border, as balloons often do and bursts nearly always do.
            if rng.random() < 0.2 or kind == "burst":
                x += 25 if start_side else -25
            if kind == "narration":
                x = (p[2] - w - 6) if start_side else (p[0] + 6)
            if k == 0:
                y = p[1] + (6 if kind == "narration" else rng.randint(10, max(11, ph // 4)))
            elif side_by_side:
                y = placed[0].y + rng.randint(-12, 12)
            else:
                y = max(placed[0].y + placed[0].h // 2 + 20, p[1] + ph // 3)
                y = min(y, p[3] - h - 10)
            if k == 1 and (y < placed[0].y - 12 or abs((x + w / 2) - (placed[0].x + placed[0].w / 2)) < w / 2):
                continue
            box = (x, y, w, h)
            if any(_overlaps(box, (q.x, q.y, q.w, q.h)) for q in placed):
                continue
            tx = x + (w - tw) // 2
            ty = y + (h - th) // 2
            b = Balloon(x, y, w, h, text.replace(" ", ""), vertical, glyph, (tx, ty, tw, th),
                        rng.choice(["ellipse", "ellipse", "round"]))
            b = dataclasses.replace(b, **style)
            _draw_balloon(draw, rng, b, p)
            placed.append(b)
            letterings.append((b, lines))
            homes.append((b, p))
        balloons.extend(placed)
    if kind == "decoy":
        guesses = _add_decoys(draw, srng, lang, panels, balloons, letterings)
    elif kind == "censor":
        guesses, censored = _add_censorship(img, srng, open_panels, homes, dark_art)
        guesses += [{"x": b.x, "y": b.y, "w": b.w, "h": b.h, "label": "bubble", "confidence": 0.9}
                    for b in balloons if b.shape == "flat"]
    clean = img.copy()
    if kind != "plain":     # coloured lettering
        img, clean = img.convert("RGB"), clean.convert("RGB")
    _letter_page(img, letterings, fonts[lang], ruby=ruby and lang == "ja" and kind == "plain",
                 styled=kind != "plain", stem=stem)
    for i, b in enumerate(balloons):
        b.order = i
    degraded = index % 2 == 1
    if degraded:
        img, clean = _degrade(img, rng), _degrade(clean, random.Random(f"{stem}-c"))
    name = f"{lang}-{index:02d}" if kind == "plain" else f"{lang}-{kind}-{index:02d}"
    return Page(name, lang, img.convert("RGB"), balloons, clean.convert("RGB"), degraded, kind, guesses, censored)


def _draw_panels(rng, rtl: bool) -> tuple:
    """(page with its panels' art and borders, panel boxes in reading order)."""
    img = Image.new("L", (PAGE_W, PAGE_H), 255)
    draw = ImageDraw.Draw(img)
    margin, gutter = 50, rng.choice([18, 24, 30])
    rows = rng.choice([3, 3, 4])
    row_h = (PAGE_H - 2 * margin - (rows - 1) * gutter) // rows
    panels = []
    for r in range(rows):
        y0 = margin + r * (row_h + gutter)
        cols = rng.choice([1, 2, 2])
        split = rng.uniform(0.38, 0.62)
        xs = ([(margin, PAGE_W - margin)] if cols == 1 else
              [(margin, int(margin + (PAGE_W - 2 * margin) * split) - gutter // 2),
               (int(margin + (PAGE_W - 2 * margin) * split) + gutter // 2, PAGE_W - margin)])
        row = [(x0, y0, x1, y0 + row_h) for x0, x1 in xs]
        panels.extend(reversed(row) if rtl else row)
    for p in panels:
        _draw_art(draw, rng, *p)
    # Gutters stay white whatever the art spilled.
    mask = Image.new("L", img.size, 0)
    md = ImageDraw.Draw(mask)
    for p in panels:
        md.rectangle(p, fill=255)
    img = Image.composite(img, Image.new("L", img.size, 255), mask)
    draw = ImageDraw.Draw(img)
    for p in panels:
        draw.rectangle(p, outline=0, width=4)
    return img, panels


def _letter_page(img, letterings: list, font_path: str, ruby: bool, styled: bool, stem: str):
    fonts, draw = {}, ImageDraw.Draw(img)
    for b, lines in letterings:
        if b.glyph not in fonts:
            fonts[b.glyph] = ImageFont.truetype(font_path, b.glyph)
        if styled:
            _letter_styled(img, fonts[b.glyph], b, lines)
            continue
        _draw_lettering(draw, fonts[b.glyph], lines, b.text_box[0], b.text_box[1], b.glyph, b.vertical)
        if ruby and b.vertical:
            ruby_font = fonts.setdefault(("ruby", b.glyph), ImageFont.truetype(font_path, max(8, b.glyph // 2)))
            _draw_ruby(draw, ruby_font, b, lines, random.Random(f"{stem}-ruby-{b.x}-{b.y}"))


def _overlaps(a, b, pad=12):
    return not (a[0] + a[2] + pad <= b[0] or b[0] + b[2] + pad <= a[0]
                or a[1] + a[3] + pad <= b[1] or b[1] + b[3] + pad <= a[1])


def _degrade(img, rng):
    """Paper tone, blur and noise, then a JPEG round trip, like a phone scan."""
    import io
    arr = np.asarray(img, dtype=np.float32)
    arr = arr * (rng.uniform(0.88, 0.95)) + rng.uniform(4, 10)
    out = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(0.7))
    noise = np.random.default_rng(rng.randint(0, 2**31)).normal(0, 6, (img.height, img.width))
    if img.mode == "RGB":
        noise = noise[..., None]
    out = Image.fromarray(np.clip(np.asarray(out, dtype=np.float32) + noise, 0, 255).astype(np.uint8))
    buf = io.BytesIO()
    out.save(buf, "JPEG", quality=70)
    buf.seek(0)
    return Image.open(buf).convert(img.mode)


# ---------------------------------------------------------------------------
# Scoring helpers
# ---------------------------------------------------------------------------

def iou(a: dict, b: dict) -> float:
    ix = max(0, min(a["x"] + a["w"], b["x"] + b["w"]) - max(a["x"], b["x"]))
    iy = max(0, min(a["y"] + a["h"], b["y"] + b["h"]) - max(a["y"], b["y"]))
    inter = ix * iy
    union = a["w"] * a["h"] + b["w"] * b["h"] - inter
    return inter / union if union else 0.0


def _inter(a: dict, b: dict) -> int:
    ix = max(0, min(a["x"] + a["w"], b["x"] + b["w"]) - max(a["x"], b["x"]))
    iy = max(0, min(a["y"] + a["h"], b["y"] + b["h"]) - max(a["y"], b["y"]))
    return ix * iy


def match_score(pred: dict, b: Balloon) -> float:
    """How well a predicted box stands for balloon `b`: its IoU with the balloon,
    or, for a box hugging the lettering, a pass when it covers the text and stays
    inside the balloon. 0 when it is neither."""
    truth = {"x": b.x, "y": b.y, "w": b.w, "h": b.h}
    score = iou(pred, truth)
    if score >= MATCH_IOU:
        return score
    text = dict(zip("xywh", b.text_box))
    area = max(pred["w"] * pred["h"], 1)
    if (_inter(pred, text) >= MATCH_TEXT_COVER * text["w"] * text["h"]
            and _inter(pred, truth) >= 0.8 * area):
        return MATCH_IOU
    return 0.0


def match(preds: list, balloons: list) -> list:
    """Greedy one-to-one matching, best pair first: [(pred_index, balloon_index)].
    A second box on the same balloon stays unmatched, so it counts against precision."""
    pairs = sorted(((match_score(p, b), i, j) for i, p in enumerate(preds)
                    for j, b in enumerate(balloons)), reverse=True)
    used_p, used_b, out = set(), set(), []
    for score, i, j in pairs:
        if score < MATCH_IOU or i in used_p or j in used_b:
            continue
        used_p.add(i)
        used_b.add(j)
        out.append((i, j))
    return out


def normalize(text: str) -> str:
    """Letters and digits only, NFKC-folded: punctuation, spaces and line breaks
    are not what OCR quality is about here."""
    text = unicodedata.normalize("NFKC", text or "")
    return "".join(ch for ch in text if unicodedata.category(ch)[0] in "LN")


def cer(hyp: str, ref: str) -> float:
    """Character error rate: edit distance over the reference length, capped at 1."""
    hyp, ref = normalize(hyp), normalize(ref)
    if not ref:
        return 0.0 if not hyp else 1.0
    prev = list(range(len(hyp) + 1))
    for i, rc in enumerate(ref, 1):
        cur = [i]
        for j, hc in enumerate(hyp, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (rc != hc)))
        prev = cur
    return min(prev[-1] / len(ref), 1.0)


def pair_order_accuracy(order: list) -> float:
    """Share of balloon pairs read in the right order, given the predicted
    position of each balloon listed in true order. 1.0 for fewer than two."""
    n = len(order)
    if n < 2:
        return 1.0
    good = sum(1 for i in range(n) for j in range(i + 1, n) if order[i] < order[j])
    return good / (n * (n - 1) / 2)


def balloon_interior(page_size, b: Balloon, erode: int = 3) -> np.ndarray:
    """Boolean mask of the balloon's inside, from its known shape (the box, for free lettering)."""
    m = Image.new("L", page_size, 0)
    _draw_shape(ImageDraw.Draw(m), b, erode, fill=255)
    return np.asarray(m) > 0


# ---------------------------------------------------------------------------
# Stages
# ---------------------------------------------------------------------------

def run_detect_ocr(page: Page, path: str, args) -> dict:
    """Detection, reading order and OCR through scanlate.detect_and_ocr_page, with the page's guesses
    added to what the detector finds, and the regions counted as they go to the reader."""
    from scanlate import scanlate
    read, find = scanlate.ocr_box_region, scanlate.detect_bubbles
    sent = []

    def counted(image_path, box, *a, **k):
        # A second look at the same box (`inset`) is not another region.
        if not k.get("inset"):
            sent.append(box)
        return read(image_path, box, *a, **k)

    scanlate.ocr_box_region = counted
    scanlate.detect_bubbles = lambda *a, **k: find(*a, **k) + [dict(g) for g in page.guesses]
    t0 = time.monotonic()
    try:
        bubbles, notes = scanlate.detect_and_ocr_page(
            path, page.lang, detect_backend=args.detect, ocr_backend=args.ocr,
            tesseract_cmd=args.tesseract_cmd)
    finally:
        scanlate.ocr_box_region, scanlate.detect_bubbles = read, find
    seconds = time.monotonic() - t0
    pairs = match(bubbles, page.balloons)
    matched = {j: i for i, j in pairs}
    ranks = sorted(bubbles, key=lambda b: b["reading_order"])
    rank_of = {id(b): r for r, b in enumerate(ranks)}
    ordered = [j for j, b in enumerate(page.balloons) if b.ordered]
    order = [rank_of[id(bubbles[matched[j]])] for j in ordered if j in matched]
    cers = [cer(bubbles[i]["source_text"], page.balloons[j].text) for i, j in pairs]
    return {
        "truth": len(page.balloons), "predicted": len(bubbles), "matched": len(pairs), "sent": len(sent),
        "cer_matched": cers, "order_pairs": pair_order_accuracy(order),
        "order_exact": order == sorted(order) and len(order) == len(ordered),
        "ruby_polluted": [1.0 if any(c in bubbles[i]["source_text"] for c in page.balloons[j].ruby) else 0.0
                          for i, j in pairs if page.balloons[j].ruby],
        "kinds": [bubbles[i].get("kind") for i, j in pairs if page.balloons[j].ordered],
        "notes": [n[1] for n in notes], "seconds": seconds,
        "per_balloon": [bubbles[matched[j]] if j in matched else None
                        for j in range(len(page.balloons))],
    }


def run_oracle_ocr(page: Page, path: str, args) -> list:
    """OCR on the true balloon boxes, so OCR is scored apart from detection."""
    from scanlate import scanlate
    from scanlate.scanlate_regions import estimate_text_orientation
    from scanlate.scanlate_page_decode import decode_page, page_gray
    image = decode_page(path)
    gray = page_gray(path, image)
    out = []
    for b in page.balloons:
        box = {"x": b.x, "y": b.y, "w": b.w, "h": b.h}
        box["orientation"] = estimate_text_orientation(gray, box, page.lang)
        text = scanlate.ocr_box_region(path, box, page.lang, backend=args.ocr,
                                       tesseract_cmd=args.tesseract_cmd, image=image)
        out.append((cer(text, b.text), b.vertical, box["orientation"] == ("vertical" if b.vertical else "horizontal")))
    return out


def _english_regions(page: Page, detected: list) -> list:
    """A region with English in it on every true balloon, as the render gets them. `detected`: the
    detect stage's region per balloon (or None), whose font_size and kind it keeps. A cloud is a
    thought, which only a person sets, and takes the face the app gives one."""
    from scanlate import scanlate
    rng = random.Random(f"typeset-{page.name}")
    regions = []
    for b, det in zip(page.balloons, detected):
        det = det or {}
        thought = b.shape == "cloud"
        regions.append({"x": b.x, "y": b.y, "w": b.w, "h": b.h,
                        "kind": "thought" if thought else det.get("kind") or "bubble",
                        "language": det.get("language") or page.lang,
                        "skip": False, "include_sfx": False,
                        "font_category": scanlate._font_category({"kind": "thought"}, {}) if thought else "regular",
                        "translated_text": english_for(b.text, page.lang, rng),
                        "font_size": det.get("font_size") or 18})
    return regions


def _rendered(path: str, regions: list, mode: str) -> np.ndarray:
    from scanlate import scanlate_render
    with tempfile.TemporaryDirectory() as tmp:
        out_path = os.path.join(tmp, "out.png")
        scanlate_render.process_page(path, regions, out_path)
        return np.asarray(Image.open(out_path).convert(mode))


def run_typeset(page: Page, path: str, detected: list) -> dict:
    """Renders English into every true balloon with the app's render pass and
    measures, from the pixels: overflow past the balloon's inside, the English
    letter height against the source lettering, how much of the balloon the
    text block fills, and how much source ink the cleanup left behind.
    `detected`: as in _english_regions()."""
    import cv2
    from scanlate import scanlate_render
    from scanlate.scanlate_page_decode import decode_page
    bubbles = _english_regions(page, detected)
    out = _rendered(path, bubbles, "L")
    clean = np.asarray(page.clean.convert("L"))
    orig = np.asarray(page.image.convert("L"))
    new_ink = (out < 110) & (clean >= 160)
    overflow, heights, fills, art_lost = [], [], [], []
    for b in page.balloons:
        interior = balloon_interior(page.image.size, b)
        near = np.zeros_like(interior)
        near[max(0, b.y - 40):b.y + b.h + 40, max(0, b.x - 40):b.x + b.w + 40] = True
        overflow.append(int((new_ink & near & ~interior).sum()))
        # The balloon's outline and the art in its box's corners must survive.
        around = np.zeros_like(interior)
        around[max(0, b.y - 4):b.y + b.h + 4, max(0, b.x - 4):b.x + b.w + 4] = True
        around &= ~balloon_interior(page.image.size, b, erode=4)
        art = around & (clean < 110)
        art_lost.append(float((art & (out >= 160)).sum()) / max(int(art.sum()), 1))
        if not b.dark_on_white:
            # English is read as dark ink on a light ground; elsewhere that would measure leftovers.
            heights.append(None)
            fills.append(None)
            continue
        ink = (new_ink & interior).astype(np.uint8)
        n, _labels, stats, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
        hs = sorted(int(stats[i, cv2.CC_STAT_HEIGHT]) for i in range(1, n)
                    if stats[i, cv2.CC_STAT_AREA] >= 4)
        heights.append(hs[int(len(hs) * 0.9)] if hs else None)
        ys, xs = np.nonzero(ink)
        fills.append(((xs.max() - xs.min() + 1) * (ys.max() - ys.min() + 1)) / interior.sum()
                     if len(xs) else None)
    # Cleanup residue: erase only (no text drawn), then count surviving source ink.
    cleaned = decode_page(path)
    gray = cv2.cvtColor(cleaned, cv2.COLOR_BGR2GRAY)
    for bub in bubbles:
        scanlate_render.erase_lettering(path, bub, cleaned, gray)
    cleaned_gray = cv2.cvtColor(cleaned, cv2.COLOR_BGR2GRAY)
    cleaned_rgb = cv2.cvtColor(cleaned, cv2.COLOR_BGR2RGB)
    residue, ground_shift = [], []
    for b in page.balloons:
        tx, ty, tw, th = b.text_box
        # Erode 8 so a near-black balloon's 6 px light rim is outside the sample.
        sample = balloon_interior(page.image.size, b, erode=8)
        box_only = np.zeros_like(sample)
        box_only[ty:ty + th, tx:tx + tw] = True
        sample &= box_only
        ground_shift.append(abs(float(np.median(cleaned_gray[sample])) - float(np.median(clean[sample]))) / 255
                            if sample.any() else None)
        if b.dark_on_white:
            src = (orig[ty:ty + th, tx:tx + tw] < 110) & (clean[ty:ty + th, tx:tx + tw] >= 160)
            left = src & (cleaned_gray[ty:ty + th, tx:tx + tw] < 110)
        else:
            src, left = _styled_residue(page, cleaned_rgb, b.text_box)
        residue.append(float(left.sum()) / max(int(src.sum()), 1))
    return {"overflow": overflow, "heights": heights, "glyphs": [b.glyph for b in page.balloons],
            "fills": fills, "residue": residue, "art_lost": art_lost,
            "ground_shift": ground_shift}


def _protected_areas(path: str) -> tuple:
    """(mask, boxes) of what the app leaves alone on this page as censored."""
    from scanlate.scanlate_censor import Protected
    from scanlate.scanlate_page_decode import decode_page
    found = Protected(decode_page(path), [])
    return found.mask, found.boxes


def run_censor(page: Page, path: str, detected: list) -> dict:
    """What the app does to censored art. `kept`: the share of its pixels a render leaves exactly as they were
    when there is English in every balloon and on every bar and mosaic, as if the detector had fired on each
    and the reader had made something of it; None on a page with none. `false_alarms`: how many of the areas
    the app protects are mostly not censored."""
    found, boxes = _protected_areas(path)
    censored = page.censored if page.censored is not None else np.zeros(found.shape, bool)
    false_alarms = 0
    for box in boxes:
        spot = (slice(box["y"], box["y"] + box["h"]), slice(box["x"], box["x"] + box["w"]))
        if 2 * int((found & censored)[spot].sum()) < int(found[spot].sum()):
            false_alarms += 1
    kept = None
    if page.censored is not None:
        fired_on = [{**{k: g[k] for k in "xywh"}, "kind": "bubble", "language": page.lang, "skip": False,
                     "include_sfx": False, "font_category": "regular", "font_size": 18,
                     "translated_text": "Who is that?"} for g in page.guesses if g["label"] == "text_free"]
        out = _rendered(path, _english_regions(page, detected) + fired_on, "RGB")
        same = (out == np.asarray(page.image)).all(axis=2)
        # Rounded down, so that one changed pixel never reads as all of them kept.
        kept = math.floor(float(same[censored].mean()) * 10000) / 10000
    return {"kept": kept, "false_alarms": false_alarms}


def _styled_residue(page: Page, cleaned_rgb, text_box) -> tuple:
    """(lettering pixels, those the erase left) for lettering that is not dark on
    white. Lettering is whatever differs from the empty page in any channel, halo
    included; a pixel is left when it still stands out from the ground the erase
    made round it, so a balloon erased flat to another tone is not counted."""
    tx, ty, tw, th = text_box
    box = (slice(ty, ty + th), slice(tx, tx + tw))
    clean = np.asarray(page.clean, dtype=np.int16)[box]
    orig = np.asarray(page.image, dtype=np.int16)[box]
    after = cleaned_rgb[box].astype(np.int16)
    src = np.abs(orig - clean).max(axis=2) > STYLED_INK_STEP
    ground = np.median(after[~src], axis=0) if (~src).any() else np.median(after.reshape(-1, 3), axis=0)
    left = src & (np.abs(after - ground).max(axis=2) > STYLED_INK_STEP)
    return src, left


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------

def _mean(xs):
    xs = [x for x in xs if x is not None]
    return statistics.mean(xs) if xs else None


def _fmt(v, pct=False, digits=3):
    if v is None:
        return "n/a"
    return f"{v * 100:.1f}%" if pct else f"{v:.{digits}g}"


def summarize(results: list) -> dict:
    by = {}
    for r in results:
        by.setdefault(r["lang"], []).append(r)
    if any(r["kind"] != "plain" for r in results):
        for r in results:
            by.setdefault(r["kind"], []).append(r)
    by["all"] = results
    out = {}
    for key, rs in by.items():
        d = [r["detect"] for r in rs]
        truth, pred, hit = sum(x["truth"] for x in d), sum(x["predicted"] for x in d), sum(x["matched"] for x in d)
        oracle = [c for r in rs for c in r["oracle"]]
        ts = [r["typeset"] for r in rs]
        sizes = [(s, g) for t in ts for s, g in zip(t["heights"], t["glyphs"]) if s]
        out[key] = {
            "pages": len(rs),
            "recall": hit / truth if truth else None,
            "precision": hit / pred if pred else None,
            "ocr_regions": _mean([x["sent"] for x in d]),
            "cer_detected": _mean([c for x in d for c in x["cer_matched"]]),
            "cer_oracle": _mean([c for c, _v, _o in oracle]),
            "cer_oracle_vertical": _mean([c for c, v, _o in oracle if v]),
            "cer_oracle_horizontal": _mean([c for c, v, _o in oracle if not v]),
            "orientation_right": _mean([1.0 if o else 0.0 for _c, _v, o in oracle]),
            "ruby_pollution": _mean([v for x in d for v in x["ruby_polluted"]]),
            "as_bubble": _mean([1.0 if k == "bubble" else 0.0 for x in d for k in x["kinds"]]),
            "order_pairs": _mean([x["order_pairs"] for x in d]),
            "order_exact_pages": _mean([1.0 if x["order_exact"] else 0.0 for x in d]),
            "overflow_balloons": _mean([1.0 if o > OVERFLOW_PIXELS else 0.0 for t in ts for o in t["overflow"]]),
            "letter_px_median": statistics.median([s for s, _ in sizes]) if sizes else None,
            "letter_vs_source": _mean([s / g for s, g in sizes]),
            "tiny_text": _mean([1.0 if s < TINY_LETTER_PX else 0.0 for s, _ in sizes]),
            "fill": _mean([f for t in ts for f in t["fills"]]),
            "residue": _mean([x for t in ts for x in t["residue"]]),
            "art_lost": _mean([x for t in ts for x in t["art_lost"]]),
            "ground_changed": _mean([1.0 if x > GROUND_CHANGED else 0.0 for t in ts for x in t["ground_shift"]
                                     if x is not None]),
            "censor_kept": _mean([r["censor"]["kept"] for r in rs]),
            "censor_false_alarms": sum(r["censor"]["false_alarms"] for r in rs),
            "seconds_per_page": _mean([x["seconds"] for x in d]),
        }
    return out


ROWS = [
    ("Bubble recall (found / real)", "recall", True),
    ("Bubble precision (real / found)", "precision", True),
    ("Regions sent to OCR, per page", "ocr_regions", False),
    ("OCR character error, detected boxes", "cer_detected", True),
    ("OCR character error, true boxes", "cer_oracle", True),
    ("  vertical lettering", "cer_oracle_vertical", True),
    ("  horizontal lettering", "cer_oracle_horizontal", True),
    ("Text direction guessed right", "orientation_right", True),
    ("Balloons with furigana read into the text (--ruby)", "ruby_pollution", True),
    ("Found balloons classed as speech bubbles", "as_bubble", True),
    ("Reading order, pairs right", "order_pairs", True),
    ("Reading order, pages fully right", "order_exact_pages", True),
    ("Balloons with text overflow", "overflow_balloons", True),
    ("English letter height, median px", "letter_px_median", False),
    ("English letter height / source glyph", "letter_vs_source", False),
    (f"Balloons with English letters under {TINY_LETTER_PX} px", "tiny_text", True),
    ("Text block / balloon area", "fill", True),
    ("Source ink left after cleanup", "residue", True),
    ("Outline and art lost around balloons", "art_lost", True),
    ("Balloons whose ground changed tone after cleanup", "ground_changed", True),
    ("Censored pixels kept", "censor_kept", True),
    ("Censor false alarms", "censor_false_alarms", False),
    ("Detect + OCR seconds per page", "seconds_per_page", False),
]




def report_markdown(summary: dict, meta: dict) -> str:
    keys = [k for k in ("all",) + LANGS + ("plain",) + tuple(KINDS) if k in summary]
    kinds = ", ".join(meta["kinds"]) or "none"
    lines = ["# Baihe Scanlate bench report", "",
             f"- Pages: {summary['all']['pages']} synthetic ({', '.join(meta['langs'])}), seed {meta['seed']}, "
             f"odd-numbered ones degraded like a scan",
             f"- Plain pages per language: {meta['pages_per_lang']} · kinds: {kinds}, "
             f"{meta['kind_pages']} pages each per language",
             f"- Detector: {meta['detect']} · OCR: {meta['ocr'] or 'auto for each language'}",
             f"- Overrides: {', '.join(f'{k}={v}' for k, v in meta['overrides'].items()) or 'none'}",
             "", "| Measure | " + " | ".join(keys) + " |", "|---|" + "---|" * len(keys)]
    for label, key, pct in ROWS:
        lines.append(f"| {label} | " + " | ".join(_fmt(summary[k][key], pct) for k in keys) + " |")
    lines += ["", "Lower is better for regions sent to OCR, character error, furigana read, overflow, tiny text, residue, "
              "art lost, ground changed and false alarms; higher for the rest.",
              "Synthetic pages score the pipeline's mechanics, not a particular series.", ""]
    return "\n".join(lines)


def parse_overrides(pairs: list) -> dict:
    out = {}
    for pair in pairs or []:
        name, sep, value = pair.partition("=")
        if not sep:
            raise BenchError(f"--set needs NAME=VALUE, got {pair!r}.")
        out[name.strip()] = value.strip()
    return out


def parse_kinds(value: str) -> list:
    if value.strip() == "all":
        return list(KINDS)
    kinds = [k.strip() for k in value.split(",") if k.strip() and k.strip() != "none"]
    bad = [k for k in kinds if k not in KINDS]
    if bad:
        raise BenchError(f"Unknown page kind: {', '.join(bad)}; known: {', '.join(KINDS)}.")
    return kinds


# ---------------------------------------------------------------------------
# Baseline and compare
# ---------------------------------------------------------------------------

BASELINE_FORMAT = 1
CI_BASELINE = REPO_ROOT / "tools" / "scanlate_bench_baseline.json"
# Settings that change what a page scores: a baseline is compared only with a run
# that has the same ones. Overrides are not among them, since comparing one with
# the baseline is what --set is for.
BASELINE_SETTINGS = ("seed", "detect", "ocr", "skip_ocr", "ruby", "fonts")

# For each measure, which way is better and how far it may move the other way
# before it counts as worse. Two runs of one setup on one machine score the same
# to the last digit (the pages are seeded); the margins absorb what other OpenCV,
# Pillow and NumPy versions move (measured in the PR that added them).
PAGE_MEASURES = {
    "recall": ("higher", 0.0),
    "precision": ("higher", 0.0),
    "order_pairs": ("higher", 0.0),
    "cer_detected": ("lower", 0.02),
    # Regions sent to OCR that hold no balloon: against the plain count, finding one more balloon would be worse.
    "ocr_wasted": ("lower", 0),
    "censor_kept": ("higher", 0.0),
    "censor_false_alarms": ("lower", 0),
}
BALLOON_MEASURES = {
    "residue": ("lower", 0.01),
    "art_lost": ("lower", 0.01),
    "ground_shift": ("lower", 0.04),
    "overflow_px": ("lower", OVERFLOW_PIXELS),
    "letter_px": ("higher", 1),
    "fill": ("higher", 0.03),
    "orientation_right": ("higher", 0.0),
    "cer_oracle": ("lower", 0.05),
}
# A value this good is never a regression, however far it moved.
GOOD_ENOUGH = {"overflow_px": OVERFLOW_PIXELS, "ground_shift": GROUND_SHIFT_GOOD_ENOUGH}
PIXEL_MEASURES = {"overflow_px", "letter_px"}
COUNT_MEASURES = {"ocr_wasted", "censor_false_alarms"}


def _rounded(values: dict) -> dict:
    return {k: round(v, 4) if isinstance(v, float) else v for k, v in values.items() if v is not None}


def baseline_record(results: list, settings: dict) -> dict:
    """Every page's and balloon's numbers, keyed by page name: no art, no paths."""
    ocr = not settings["skip_ocr"]
    pages = {}
    for r in results:
        d, t = r["detect"], r["typeset"]
        page = {"recall": d["matched"] / d["truth"] if d["truth"] else None,
                "precision": d["matched"] / d["predicted"] if d["predicted"] else None,
                "order_pairs": d["order_pairs"],
                "cer_detected": _mean(d["cer_matched"]) if ocr else None,
                "ocr_wasted": d["sent"] - d["matched"],
                "censor_kept": r["censor"]["kept"], "censor_false_alarms": r["censor"]["false_alarms"]}
        balloons = [{"residue": t["residue"][k], "art_lost": t["art_lost"][k],
                     "ground_shift": t["ground_shift"][k], "overflow_px": t["overflow"][k],
                     "letter_px": t["heights"][k], "fill": t["fills"][k],
                     "orientation_right": 1.0 if right else 0.0, "cer_oracle": cer if ocr else None}
                    for k, (cer, _vertical, right) in enumerate(r["oracle"])]
        pages[r["page"]] = {"balloons_drawn": d["truth"], "page": _rounded(page),
                            "balloons": [_rounded(b) for b in balloons]}
    return {"format": BASELINE_FORMAT, "settings": settings, "pages": pages}


def write_baseline(path, record: dict) -> None:
    """One line per balloon, so a baseline update reads as a short diff in a PR."""
    def dumps(value):
        return json.dumps(value, sort_keys=True, ensure_ascii=False)
    pages = []
    for name in sorted(record["pages"]):
        p = record["pages"][name]
        balloons = ",\n".join(f"    {dumps(b)}" for b in p["balloons"])
        pages.append(f'  {dumps(name)}: {{"balloons_drawn": {p["balloons_drawn"]}, "page": {dumps(p["page"])},'
                     f'\n   "balloons": [\n{balloons}\n   ]}}')
    text = (f'{{"format": {record["format"]},\n "settings": {dumps(record["settings"])},\n "pages": {{\n'
            + ",\n".join(pages) + "\n }\n}\n")
    Path(path).write_text(text, encoding="utf-8")


def read_baseline(path) -> dict:
    try:
        record = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BenchError(f"Cannot read the baseline {path}: {exc}") from exc
    if not isinstance(record, dict) or record.get("format") != BASELINE_FORMAT:
        raise BenchError(f"{path} is not a scanlate bench baseline (format {BASELINE_FORMAT}).")
    return record


def settings_mismatch(old: dict, new: dict) -> list:
    """The settings in which a run differs from a baseline, as 'name: baseline -> run'."""
    out = []
    for key in BASELINE_SETTINGS:
        a, b = old.get(key), new.get(key)
        if key == "fonts":
            a, b = ({lang: font for lang, font in fonts.items() if lang in old.get(key, {}) and lang in new.get(key, {})}
                    for fonts in (a or {}, b or {}))
        if a != b:
            out.append(f"{key}: {a} -> {b}")
    return out


def _show(key: str, value) -> str:
    if value is None:
        return "n/a"
    if key in COUNT_MEASURES:
        return f"{value:g}"
    return f"{value:g} px" if key in PIXEL_MEASURES else f"{value * 100:.1f}%"


def _compare_measures(where: str, old: dict, new: dict, measures: dict, worse: list, better: list):
    for key, (way, margin) in measures.items():
        a, b = old.get(key), new.get(key)
        if a is None:
            continue
        line = f"{where}: {key} {_show(key, a)} -> {_show(key, b)}"
        if b is None:
            worse.append(line)
            continue
        gain = (b - a) if way == "higher" else (a - b)
        if gain < -margin - 1e-9 and not (key in GOOD_ENOUGH and b <= GOOD_ENOUGH[key]):
            worse.append(line)
        elif gain > margin + 1e-9:
            better.append(line)


def compare(baseline: dict, current: dict) -> dict:
    """Pages, balloons and measures that got worse or better than the baseline by
    more than their margin, and which pages could not be compared."""
    old_pages, new_pages = baseline["pages"], current["pages"]
    common = sorted(set(old_pages) & set(new_pages))
    worse, better = [], []
    for name in common:
        old, new = old_pages[name], new_pages[name]
        if old["balloons_drawn"] != new["balloons_drawn"]:
            worse.append(f"{name}: drawn with {new['balloons_drawn']} balloons, the baseline has "
                         f"{old['balloons_drawn']}: the page itself changed, so save the baseline again")
            continue
        _compare_measures(name, old["page"], new["page"], PAGE_MEASURES, worse, better)
        for k, (ob, nb) in enumerate(zip(old["balloons"], new["balloons"]), 1):
            _compare_measures(f"{name} balloon {k}", ob, nb, BALLOON_MEASURES, worse, better)
    return {"compared": common, "worse": worse, "better": better,
            "not_run": sorted(set(old_pages) - set(new_pages)),
            "not_in_baseline": sorted(set(new_pages) - set(old_pages))}


def compare_markdown(result: dict, baseline_name: str) -> str:
    lines = ["## Compared with the baseline", "",
             f"- Baseline {baseline_name}: {len(result['compared'])} pages compared"
             + (f", {len(result['not_run'])} of its pages not run" if result["not_run"] else "")
             + (f", {len(result['not_in_baseline'])} pages it does not have" if result["not_in_baseline"] else ""),
             ""]
    if result["worse"]:
        lines.append(f"**{len(result['worse'])} worse than the baseline** by more than their margin:")
        lines += [f"- {line}" for line in result["worse"]]
    else:
        lines.append("Nothing is worse than the baseline.")
    if result["better"]:
        lines += ["", f"{len(result['better'])} better; a PR that means to improve them saves the baseline again:"]
        lines += [f"- {line}" for line in result["better"][:30]]
        if len(result["better"]) > 30:
            lines.append(f"- and {len(result['better']) - 30} more")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------

def _page_plan(langs: list, kinds: list, args):
    for lang in langs:
        for i in range(args.pages):
            yield i, lang, "plain"
        for kind in kinds:
            if lang in KINDS[kind]:
                for i in range(args.kind_pages):
                    yield i, lang, kind


def _run_pages(langs, kinds, fonts, args) -> list:
    os.makedirs(args.out, exist_ok=True)
    results = []
    with tempfile.TemporaryDirectory() as tmp:
        for i, lang, kind in _page_plan(langs, kinds, args):
            memory_headroom.wait_for_free_ram(f"page {len(results) + 1}", release=whisper_models.release_gpu_models,
                                              say=lambda line: print(line, file=sys.stderr))
            page = make_page(i, lang, fonts, args.seed, ruby=args.ruby, kind=kind)
            path = os.path.join(tmp, f"{page.name}.png")
            page.image.save(path)
            if args.save_pages:
                page.image.save(os.path.join(args.out, f"{page.name}.png"))
            detect = run_detect_ocr(page, path, args)
            detected = detect.pop("per_balloon")
            r = {"page": page.name, "lang": lang, "kind": kind, "degraded": page.degraded,
                 "detect": detect,
                 "oracle": run_oracle_ocr(page, path, args),
                 "typeset": run_typeset(page, path, detected),
                 "censor": run_censor(page, path, detected)}
            results.append(r)
            print(f"{page.name}: found {r['detect']['matched']}/{r['detect']['truth']}, "
                  f"{r['detect']['predicted']} boxes", file=sys.stderr)
    return results


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--pages", type=int, default=8, help="plain pages per language (default 8)")
    ap.add_argument("--langs", default="ja,zh,ko")
    ap.add_argument("--kinds", default="all",
                    help=f"page kinds besides the plain pages: all, none or a list of {', '.join(KINDS)}")
    ap.add_argument("--kind-pages", type=int, default=2, help="pages of each kind per language (default 2)")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--detect", default="cv", choices=["cv", "ml", "auto"])
    ap.add_argument("--ocr", default=None, help="OCR backend for every language (default: the app's pick)")
    ap.add_argument("--tesseract-cmd", default=None)
    ap.add_argument("--font", default=None, help="one font file with CJK for every language")
    ap.add_argument("--set", action="append", dest="overrides", metavar="NAME=VALUE",
                    help="override a scanlate_tuning value for this run")
    ap.add_argument("--skip-ocr", action="store_true", help="score detection, order and typesetting only")
    ap.add_argument("--out", default=".", help="folder for the report, the JSON and sample pages")
    ap.add_argument("--ruby", action="store_true",
                    help="draw furigana beside vertical Japanese lettering and score how often OCR reads it")
    ap.add_argument("--save-pages", action="store_true", help="also write the generated pages")
    ap.add_argument("--save-baseline", metavar="FILE", help="keep every page's and balloon's numbers in FILE")
    ap.add_argument("--baseline", metavar="FILE",
                    help="compare with a saved baseline; exit 1 when anything got worse than its margin")
    args = ap.parse_args(argv)
    from scanlate import scanlate
    from scanlate import scanlate_fonts
    from scanlate import scanlate_tuning
    saved_tuning = {k: v for k, v in vars(scanlate_tuning).items() if k.isupper()}
    # English lettering is measured in the one bundled face, so the committed baseline holds on every
    # machine whatever comic or system faces it has (the comic faces are not in the repo).
    saved_faces = scanlate_fonts._SYSTEM_FONT_CANDIDATES
    bench_face = str(REPO_ROOT / "assets" / "fonts" / "Bangers-Regular.ttf")
    scanlate_fonts._SYSTEM_FONT_CANDIDATES = {"regular": [bench_face], "bold": [bench_face], "handwritten": []}
    saved_ocr = scanlate.ocr_box_region
    try:
        try:
            langs = [x.strip() for x in args.langs.split(",") if x.strip()]
            bad = [x for x in langs if x not in LANGS]
            if bad:
                raise BenchError(f"Unknown language: {', '.join(bad)}.")
            kinds = parse_kinds(args.kinds)
            overrides = parse_overrides(args.overrides)
            if overrides:
                scanlate_tuning.apply_overrides(overrides)
            fonts = {lang: find_font(lang, args.font) for lang in langs}
            settings = {"seed": args.seed, "detect": args.detect, "ocr": args.ocr, "skip_ocr": args.skip_ocr,
                        "ruby": args.ruby, "fonts": {lang: os.path.basename(f) for lang, f in fonts.items()}}
            baseline = read_baseline(args.baseline) if args.baseline else None
            if baseline:
                mismatch = settings_mismatch(baseline["settings"], settings)
                if mismatch:
                    raise BenchError("This run's settings differ from the baseline's, so they cannot be "
                                     "compared: " + "; ".join(mismatch))
        except (BenchError, ValueError) as exc:
            print(f"scanlate_bench: {exc}", file=sys.stderr)
            return 2
        if args.skip_ocr:
            scanlate.ocr_box_region = lambda *a, **k: ""
        try:
            results = _run_pages(langs, kinds, fonts, args)
        except memory_headroom.LowRamError as exc:
            print(f"scanlate_bench: {exc}", file=sys.stderr)
            return 2
    finally:
        # The tests call main() in-process: overrides and the OCR stub must not outlive the run.
        vars(scanlate_tuning).update(saved_tuning)
        scanlate.ocr_box_region = saved_ocr
        scanlate_fonts._SYSTEM_FONT_CANDIDATES = saved_faces
    summary = summarize(results)
    if args.skip_ocr:
        for row in summary.values():
            for key in [k for k in row if k.startswith("cer_")]:
                row[key] = None
    meta = {"langs": langs, "seed": args.seed, "detect": args.detect, "ocr": args.ocr,
            "overrides": overrides, "pages_per_lang": args.pages, "kinds": kinds, "kind_pages": args.kind_pages}
    record = baseline_record(results, settings)
    report = report_markdown(summary, meta)
    status = 0
    if baseline:
        result = compare(baseline, record)
        if not result["compared"]:
            print("scanlate_bench: no page of this run is in the baseline.", file=sys.stderr)
            return 2
        report += "\n" + compare_markdown(result, os.path.basename(args.baseline))
        status = 1 if result["worse"] else 0
    Path(args.out, REPORT_NAME).write_text(report, encoding="utf-8")
    Path(args.out, JSON_NAME).write_text(json.dumps({"meta": meta, "summary": summary}, indent=2),
                                         encoding="utf-8")
    if args.save_baseline:
        write_baseline(args.save_baseline, record)
    print(report)
    return status


if __name__ == "__main__":
    sys.exit(main())
