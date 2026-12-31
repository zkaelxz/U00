"""
hardsub_ocr.py -- extracts subtitle text that's burned directly into a
video's pixels ("hardsubs"), for content where there's no separate audio
track worth transcribing that actually matches the caption -- an edited
compilation clip, a variety show, a short with a caption over background
music -- or where the on-screen caption is simply what should be
translated, whatever the audio happens to contain.

Distinct from ocr.py's page-image OCR (built for scanned novel/manga
pages -- one text block per still image): this operates on VIDEO. It has
to sample many frames, figure out WHERE on screen the caption sits
(auto-detected, not user-picked), and collapse many frames showing the
same caption into one timed subtitle cue instead of treating each sampled
frame as its own line.

Known limitations, honestly, not swept under the rug:
  - Only the RapidOCR path finds more than one caption area (other rows, or
    two speakers side by side), and only from the text in its sampled
    frames. The other engines read one band, the single highest-scoring
    region.
  - Detection is a heuristic (edge density + temporal stability), not a
    trained model -- it can be fooled by a static logo/watermark (also
    high density, low variance) or miss a caption style with unusually
    thin/low-contrast text.
  - A stability filter (dedupe_into_cues' min_consecutive_samples) means a
    caption that's only ever sampled once -- shorter than one sample
    interval, or cut off by the video ending mid-caption -- gets dropped
    as indistinguishable from a one-frame misread/transition-frame blip.
    Lowering the sample interval catches shorter captions without
    weakening the filter.
None of these need to be solved before this is useful; they're places a
person may need to intervene (pick a different sample interval, or a
future manual region override) rather than bugs.
"""
import collections
import difflib
import importlib.util
import os
import subprocess
import tempfile
from typing import NamedTuple

import cv2
import numpy as np

from image_ocr import ocr as ocr_module
from lib import proc
from engine_backends.redaction import redact_secrets
import segment
import storage
import video_export
from lib.no_window import NO_WINDOW


# Frame sampling decodes the whole video once; generous for a multi-hour file.
EXTRACT_FRAMES_TIMEOUT_SECONDS = 4 * 3600
# Every sampled frame is written before OCR starts, so a multi-hour 1080p or
# 4K video at full size can fill the disk. Captions stay readable at this
# width, and the caption band is found in fractions of the height, so a
# smaller frame changes nothing else. A narrower video is never upscaled.
FRAME_MAX_WIDTH = 1280


def extract_frames(video_path: str, out_dir: str, interval_sec: float = 1.0,
                   job_id: str | None = None):
    """
    Samples one frame every `interval_sec` seconds via ffmpeg's own fps
    filter (which decodes once, straight through -- far faster than
    seeking frame-by-frame from Python for a multi-hour file), saved as
    numbered JPEGs in out_dir (near-lossless; a PNG per second of a long 1080p
    video would take tens of GB), no wider than FRAME_MAX_WIDTH. Returns [(timestamp_seconds, path), ...] in
    order; each frame is the picture on screen at its timestamp. With job_id, the ffmpeg run is killed
    when that job's cancel is requested (JobCancelled); either way it is killed after
    EXTRACT_FRAMES_TIMEOUT_SECONDS.
    """
    os.makedirs(out_dir, exist_ok=True)
    pattern = os.path.join(out_dir, "frame_%06d.jpg")
    # The fps filter's default rounding fills output frame i with the last frame before
    # (i + 0.5) * interval, half an interval after the time it is labelled with. round=up takes the
    # last frame at or before i * interval instead. start_time=0 numbers the output from 0 s when
    # the video stream starts after the audio (mkv, mp4, mov); without it the numbering rests on
    # whether ffmpeg's output side pads that gap. MPEG-TS input is not covered: there ffmpeg moves
    # 0 s to the video's own start.
    cmd = ["ffmpeg", "-y", *video_export.local_input(), "-i", video_path,
           "-vf", f"fps=1/{interval_sec}:start_time=0:round=up,scale='min({FRAME_MAX_WIDTH},iw)':-2",
           "-q:v", "2", pattern]
    if job_id:
        import background_jobs
        background_jobs.run_cancellable(job_id, cmd, timeout=EXTRACT_FRAMES_TIMEOUT_SECONDS)
    else:
        subprocess.run(cmd, check=True, capture_output=True,
                       timeout=EXTRACT_FRAMES_TIMEOUT_SECONDS, creationflags=NO_WINDOW)
    frames = sorted(f for f in os.listdir(out_dir) if f.startswith("frame_"))
    return [(i * interval_sec, os.path.join(out_dir, f)) for i, f in enumerate(frames)]


def extract_picture_subtitle_frames(video_path: str, stream_index: int, out_dir: str, interval_sec: float,
                                    size: tuple, duration: float, job_id: str | None = None):
    """Like extract_frames, but for a picture subtitle track (PGS, DVD): the track is drawn over a
    black canvas of its own size, so each sampled frame holds only the caption on screen then. Same
    return shape as extract_frames. A caption shorter than the interval can fall between samples."""
    os.makedirs(out_dir, exist_ok=True)
    width, height = size
    canvas = f"color=c=black:s={width}x{height}:r=1/{interval_sec}:d={duration}"
    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", canvas,
           *video_export.local_input(), "-i", video_path,
           "-filter_complex",
           f"[0:v][1:{stream_index}]overlay=shortest=1,scale='min({FRAME_MAX_WIDTH},iw)':-2",
           "-q:v", "2", os.path.join(out_dir, "frame_%06d.jpg")]
    import background_jobs
    if job_id:
        background_jobs.run_cancellable(job_id, cmd, timeout=EXTRACT_FRAMES_TIMEOUT_SECONDS)
    else:
        run = proc.run_captured(cmd, EXTRACT_FRAMES_TIMEOUT_SECONDS)
        if run.timed_out or run.returncode != 0:
            raise subprocess.CalledProcessError(run.returncode or -1, cmd, stderr=run.stderr)
    frames = sorted(f for f in os.listdir(out_dir) if f.startswith("frame_"))
    return [(i * interval_sec, os.path.join(out_dir, f)) for i, f in enumerate(frames)]


def _edge_row_profile(gray: np.ndarray) -> np.ndarray:
    """Canny edge density per row. Burned-in captions are almost always
    rendered with a lot of local contrast (white fill / black stroke, or
    the reverse) to stay readable over arbitrary video underneath, which
    shows up as a strong, horizontally-continuous band of edges."""
    edges = cv2.Canny(gray, 80, 160)
    return edges.mean(axis=1)


def detect_caption_band(frame_paths, sample_count: int = 12, band_frac: float = 0.12,
                         pad_frac: float = 0.6, zones=()):
    """
    Looks at up to `sample_count` frames spread evenly across the video and
    scores every row band on two things: how much edge density it has
    (text has a lot of edges) and how STABLE that edge pattern is across
    samples (a caption sits still and only changes when the line changes;
    ordinary video content's edges shift constantly as things move).
    Density alone would false-positive on any busy background; stability
    alone would false-positive on a static logo/letterbox -- combining
    them favors an actual recurring caption over either.

    The scoring window itself is only `band_frac` of the frame height,
    picked at whichever position scores highest -- for a caption that's
    genuinely taller than that window (a stylized two-line caption is a
    common real case), the best-scoring position tends to settle over
    the busier of the two lines rather than spanning both, clipping the
    other one out of every OCR crop. `pad_frac` expands the returned
    band by that fraction of band_rows on each side after the position
    is picked, so a second line just above or below the highest-scoring
    stripe still ends up inside the crop -- padding with a bit of plain
    background costs OCR accuracy far less than cropping out real text
    does, so this errs toward including it.

    Returns (y_start, y_end) as fractions (0.0-1.0) of frame height, so
    it applies regardless of the video's actual resolution. Returns None
    if fewer than 2 usable frames are available (variance needs at least
    2 samples) -- the caller falls back to a fixed default band then.
    """
    if len(frame_paths) < 2:
        return None
    idxs = sorted(set(np.linspace(0, len(frame_paths) - 1,
                                   min(sample_count, len(frame_paths))).astype(int)))
    profiles = []
    height = None
    for i in idxs:
        img = cv2.imread(frame_paths[i], cv2.IMREAD_GRAYSCALE)
        if img is None:
            continue
        img = _blank_zones(img, zones)
        if height is None:
            height = img.shape[0]
        elif img.shape[0] != height:
            img = cv2.resize(img, (img.shape[1], height))
        profiles.append(_edge_row_profile(img))
    if len(profiles) < 2 or not height:
        return None

    stack = np.stack(profiles)
    mean_density = stack.mean(axis=0)
    variance = stack.var(axis=0)
    # Normalized so neither term dominates purely from differing scale.
    score = (mean_density / (mean_density.max() + 1e-6)
              - 0.5 * (variance / (variance.max() + 1e-6)))

    band_rows = max(1, int(height * band_frac))
    # A sliding-window sum via cumsum -- O(height) instead of O(height^2)
    # for what would otherwise be a lot of frame heights over long videos.
    cumsum = np.concatenate([[0.0], np.cumsum(score)])
    window_sums = cumsum[band_rows:] - cumsum[:-band_rows]
    best_start = int(np.argmax(window_sums))
    best_end = best_start + band_rows

    pad = int(band_rows * pad_frac)
    best_start = max(0, best_start - pad)
    best_end = min(height, best_end + pad)
    return (best_start / height, best_end / height)


# Chat or HUD text sits wholly in one half of the frame; a caption crosses the middle even when short.
_CENTRE_MARGIN = 0.02
_ZONE_PAD = 0.005
# A chat panel is read in several of the sampled frames and holds several lines at once; a lone
# label seen once is not worth blanking.
_ZONE_MIN_FRAMES = 3
_ZONE_MIN_SHARE = 0.25
_ZONE_MIN_BOXES_PER_FRAME = 2
# Side text wider than this is a caption set to one side, not a chat column.
_SIDE_MAX_WIDTH = 0.3
_EDGE_REACH = 0.1
# Rows further apart than this are separate panels (a goals box and a chat list share a column).
_PANEL_ROW_GAP = 0.06
# A label, logo or card that stays put: the same place and size in this share of the sampled frames.
_STATIC_SHARE = 0.3
_STATIC_TOL = 0.012
ZONE_SAMPLE_FRAMES = 40
_BAND_PAD = 0.04
# Wider than this the text found is scattered scene text, not one caption area.
_MAX_BAND = 0.5
# A caption line only grazing a zone's edge trims the zone; one that crosses a large panel does not.
_EDGE_OVERLAP = 0.012


def _same_place(a, b) -> bool:
    return all(abs(a[i] - b[i]) <= _STATIC_TOL * (2 if i > 1 else 1) for i in range(4))


def _static_boxes(frames_boxes):
    """Boxes found at the same place and size in _STATIC_SHARE of the frames, one per place."""
    need = max(_ZONE_MIN_FRAMES, _STATIC_SHARE * len(frames_boxes))
    found = []
    for boxes in frames_boxes:
        for b in boxes:
            if any(_same_place(b, f) for f in found):
                continue
            seen = sum(any(_same_place(b, o) for o in other) for other in frames_boxes)
            if seen >= need:
                found.append(b)
    return found


def _side_panels(frames_boxes, left: bool):
    """Rectangles of the narrow text kept to one side of the frame, one per run of rows."""
    def on_side(b):
        if b[2] - b[0] > _SIDE_MAX_WIDTH:
            return False
        # Chat and HUD text hugs the frame's edge; a short caption set to one side does not.
        return b[0] <= _EDGE_REACH and b[2] <= 0.5 if left else b[2] >= 1 - _EDGE_REACH and b[0] >= 0.5
    per_frame = [[b for b in boxes if on_side(b) and not (b[0] < 0.5 < b[2])] for boxes in frames_boxes]
    busy = [boxes for boxes in per_frame if len(boxes) >= _ZONE_MIN_BOXES_PER_FRAME]
    if len(busy) < max(_ZONE_MIN_FRAMES, _ZONE_MIN_SHARE * len(frames_boxes)):
        return []
    side = sorted((b for boxes in busy for b in boxes), key=lambda b: b[1])
    runs, run = [], [side[0]]
    for b in side[1:]:
        if b[1] - max(r[3] for r in run) > _PANEL_ROW_GAP:
            runs.append(run)
            run = []
        run.append(b)
    runs.append(run)
    panels = []
    for run in runs:
        frames_with = sum(any(b in run for b in boxes) for boxes in busy)
        if len(run) >= _ZONE_MIN_BOXES_PER_FRAME * _ZONE_MIN_FRAMES and frames_with >= _ZONE_MIN_FRAMES:
            panels.append([min(b[0] for b in run), min(b[1] for b in run),
                           max(b[2] for b in run), max(b[3] for b in run)])
    return panels


def find_no_touch_zones(frames_boxes):
    """frames_boxes: per sampled frame, its text boxes as (x0, y0, x1, y1) fractions of the frame.
    Returns the rectangles (x0, y0, x1, y1) of text that is not the caption: labels and cards that
    stay in one place, and the chat panels and corner text that keep to the left or right half while
    a caption crosses the middle."""
    frames_boxes = [list(boxes) for boxes in frames_boxes if boxes is not None]
    if not frames_boxes:
        return []
    zones = [list(b) for b in _static_boxes(frames_boxes)]
    for left in (True, False):
        for zone in _side_panels(frames_boxes, left):
            # A caption line that runs into a panel's columns in a frame where the panel is also
            # drawn limits the zone to the columns left of that line.
            for boxes in frames_boxes:
                if not any(b[0] >= zone[0] and b[2] <= zone[2] and b[1] >= zone[1] and b[3] <= zone[3] for b in boxes):
                    continue
                for cap in boxes:
                    if cap[0] < 0.5 < cap[2] and cap[1] < zone[3] and cap[3] > zone[1] and zone[0] < cap[0] < zone[2]:
                        zone[2] = cap[0] if left else zone[2]
                        if not left:
                            zone[0] = max(zone[0], cap[2])
            if zone[2] - zone[0] > 0.02:
                zones.append(zone)
    padded = [[max(0.0, z[0] - _ZONE_PAD), max(0.0, z[1] - _ZONE_PAD),
               min(1.0, z[2] + _ZONE_PAD), min(1.0, z[3] + _ZONE_PAD)] for z in zones]
    return [tuple(z) for z in _clear_of_text(padded, [b for boxes in frames_boxes for b in boxes])]


def _clear_of_text(zones, boxes):
    """Zones trimmed where they run over the edge of text that belongs to no zone, so a caption line
    next to a ticker or panel is not cut by the blanking."""
    for z in zones:
        for b in boxes:
            if _in_zone(b, zones):
                continue
            overlap = min(b[3], z[3]) - max(b[1], z[1])
            if b[0] < z[2] and b[2] > z[0] and 0 < overlap <= _EDGE_OVERLAP:
                if (b[1] + b[3]) / 2 < (z[1] + z[3]) / 2:
                    z[1] = max(z[1], b[3] + 0.002)
                else:
                    z[3] = min(z[3], b[1] - 0.002)
    return [z for z in zones if z[3] - z[1] > 0.01 and z[2] - z[0] > 0.01]


def _in_zone(box, zones) -> bool:
    """True when half or more of the box lies in a zone: a wide caption line whose middle happens to
    cross a small label is still a caption."""
    area = max(1e-9, (box[2] - box[0]) * (box[3] - box[1]))
    for z in zones:
        w, h = min(box[2], z[2]) - max(box[0], z[0]), min(box[3], z[3]) - max(box[1], z[1])
        if w > 0 and h > 0 and w * h >= 0.5 * area:
            return True
    return False


# Text that shows in this share of the sampled frames is an overlay (a title, a logo, a prop's
# lettering), wherever the picture moves it; captions change.
_OVERLAY_SHARE = 0.35
_OVERLAY_MIN_CHARS = 2


def find_overlay_texts(frames_boxes):
    """Normalized texts that recur across the sampled frames, from boxes whose fifth item is the
    text. Pure digits and punctuation (a clock, a score) are left to the zones."""
    frames = [[_normalize_for_compare(b[4]) for b in boxes if len(b) > 4] for boxes in frames_boxes]
    need = max(_ZONE_MIN_FRAMES, _OVERLAY_SHARE * len(frames))
    overlays = []
    for texts in frames:
        for norm in texts:
            if len(norm) < _OVERLAY_MIN_CHARS or not any(c.isalpha() for c in norm):
                continue
            if any(_same_caption(norm, known) for known in overlays):
                continue
            if sum(any(_same_caption(norm, other) for other in frame) for frame in frames) >= need:
                overlays.append(norm)
    return overlays


# A leftover of an overlay (a glyph or two misread) is half or more the overlay's text at a similar
# length; a caption that merely shares a few words with long UI text is much shorter.
_OVERLAY_LOOSE_RATIO = 0.5
_OVERLAY_LOOSE_LENGTH = 0.6


def _is_overlay_line(norm: str, overlays) -> bool:
    for known in overlays:
        if _same_caption(norm, known):
            return True
        if (known and min(len(norm), len(known)) / max(len(norm), len(known)) >= _OVERLAY_LOOSE_LENGTH
                and difflib.SequenceMatcher(None, norm, known).ratio() >= _OVERLAY_LOOSE_RATIO):
            return True
    return False


def _drop_overlay_lines(text: str, overlays) -> str:
    if not overlays:
        return text
    lines = text.split("\n")
    keep = [line for line in lines if not _is_overlay_line(_normalize_for_compare(line), overlays)]
    # A lone character is a real caption ("好") as often as a stray glyph; beside other lines it is the glyph.
    kept = [line for line in keep if len(_normalize_for_compare(line)) > 1]
    return "\n".join(kept if kept else keep)


def caption_band_from_boxes(frames_boxes, zones, min_boxes: int = 3, overlays=()):
    """(top, bottom) fractions covering the text that is outside every zone and is not an overlay,
    or None when too little of it was seen to say. The rows the captions really use, however the
    video was composed; when the text is scattered over most of the frame, the densest stretch of
    rows is taken, since captions keep to their rows and scene text does not."""
    kept = [b for boxes in frames_boxes if boxes for b in _caption_boxes(boxes, zones, overlays)]
    if len(kept) < min_boxes:
        return None
    top, bottom = min(b[1] for b in kept), max(b[3] for b in kept)
    if bottom - top > _MAX_BAND:
        best = max((sum(t <= (b[1] + b[3]) / 2 <= t + _MAX_BAND for b in kept), t)
                   for t in np.arange(0.0, 1.0 - _MAX_BAND + 1e-9, 0.01))
        top = best[1]
        inside = [b for b in kept if top <= (b[1] + b[3]) / 2 <= top + _MAX_BAND]
        top, bottom = min(b[1] for b in inside), max(b[3] for b in inside)
    # The sampled frames show only some of the captions, so the extremes seen are padded: a band that
    # clips the top or bottom line of a longer caption loses text, a band a little tall loses nothing.
    return max(0.0, top - _BAND_PAD), min(1.0, bottom + _BAND_PAD)


class Area(NamedTuple):
    """Rows of the frame read for captions, as fractions of its height. With `split`, the left and
    right halves hold different captions and are timed apart."""
    top: float
    bottom: float
    split: bool = False


# Text rows further apart than this belong to different captions; wider than the two paddings together,
# so neighbouring areas never read the same row.
_AREA_ROW_GAP = 0.1
_MAX_EXTRA_AREAS = 3
# Side by side means a box centre clearly left or right of the middle; more than this share of
# centred boxes is one centred caption that sometimes reads as two boxes.
_COLUMN_OFFSET = 0.1
_COLUMN_MAX_CENTRED = 0.2


def _holds_captions(frames_boxes) -> bool:
    """True when these boxes (per frame) are seen often enough and keep changing. A sign, a panel title
    or a stray bit of scene text does not."""
    texts = [_normalize_for_compare("".join(b[4] for b in boxes)) for boxes in frames_boxes if boxes]
    texts = [t for t in texts if any(c.isalpha() for c in t)]
    distinct = []
    for text in texts:
        if not any(_same_caption(text, other) for other in distinct):
            distinct.append(text)
    return len(distinct) >= max(_ZONE_MIN_FRAMES, len(texts) / 2)


def _side_by_side(frames_boxes) -> bool:
    boxes = [b for frame in frames_boxes for b in frame]
    offsets = [(b[0] + b[2]) / 2 - 0.5 for b in boxes]
    if sum(abs(o) < _COLUMN_OFFSET for o in offsets) > _COLUMN_MAX_CENTRED * len(boxes):
        return False
    return all(_holds_captions([[b for b in frame if side * ((b[0] + b[2]) / 2 - 0.5) >= _COLUMN_OFFSET]
                                for frame in frames_boxes]) for side in (-1, 1))


def _row_clusters(boxes) -> list:
    """The boxes grouped into stretches of rows with no gap wider than _AREA_ROW_GAP."""
    clusters, bottom = [], None
    for b in sorted(boxes, key=lambda b: b[1]):
        if bottom is None or b[1] - bottom > _AREA_ROW_GAP:
            clusters.append([])
            bottom = b[3]
        clusters[-1].append(b)
        bottom = max(bottom, b[3])
    return clusters


def caption_areas(frames_boxes, zones, band, overlays=()) -> list:
    """The band (as found by caption_band_from_boxes) first, then every other stretch of rows that also
    holds captions, each marked when two captions sit side by side in it. The band itself is never moved
    or narrowed, so a video with one caption area is read as it always was."""
    kept = [_caption_boxes(boxes, zones, overlays) for boxes in frames_boxes if boxes is not None]

    def inside(b, top, bottom):
        return top <= (b[1] + b[3]) / 2 <= bottom

    def area(top, bottom):
        return Area(top, bottom, _side_by_side([[b for b in boxes if inside(b, top, bottom)] for boxes in kept]))

    outside = [b for boxes in kept for b in boxes if not inside(b, *band)]
    extra = []
    for cluster in _row_clusters(outside):
        members = set(cluster)
        frames = [[b for b in boxes if b in members] for boxes in kept]
        if not _holds_captions(frames):
            continue
        top = max(0.0, min(b[1] for b in cluster) - _BAND_PAD)
        bottom = min(1.0, max(b[3] for b in cluster) + _BAND_PAD, top + _MAX_BAND)
        # Stops at the band so that no row is read into two areas.
        if (top + bottom) / 2 < (band[0] + band[1]) / 2:
            bottom = min(bottom, band[0])
        else:
            top = max(top, band[1])
        if bottom > top:
            extra.append((sum(map(bool, frames)), top, bottom))
    most_seen = sorted(extra, reverse=True)[:_MAX_EXTRA_AREAS]
    return [area(*band)] + [area(top, bottom) for _n, top, bottom in sorted(most_seen, key=lambda e: e[1])]


def _caption_boxes(boxes, zones, overlays) -> list:
    """The boxes that may be caption text: outside every zone and not an overlay."""
    return [b for b in boxes if not _in_zone(b, zones) and not (len(b) > 4 and any(
        _same_caption(_normalize_for_compare(b[4]), o) for o in overlays))]


class _ZoneSet(list):
    """The zones, plus the video's static picture for the zones that hold fixed text over a fixed
    background: a caption drawn across such a zone keeps its strokes (see _blank_zones)."""
    layer: tuple | None = None  # (median picture, mask of pixels that stay put) of the sampled frames
    pixel_zones: list | tuple = ()  # the zones to blank pixel by pixel


_STATIC_PIXEL_TOL = 35
_STATIC_PIXEL_SHARE = 0.6
_LAYER_FRAMES = 16


def _static_layer(images):
    """(median picture, mask of pixels within tolerance of it in most frames), or None."""
    images = [im for im in images if im is not None]
    if len(images) < 3 or any(im.shape != images[0].shape for im in images):
        return None
    stack = np.stack(images)
    median = np.median(stack, axis=0).astype(np.uint8)
    close = np.abs(stack.astype(np.int16) - median.astype(np.int16)).max(axis=3) <= _STATIC_PIXEL_TOL
    return median, close.mean(axis=0) >= _STATIC_PIXEL_SHARE


def _blank_zones(img: np.ndarray, zones) -> np.ndarray:
    """img with each zone filled with the frame's median grey, so no text stroke is left to read.
    A zone of fixed text over a fixed background blanks only the pixels that match the video's static
    picture, so a caption drawn across it is still read whole."""
    if not zones:
        return img
    out = img.copy()
    h, w = out.shape[:2]
    grey = np.median(out)
    layer = getattr(zones, "layer", None)
    pixel = set(getattr(zones, "pixel_zones", ()))
    if layer is not None and layer[0].shape != out.shape:
        layer = None
    for zone in zones:
        x0, y0, x1, y1 = zone
        ys, ye, xs, xe = int(y0 * h), int(y1 * h + 1), int(x0 * w), int(x1 * w + 1)
        if layer is None or tuple(zone) not in pixel:
            out[ys:ye, xs:xe] = grey
            continue
        same = np.abs(out[ys:ye, xs:xe].astype(np.int16) - layer[0][ys:ye, xs:xe].astype(np.int16)).max(axis=2)
        mask = cv2.dilate(((same <= _STATIC_PIXEL_TOL) & layer[1][ys:ye, xs:xe]).astype(np.uint8),
                          np.ones((3, 3), np.uint8)).astype(bool)
        out[ys:ye, xs:xe][mask] = grey
    return out


# Text that reads the same in this share of the frames it is seen in is fixed, not a caption.
_FIXED_TEXT_SHARE = 0.7
_FIXED_ZONE_MAX_WIDTH = 0.45


def _pixel_zones(zones, frames_boxes, stable_of):
    """The zones to blank pixel by pixel: those over fixed text (the same words at the same place in
    most frames) whose background is also fixed, so only text could differ from the static picture."""
    fixed = []
    for box in _static_boxes([[tuple(b[:4]) for b in boxes] for boxes in frames_boxes]):
        texts = [_normalize_for_compare(o[4]) for boxes in frames_boxes for o in boxes if _same_place(tuple(o[:4]), box)]
        if texts and max(texts.count(t) for t in set(texts)) / len(texts) >= _FIXED_TEXT_SHARE:
            fixed.append(box)
    out = []
    for z in zones:
        if z[2] - z[0] >= _FIXED_ZONE_MAX_WIDTH:
            continue
        over = any(max(0, min(z[2], b[2]) - max(z[0], b[0])) * max(0, min(z[3], b[3]) - max(z[1], b[1]))
                   >= 0.6 * max(1e-9, (b[2] - b[0]) * (b[3] - b[1])) for b in fixed)
        if over and stable_of(z) >= _STATIC_PIXEL_SHARE:
            out.append(tuple(z))
    return out


def _detect_zones(frames, language="zh"):
    """(no-touch zones, caption areas or None, overlay texts) of a video, found from a full-frame read
    of a few sampled frames. A reader that fails or is absent means nothing found, never a failed run."""
    if len(frames) < 2:
        return [], None, []
    idxs = sorted(set(np.linspace(0, len(frames) - 1, min(ZONE_SAMPLE_FRAMES, len(frames))).astype(int)))
    frames_boxes, kept = [], []
    layer_every = max(1, len(idxs) // _LAYER_FRAMES)
    for n, i in enumerate(idxs):
        img = cv2.imread(frames[i][1])
        if img is None:
            continue
        h, w = img.shape[:2]
        try:
            lines = ocr_module.rapidocr_lines(img, language)
        except Exception:
            return [], None, []
        frames_boxes.append([(x / w, y / h, (x + bw) / w, (y + bh) / h, text)
                             for text, _c, (x, y, bw, bh) in lines])
        if n % layer_every == 0:
            kept.append(img)
    zones = _ZoneSet(find_no_touch_zones(frames_boxes))
    layer = _static_layer(kept) if zones else None
    if layer is not None:
        def stable_of(z):
            ys, ye, xs, xe = (int(z[1] * h), int(z[3] * h + 1), int(z[0] * w), int(z[2] * w + 1))
            return float(layer[1][ys:ye, xs:xe].mean()) if ye > ys and xe > xs else 0.0
        zones.layer = layer
        zones.pixel_zones = _pixel_zones(zones, frames_boxes, stable_of)
    overlays = find_overlay_texts(frames_boxes)
    band = caption_band_from_boxes(frames_boxes, zones, overlays=overlays)
    areas = caption_areas(frames_boxes, zones, band, overlays) if band else None
    return zones, areas, overlays


def _upscale_for_ocr(crop: np.ndarray, min_height: int = 120, max_scale: float = 3.0) -> np.ndarray:
    """A caption band cropped from a small/compressed source (a downloaded
    livestream VOD is a common case) can end up too short for either OCR
    engine's own text detector to render fine stroke detail cleanly --
    confirmed by direct testing to be a real source of misreads on
    characters that differ by a single small stroke or radical (e.g. 妳
    vs 你, 挑 vs 跳). Upscaling before OCR gives the detector/recognizer
    more pixels to work with; only crops actually below `min_height` are
    touched; already-tall crops are returned unchanged rather than being
    blown up (and slowed down) for no benefit."""
    height = crop.shape[0]
    if height <= 0 or height >= min_height:
        return crop
    scale = min(max_scale, min_height / height)
    return cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)


# Codes from PaddleOCR 3.x's own language list. "ch" also reads Traditional
# Chinese (PP-OCRv5's default model covers Simplified, Traditional, English
# and Japanese), so chinese_script only matters to Tesseract. Page OCR keeps
# its own map in ocr.py, where Japanese is not routed to Paddle.
_HARDSUB_PADDLE_LANG = {"zh": "ch", "ko": "korean", "ja": "japan"}

PADDLE_MISSING_NOTE = "PaddleOCR isn't installed, so Tesseract was used."
QWEN3_VL_FALLBACK_NOTE = "Qwen3-VL could not read the frames ({reason}), so RapidOCR was used."

# RapidOCR's wheel model reads Chinese; Korean has its own recognizer (ocr.extract_text_rapidocr).
_HARDSUB_RAPIDOCR_LANGS = {"zh", "ko", "ja"}


def paddle_installed() -> bool:
    # Both are needed: paddleocr is only the wrapper, paddlepaddle runs it.
    return (importlib.util.find_spec("paddleocr") is not None
            and importlib.util.find_spec("paddle") is not None)


def resolve_backend(requested: str, language: str):
    """(backend that will run, note or None). Only "auto" is ever changed: an
    explicit backend is kept, so a missing one then fails loudly instead of
    silently reading with a different engine. Auto prefers RapidOCR, then PaddleOCR."""
    if requested != "auto":
        return requested, None
    if language not in _HARDSUB_PADDLE_LANG:
        return "tesseract", None
    if language in _HARDSUB_RAPIDOCR_LANGS and ocr_module.backend_problem("rapidocr") is None:
        return "rapidocr", None
    if paddle_installed():
        return "paddle", None
    return "tesseract", PADDLE_MISSING_NOTE


def _cancel_probe(cancel_check):
    """A True-when-cancelled view of a check that raises on cancel, for engines that poll
    mid-frame. The loop's own next cancel_check raises the real exception."""
    def stopped() -> bool:
        try:
            cancel_check()
        except Exception:
            return True
        return False
    return stopped if cancel_check else None


def _medium_reader_ready(lang: str) -> bool:
    """Whether this frame is read with the larger pair: only while its GPU engine is ready.
    On 1,715 checked Chinese captions it got 97.3% of lines exact against the small pair's 95.5%,
    and on the GPU it read a video's captions 4x faster than the small pair on the CPU. On the
    CPU it is about 3x slower than the small pair, so while the GPU is not allowed, has no room or
    is still loading, or its weights are not on disk (a video never starts that download), the small
    pair keeps the run going. Korean has its own recognizer."""
    if lang == "ko":
        return False
    from image_ocr import ocr_worker
    return ocr_worker.start_gpu_load("medium")


def _region_crop(img: np.ndarray, region) -> np.ndarray:
    h = img.shape[0]
    return _upscale_for_ocr(img[int(region[0] * h):int(region[1] * h), :])


def _ocr_frame_region(path: str, region, lang: str, backend: str, tesseract_cmd: str | None = None,
                      on_timeout=None, should_stop=None, zones=(), split=False):
    """lang is in the chosen engine's own code: a Tesseract pack name, a
    PaddleOCR language for backend "paddle", or the source language for "rapidocr". on_timeout is called when
    Tesseract timed out on the frame (only Tesseract has a per-frame timeout). With split (RapidOCR only) the result is the pair
    (left text, right text)."""
    img = cv2.imread(path)
    if img is None:  # an unreadable frame reads as no caption, not a crash
        return ("", "") if split else ""
    crop = _region_crop(_blank_zones(img, zones), region)
    fd, crop_path = tempfile.mkstemp(prefix="baihe_tmp_", suffix=".png")
    os.close(fd)
    try:
        cv2.imwrite(crop_path, crop)
        if split:
            left, right = ocr_module.extract_columns_rapidocr(crop_path, lang, crop.shape[1],
                                                              medium=_medium_reader_ready(lang))
            return left.strip(), right.strip()
        if backend == "paddle":
            return ocr_module.extract_text_paddle(crop_path, lang=lang).strip()
        if backend == "rapidocr":
            return ocr_module.extract_text_rapidocr(crop_path, lang, medium=_medium_reader_ready(lang)).strip()
        if backend in ocr_module.QWEN3_VL_REPOS:
            return ocr_module.extract_text_qwen3_vl(crop_path, backend, should_stop=should_stop).strip()
        return ocr_module.extract_text_tesseract(
            crop_path, lang=lang, tesseract_cmd=tesseract_cmd, on_timeout=on_timeout).strip()
    finally:
        os.unlink(crop_path)


# Video compression leaves a static picture within a few grey levels of itself, while any
# changed glyph stroke moves hundreds of pixels by far more, so the largest single-pixel
# difference separates "same picture" from "a character changed" where a mean would not.
_SAME_BAND_MAX_DIFF = 12


# A tall crop makes the reader overlook the small translation line under a caption; the bottom of
# the band is read again on its own and the lines it adds are kept.
_TALL_BAND = 0.4
_BOTTOM_STRIP = 0.25
# The strip's misread of a line the band already read (a character or two off) is not a new line.
_STRIP_DUPLICATE_RATIO = 0.5


def _has_both_scripts(lines) -> bool:
    """True when the read already holds a Latin line (the translation) and a non-Latin one."""
    latin = [sum(c.isascii() and c.isalpha() for c in line) >= 3 for line in lines]
    return any(latin) and not all(latin)


def _read_band(read, path, band) -> str:
    """read(path, region) over the band, plus its bottom strip when the band is tall."""
    text = read(path, band)
    # A frame with no caption has no small line to lose either; skipping it halves the cost of a tall band.
    if band[1] - band[0] <= _TALL_BAND or not text.strip():
        return text
    lines = [line for line in text.split("\n") if line.strip()]
    if _has_both_scripts(lines):
        return text
    known = [_normalize_for_compare(line) for line in lines]
    for line in read(path, (band[1] - _BOTTOM_STRIP, band[1])).split("\n"):
        norm = _normalize_for_compare(line)
        if norm and not any(difflib.SequenceMatcher(None, norm, other).ratio() >= _STRIP_DUPLICATE_RATIO
                            for other in known):
            lines.append(line.strip())
            known.append(norm)
    return "\n".join(lines)


# How far ahead of the frame loop a batch may look: a caption held on screen adds no reads, and each
# frame looked at keeps its grey picture in memory until the loop gets there.
_READ_AHEAD_FRAMES = 32


class _ReadAhead:
    """Reads the coming frames' caption crops together on the GPU. It only saves time: the frame
    loop still decides what is read and in what order, takes a crop's read from here when there
    is one, and reads it itself otherwise."""

    def __init__(self, frames, areas, zones, lang, cancel_check):
        self.frames, self.areas, self.zones = frames, areas, zones
        self.lang, self.cancel_check = lang, cancel_check
        self.next = 0
        self.grays: dict = {}  # frame index -> grey picture
        self.reads: dict = {}  # (path, region) -> (crop, the GPU's read or None)

    def fill(self, i: int, read_rows: list) -> None:
        """Before frame i, once the frames of the last batch are used up. read_rows holds, per
        area, the rows of the last frame the loop read, so unchanged bands are skipped here too."""
        from image_ocr import ocr_worker
        size = ocr_worker.read_ahead_size()
        if i < self.next or not size or not _medium_reader_ready(self.lang):
            return
        read_rows = list(read_rows)
        keys, crops = [], []
        self.next = i
        while self.next < min(len(self.frames), i + _READ_AHEAD_FRAMES) and len(crops) < size:
            if self.cancel_check:
                self.cancel_check()
            path = self.frames[self.next][1]
            img = cv2.imread(path)
            if img is not None:
                img = _blank_zones(img, self.zones)
            gray = None if img is None else cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
            for n, area in enumerate(self.areas):
                rows = _area_rows(gray, area)
                if _same_band(read_rows[n], rows):
                    continue
                read_rows[n] = rows
                if img is not None:
                    region = (area.top, area.bottom)
                    keys.append((path, region))
                    crops.append(_region_crop(img, region))
            self.grays[self.next] = gray
            self.next += 1
        for key, crop, result in zip(keys, crops, ocr_worker.read_many("medium", crops)):
            if result is not None:
                self.reads[key] = (crop, None if result is ocr_worker.FAULTED else result)


def _read_ahead_text(crop, result, lang, split):
    """_ocr_frame_region's RapidOCR read of a crop batched ahead. With no result (the GPU failed on
    it) it is read now with the same larger pair, as a single GPU read that failed is."""
    if split:
        left, right = ocr_module.extract_columns_rapidocr(crop, lang, crop.shape[1], medium=True, result=result)
        return left.strip(), right.strip()
    return ocr_module.extract_text_rapidocr(crop, lang, medium=True, result=result).strip()


def _region_reader(lang, backend, tesseract_cmd, on_timeout, zone_args, cancel_check, ahead=None):
    """read(path, region) for one frame with the run's engine settings."""
    # Only the vision model has a slow enough frame to need an early stop.
    extra = {"should_stop": _cancel_probe(cancel_check)} if backend in ocr_module.QWEN3_VL_REPOS else {}
    def read(frame, region, **split):
        if ahead is not None and (frame, region) in ahead.reads:
            crop, result = ahead.reads.pop((frame, region))
            return _read_ahead_text(crop, result, lang, split.get("split", False))
        return _ocr_frame_region(frame, region, lang, backend, tesseract_cmd=tesseract_cmd,
                                 on_timeout=on_timeout, **zone_args, **extra, **split)
    return read


def _read_area(read, path, area) -> list:
    """The area's text, or its left and right texts, read from one frame."""
    band = (area.top, area.bottom)
    if not area.split:
        return [_read_band(read, path, band)]
    pairs = {}

    def half(side):
        def read_half(frame, region):
            if region not in pairs:  # both halves share each pass
                pairs[region] = read(frame, region, split=True)
            return pairs[region][side]
        return read_half
    return [_read_band(half(side), path, band) for side in (0, 1)]


def _frame_gray(path: str, zones=()):
    img = cv2.imread(path)
    if img is None:
        return None
    return cv2.cvtColor(_blank_zones(img, zones), cv2.COLOR_BGR2GRAY)


def _area_rows(gray, area):
    if gray is None:
        return None
    h = gray.shape[0]
    return gray[int(area.top * h):int(area.bottom * h), :]


def _same_band(reference, band) -> bool:
    if reference is None or band is None or reference.shape != band.shape:
        return False
    return int(cv2.absdiff(reference, band).max()) <= _SAME_BAND_MAX_DIFF


def _normalize_for_compare(text: str) -> str:
    """OCR noise (stray punctuation, whitespace) shouldn't split one real
    caption into several -- consecutive frames are compared on this
    loosely-cleaned form, not the raw text."""
    return "".join(text.split())


# Two reads of one caption differ by a character when a frame is slightly blurred or compressed. Below
# this many characters one differing character is a different caption (a name, a number), so short
# text must match exactly.
_FUZZY_MIN_CHARS = 6
_FUZZY_SAME_RATIO = 0.85


def _same_caption(a: str, b: str) -> bool:
    """a and b are _normalize_for_compare forms."""
    if a == b:
        return True
    if min(len(a), len(b)) < _FUZZY_MIN_CHARS:
        return False
    matcher = difflib.SequenceMatcher(None, a, b, autojunk=False)
    return matcher.quick_ratio() >= _FUZZY_SAME_RATIO and matcher.ratio() >= _FUZZY_SAME_RATIO


# A card or prop that holds one text on screen for a while (a game's prompt) is seen in too few of
# the frames sampled across the whole video to count as an overlay, yet it joins every caption read
# while it is up. Its tell is that the lines beside it keep changing underneath it.
_HELD_MIN_SECONDS = 8.0
_HELD_MIN_OTHER_TEXTS = 3
_HELD_MIN_CHARS = 8
# Looser than _FUZZY_SAME_RATIO: the same small lettering is misread differently in every frame.
_HELD_SAME_RATIO = 0.6
_HELD_MAX_MISSED_FRAMES = 2


def _similar_line(a: str, b: str) -> bool:
    if a == b:
        return True
    if min(len(a), len(b)) < _HELD_MIN_CHARS:
        return False
    matcher = difflib.SequenceMatcher(None, a, b, autojunk=False)
    return matcher.quick_ratio() >= _HELD_SAME_RATIO and matcher.ratio() >= _HELD_SAME_RATIO


def drop_held_lines(timed_texts, interval_sec: float):
    """timed_texts: [(timestamp, text), ...] of one caption area. The same text, held in place for
    _HELD_MIN_SECONDS or more while at least _HELD_MIN_OTHER_TEXTS different other lines come and go
    beside it, is not a caption: it is left out of every frame it is in. A caption that is simply
    held for long keeps its place, because nothing else changes next to it."""
    rows = [(ts, [ln for ln in (text or "").split("\n") if _normalize_for_compare(ln)]) for ts, text in timed_texts]
    norms = [[_normalize_for_compare(ln) for ln in lines] for _ts, lines in rows]
    drop, visited = set(), set()
    for start, frame in enumerate(norms):
        for pos, ref in enumerate(frame):
            if len(ref) < _HELD_MIN_CHARS or (start, pos) in visited:
                continue
            members, missed, last = {start: pos}, 0, start
            for k in range(start + 1, len(norms)):
                hit = next((i for i, n in enumerate(norms[k]) if _similar_line(ref, n)), None)
                if hit is None:
                    missed += 1
                    if missed > _HELD_MAX_MISSED_FRAMES:
                        break
                    continue
                members[k], missed, last = hit, 0, k
            # Each frame starts a scan only once, or a long-held line would be rescanned from every frame.
            visited.update(members.items())
            if rows[last][0] - rows[start][0] + interval_sec < _HELD_MIN_SECONDS:
                continue
            others = []
            for k, i in members.items():
                for j, n in enumerate(norms[k]):
                    if j != i and len(n) >= 2 and not any(_same_caption(n, o) for o in others):
                        others.append(n)
            if len(others) >= _HELD_MIN_OTHER_TEXTS:
                drop.update(members.items())
    return [(ts, "\n".join(ln for i, ln in enumerate(lines) if (k, i) not in drop))
            for k, (ts, lines) in enumerate(rows)]


# A caption this long that shows for a single sample is a real short caption, not a misread blip.
_SOLO_MIN_CHARS = 8
# Differing samples between two reads of one caption that are taken for flicker; more is another caption.
_MAX_ABSORBED_SAMPLES = 2
_SUBSET_MIN_CHARS = 4


def _line_subset(a: str, b: str) -> bool:
    """True when every line of the read with fewer lines is a line of the other: the same caption read
    with one of its lines (the translation under the original, say) missing."""
    a_lines = [n for n in (_normalize_for_compare(line) for line in a.split("\n")) if n]
    b_lines = [n for n in (_normalize_for_compare(line) for line in b.split("\n")) if n]
    short, long_ = sorted((a_lines, b_lines), key=len)
    if not short or len(short) == len(long_) or sum(map(len, short)) < _SUBSET_MIN_CHARS:
        return False
    return all(any(_same_caption(line, other) for other in long_) for line in short)


def _same_read(text: str, norm: str, ref_text: str, ref_norm: str) -> bool:
    if not norm or not ref_norm:
        return norm == ref_norm
    return _same_caption(norm, ref_norm) or _line_subset(text, ref_text)


def _best_read(votes) -> str:
    """The read most samples back, counting a read that lacks a line of another as a vote for the
    fuller one, so the caption keeps both its lines."""
    def support(read):
        return sum(n for other, n in votes.items() if other == read or _line_subset(other, read))
    return max(votes, key=lambda read: (support(read), len(read)))


def cue_span(first_ts: float, last_ts: float, interval_sec: float) -> tuple:
    """(start, end) of a caption first sampled at first_ts and last at last_ts. It appeared somewhere in
    the interval before first_ts and left somewhere in the one after last_ts, so each end is put half an
    interval out: right on average, where first_ts itself would always be late."""
    return max(0.0, first_ts - interval_sec / 2), last_ts + interval_sec / 2


def dedupe_into_cues(timed_texts, interval_sec: float, min_chars: int = 1,
                      min_consecutive: int = 1):
    """
    timed_texts: [(timestamp, text), ...] in order, one OCR result per
    sampled frame. Collapses a run of consecutive frames showing the same
    (normalized) text into a single cue spanning from the first frame that
    showed it to the last (widened by cue_span) -- otherwise a caption on screen for 10 sampled
    frames would emit 10 near-identical subtitle lines instead of one.
    Blank/whitespace-only OCR results end the current cue without starting
    a new one (there's no caption on screen at that frame).

    min_consecutive: how many samples in a row must show the same new text
    before it's accepted as a real caption change, rather than one-frame
    OCR jitter (a single misread character) or a transition-frame flicker
    (a fade in/out) splitting one real caption into extra short adjacent
    cues -- confirmed by direct testing to happen on an otherwise-static
    caption. A frame that doesn't repeat is simply absorbed into whichever
    cue it interrupted rather than starting or ending one; the cue's own
    start time still comes from the first frame the settled text appeared on, not
    the confirmation frame, so this doesn't add latency to real captions.
    The default of 1 accepts every change immediately (the old behavior);
    extract_hardsub_subtitles calls this with a higher value. A blank
    result always ends the current cue right away regardless of this
    setting -- there's no ambiguity to wait out when the caption's just
    gone. Trade-off: a caption sampled only once (shorter than
    min_consecutive * interval_sec, including one cut off by the stream
    ending) is indistinguishable from a blip and gets dropped too.
    """
    cues = []
    confirmed_text = None
    confirmed_start = None
    confirmed_end = None
    confirmed_norm = ""
    votes = collections.Counter()
    pending_text = None
    pending_start = None
    pending_count = 0

    def flush():
        if confirmed_text and len(_normalize_for_compare(confirmed_text)) >= min_chars:
            if confirmed_start is None or confirmed_end is None:
                raise ValueError("a confirmed caption always has a start and an end time")
            # The read most samples agreed on, not the first one: a blurred first frame misreads
            # a character that the later frames of the same caption read correctly.
            start, end = cue_span(confirmed_start, confirmed_end, interval_sec)
            cues.append({"start": start, "end": end, "text": _best_read(votes) if votes else confirmed_text})

    pending_last = None
    pending_votes = collections.Counter()
    for ts, text in timed_texts:
        text = (text or "").strip()
        norm = _normalize_for_compare(text)
        pending_norm = _normalize_for_compare(pending_text or "")
        if (pending_text is not None and len(pending_norm) >= _SOLO_MIN_CHARS
                and not _same_read(text, norm, pending_text, pending_norm)):
            flush()
            start, end = cue_span(pending_start or 0.0, pending_last or 0.0, interval_sec)
            cues.append({"start": start, "end": end, "text": _best_read(pending_votes)})
            confirmed_text, confirmed_norm, votes = None, "", collections.Counter()
            pending_text, pending_count = None, 0
        if _same_read(text, norm, confirmed_text or "", confirmed_norm):
            if norm and ts - confirmed_end > _MAX_ABSORBED_SAMPLES * interval_sec:
                # The caption was gone for several samples and came back: a new cue, not one long hold.
                flush()
                confirmed_start, votes = ts, collections.Counter()
            confirmed_end = ts
            if norm:
                votes[text] += 1
            pending_text, pending_count = None, 0
            continue

        if pending_text is not None and _same_read(text, norm, pending_text, pending_norm):
            pending_count += 1
            pending_last = ts
            pending_votes[text] += 1
        else:
            pending_text, pending_start, pending_count, pending_last = text, ts, 1, ts
            pending_votes = collections.Counter({text: 1})

        if norm == "" or pending_count >= min_consecutive:
            flush()
            confirmed_text, confirmed_start, confirmed_end = pending_text, pending_start, ts
            confirmed_norm = _normalize_for_compare(confirmed_text or "")
            votes = pending_votes if confirmed_text else collections.Counter()
            pending_text, pending_count = None, 0
    flush()
    return cues


def _to_title_script(text: str, language: str, chinese_script: str) -> str:
    """PaddleOCR's Chinese model reads Traditional glyphs off the picture
    whatever the title's script, so Simplified titles convert here, as the
    Whisper path's prompt does for speech. Without OpenCC (an optional
    package) the text is left as read."""
    if language != "zh" or chinese_script != "simplified" or not text:
        return text
    try:
        return segment.opencc_t2s().convert(text)
    except ImportError:
        return text


def _frames_and_areas(video_path, frame_dir, sample_interval, picture_track, job_id, find_zones=False, info=None,
                     language="zh"):
    """The sampled frames, the areas of the frame to read, the zones not to read and the overlay texts."""
    if picture_track is not None:
        frames = extract_picture_subtitle_frames(
            video_path, picture_track["index"], frame_dir, sample_interval,
            picture_track["size"], picture_track["duration"], job_id=job_id)
        return frames, [Area(0.0, 1.0)], [], []
    frames = extract_frames(video_path, frame_dir, interval_sec=sample_interval, job_id=job_id)
    zones, areas, overlays = [], None, []
    if frames and find_zones:
        try:
            zones, areas, overlays = _detect_zones(frames, language)
        except Exception:
            zones, areas, overlays = [], None, []  # zone finding is an aid; a failure there must not fail the run
    if not areas and frames:
        band_kwargs: dict = {"zones": zones} if zones else {}
        # fallback: bottom quarter, the common default
        areas = [Area(*(detect_caption_band([p for _, p in frames], **band_kwargs) or (0.75, 1.0)))]
    if info is not None and zones:
        info["no_touch_zones"] = len(zones)
    return frames, areas, zones, overlays


def _timed_texts(frames, areas, zones, backend, reader, clean, timeouts, info, progress_cb, cancel_check,
                 ahead=None):
    """Reads every frame's areas. Returns per area a list of [(timestamp, text), ...], two lists for a
    split area: one per caption."""
    timed: list = [[[] for _ in range(1 + area.split)] for area in areas]
    # Per area, the rows of the last frame actually read, not the previous one: comparing frame to
    # frame would let a slow fade drift away from what was read, one small step at a time.
    unread: list = [(None, [""] * len(tracks)) for tracks in timed]
    last_read = list(unread)
    for i, (ts, path) in enumerate(frames):
        if cancel_check:
            cancel_check()
        if ahead is not None:
            ahead.fill(i, [rows for rows, _texts in last_read])
        gray = (ahead.grays.pop(i) if ahead is not None and i in ahead.grays
                else _frame_gray(path, zones))
        for n, area in enumerate(areas):
            rows = _area_rows(gray, area)
            read_rows, texts = last_read[n]
            if not _same_band(read_rows, rows):
                timeouts_before = timeouts[0]
                try:
                    texts = _read_area(reader(backend), path, area)
                except Exception as exc:
                    if backend not in ocr_module.QWEN3_VL_REPOS:
                        raise
                    # A model that is missing, doesn't fit the GPU or fails once is not retried per
                    # frame; the rest of the run is read by RapidOCR and the job says so.
                    reason = redact_secrets(str(exc))[:200]
                    backend = "rapidocr"
                    if info is not None:
                        info.update(backend=backend, note=QWEN3_VL_FALLBACK_NOTE.format(reason=reason))
                    texts = _read_area(reader(backend), path, area)
                if cancel_check:
                    cancel_check()  # a frame stopped early by Cancel is partial text, never kept
                texts = [clean(text) for text in texts]
                # A frame Tesseract timed out on read as blank by accident, so its twin is read again.
                last_read[n] = unread[n] if timeouts[0] > timeouts_before else (rows, texts)
            for track, text in zip(timed[n], texts):
                track.append((ts, text))
        if progress_cb:
            progress_cb((i + 1) / len(frames))
    return timed


def _engine_lang(backend: str, language: str, chinese_script: str) -> str:
    """The language in the chosen engine's own code."""
    if backend == "paddle":
        return _HARDSUB_PADDLE_LANG.get(language, "ch")
    if backend == "rapidocr" or backend in ocr_module.QWEN3_VL_REPOS:
        return language
    return ocr_module.resolve_tesseract_lang(language, chinese_script)


def _claude_cues(claude_reader, video_path, language, chinese_script, sample_interval, job_id, tmp_dir,
                 cancel_check, progress_cb, info) -> list:
    with storage.job_workdir(job_id, dir=tmp_dir) as frame_dir:
        frames = extract_frames(video_path, frame_dir, interval_sec=sample_interval, job_id=job_id)
        cues = claude_reader(frames, language, sample_interval, cancel_check=cancel_check,
                             progress_cb=progress_cb, info=info) if frames else []
    return [{**cue, "text": _to_title_script(cue["text"], language, chinese_script)} for cue in cues]


def extract_hardsub_subtitles(video_path: str, language: str = "zh",
                               sample_interval: float = ocr_module.DEFAULT_HARDSUB_INTERVAL_SEC,
                               ocr_backend: str = "tesseract",
                               chinese_script: str = "simplified",
                               progress_cb=None, tmp_dir=None, tesseract_cmd: str | None = None,
                               min_consecutive_samples: int = 2, job_id: str | None = None,
                               cancel_check=None, info: dict | None = None,
                               picture_track: dict | None = None, claude_reader=None):
    """
    Full pipeline: sample frames, auto-detect the caption areas, OCR each
    sampled frame in them, collapse each area's results into timed cues
    (cues of different areas may overlap in time).
    Returns the same [{"start", "end", "text"}, ...] shape that
    whisper_transcribe.transcribe_for_timing() returns, so it drops straight into the
    existing Lines/alignment/translate pipeline as if it were a
    transcript -- the rest of the app doesn't need to know the timing
    came from OCR instead of speech recognition.

    min_consecutive_samples defaults to 2, not dedupe_into_cues' own
    default of 1 -- see that function's docstring for what this trades
    off (a caption sampled only once reads as noise and gets dropped);
    2 is a reasonable default for the real failure this fixes (one-frame
    misreads/transition flicker splitting a real caption into extra
    cues), but pass 1 to disable the filter entirely if a source is
    dropping genuinely short captions because of it.

    picture_track ({"index", "size": (w, h), "duration"}) reads a picture subtitle track of the
    file instead of the picture itself: the caption can be anywhere on an otherwise black frame,
    so the whole frame is read and no caption band is searched for.

    ocr_backend is "tesseract", "paddle", "rapidocr" or "auto" (see resolve_backend), or "claude",
    which needs claude_reader (services.hardsub_claude_read_service) and reads whole frames: no caption
    band, zones or overlay filter. info then also gets "model", "stopped" and "frames_sent".
    info, when given, is filled with {"backend": the engine that ran,
    "note": a fallback note or None, "dropped_frames": how many sampled
    frames Tesseract timed out on and so read as blank} for the caller to
    record and show.
    """
    ocr_backend, note = resolve_backend(ocr_backend, language)
    if info is not None:
        info.update(backend=ocr_backend, note=note, dropped_frames=0)
    if ocr_backend == ocr_module.CLAUDE_READ_BACKEND:
        if claude_reader is None:
            raise ValueError("a Claude read needs its reader")
        return _claude_cues(claude_reader, video_path, language, chinese_script, sample_interval, job_id,
                            tmp_dir, cancel_check, progress_cb, info)
    lang = _engine_lang(ocr_backend, language, chinese_script)
    with storage.job_workdir(job_id, dir=tmp_dir) as frame_dir:
        frames, areas, zones, overlays = _frames_and_areas(
            video_path, frame_dir, sample_interval, picture_track, job_id,
            find_zones=ocr_backend == "rapidocr", info=info, language=language)
        if not frames:
            return []
        timeouts = [0]

        def _frame_dropped():
            timeouts[0] += 1
            if info is not None:
                info["dropped_frames"] += 1

        # Korean has its own recognizer and stays one read at a time.
        ahead = (_ReadAhead(frames, areas, zones, lang, cancel_check)
                 if ocr_backend == "rapidocr" and lang != "ko" else None)

        def reader(backend):
            return _region_reader(lang, backend, tesseract_cmd, _frame_dropped,
                                  {"zones": zones} if zones else {}, cancel_check, ahead)

        def clean(text):
            return _to_title_script(_drop_overlay_lines(text, overlays), language, chinese_script)

        timed_texts = _timed_texts(frames, areas, zones, ocr_backend, reader, clean, timeouts,
                                   info, progress_cb, cancel_check, ahead)

    cues = [cue for tracks in timed_texts for track in tracks
            for cue in dedupe_into_cues(drop_held_lines(track, sample_interval), sample_interval,
                                        min_consecutive=min_consecutive_samples)]
    return sorted(cues, key=lambda cue: cue["start"])
