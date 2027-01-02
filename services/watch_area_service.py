"""services/watch_area_service.py -- reads one dragged box of a title's own video frame and answers its English; nothing is saved."""

import contextlib
import os
import tempfile

from lib import proc
from lib.errors import DependencyUnavailableError, InvalidInputError
from services import extension_bridge_service, media_playback_service, media_upload_service, page_server

FRAME_TIMEOUT_SECONDS = 30
# Too thin a box reads nothing, and the reader refuses a picture this small anyway.
MIN_BOX_FRACTION = 0.02
# Card and chat text is small; the reader does better from a picture at least this wide.
MIN_READ_WIDTH = 640
MAX_READ_WIDTH = 2400


def _box(raw) -> tuple:
    try:
        x, y, w, h = (float(raw[k]) for k in ("x", "y", "w", "h"))
    except (KeyError, TypeError, ValueError):
        raise InvalidInputError("The box needs x, y, w and h as fractions of the picture.") from None
    if not all(0.0 <= v <= 1.0 for v in (x, y, w, h)) or w < MIN_BOX_FRACTION or h < MIN_BOX_FRACTION:
        raise InvalidInputError("That box is too small or outside the picture.")
    return x, y, min(w, 1.0 - x), min(h, 1.0 - y)


def _frame(video: str, at: float, out_path: str) -> None:
    import video_export
    cmd = ["ffmpeg", "-y", *video_export.local_input(), "-ss", f"{at:.3f}", "-i", video,
           "-frames:v", "1", out_path]
    try:
        run = proc.run_captured(cmd, timeout=FRAME_TIMEOUT_SECONDS)
    except OSError as exc:
        if media_upload_service.ffmpeg_missing(exc, cmd):
            raise DependencyUnavailableError(media_upload_service.FFMPEG_MISSING) from None
        raise
    if run.returncode != 0 or not os.path.isfile(out_path) or not os.path.getsize(out_path):
        raise InvalidInputError("Couldn't take a picture from this video at that time.")


def cropped_read_picture(drama_id: int, at: float, box: tuple) -> tuple:
    """(PNG bytes of the box at the video's own size, scaled up when small, the crop's origin and
    scale as (left, top, scale, frame_w, frame_h)). The frame is cut from the file rather than a
    screenshot, so a protected or embedded player never matters and the text is at full quality."""
    from PIL import Image
    import io
    video, _ = media_playback_service.resolve_media(drama_id, "video")
    fd, frame = tempfile.mkstemp(prefix="baihe_area_", suffix=".png")
    os.close(fd)
    try:
        _frame(video, at, frame)
        with Image.open(frame) as im:
            picture = im.convert("RGB")
    finally:
        with contextlib.suppress(OSError):
            os.remove(frame)
    fw, fh = picture.size
    x, y, w, h = _box_pixels(box, fw, fh)
    crop = picture.crop((x, y, x + w, y + h))
    scale = 1.0
    if crop.width < MIN_READ_WIDTH:
        scale = MIN_READ_WIDTH / crop.width
    elif crop.width > MAX_READ_WIDTH:
        scale = MAX_READ_WIDTH / crop.width
    if scale != 1.0:
        crop = crop.resize((max(1, round(crop.width * scale)), max(1, round(crop.height * scale))), Image.LANCZOS)
    out = io.BytesIO()
    crop.save(out, "PNG")
    return out.getvalue(), (x, y, scale, fw, fh)


def _box_pixels(box: tuple, fw: int, fh: int) -> tuple:
    x, y, w, h = box
    px, py = int(x * fw), int(y * fh)
    return px, py, max(8, min(fw - px, int(w * fw))), max(8, min(fh - py, int(h * fh)))


def translate_area(drama_id: int, at: float, raw_box, principal=None, source_language: str = "") -> dict:
    """English for the text inside `raw_box` (fractions of the frame) at `at` seconds. The answer
    lists each piece of text as fractions of the whole frame, so the page places it over the video
    or beside the box; it is a Quick read with nothing kept, like the phone's screen read."""
    import base64
    if not isinstance(at, (int, float)) or at < 0:
        raise InvalidInputError("The time must be a number of seconds from the start.")
    box = _box(raw_box)
    data, (left, top, scale, fw, fh) = cropped_read_picture(drama_id, float(at), box)
    # `store` false is a Quick read; `screen` also drops its run record and cache entry where the app knows it.
    payload = {"screen": True, "store": False, "source_language": source_language}
    image = {"key": "area", "data": base64.b64encode(data).decode("ascii"), "content_type": "image/png"}
    try:
        extension_bridge_service.validate_image_batch(True, [image])
        answer = extension_bridge_service.run_images(payload, [image], principal=principal)
    except page_server.EndpointError as exc:
        raise InvalidInputError(str(exc)) from None
    pages = answer.get("pages") or []
    page = pages[0] if pages else {}
    regions = []
    for r in sorted(page.get("regions") or [], key=lambda r: r.get("reading_order", 0)):
        text = str(r.get("translated_text") or "").strip()
        if not text or r.get("left_alone") or r.get("untranslated"):
            continue
        regions.append({
            "english": text,
            "x": (left + r.get("x", 0) / scale) / fw, "y": (top + r.get("y", 0) / scale) / fh,
            "w": (r.get("w", 0) / scale) / fw, "h": (r.get("h", 0) / scale) / fh})
    return {"regions": regions, "read": bool(page), **({"stopped": answer["stopped"]} if answer.get("stopped") else {})}


# Two reads of one caption that differ by a misread character are the same caption, so they cost no translation.
SAME_TEXT_RATIO = 0.85
MIN_LINE_CONFIDENCE = 0.5
_FOLLOW_LANGUAGES = ("zh", "ja", "ko")


def _same_text(a: str, b: str) -> bool:
    import difflib
    a, b = "".join(a.split()), "".join(b.split())
    return a == b or (bool(a) and bool(b) and difflib.SequenceMatcher(None, a, b).ratio() >= SAME_TEXT_RATIO)


def follow_area(drama_id: int, at: float, raw_box, last_text: str = "", principal=None, source_language: str = "") -> dict:
    """One step of "keep translating" a box of burned-in text: the box is read with the caption reader only, and the
    translator is called only when the text is not the text the caller already has, so a held caption costs nothing.
    The answer is {changed: false} or {changed: true, text, english}."""
    import db
    import numpy as np
    from PIL import Image
    import io
    from image_ocr import ocr
    if not isinstance(at, (int, float)) or at < 0:
        raise InvalidInputError("The time must be a number of seconds from the start.")
    language = source_language if source_language in _FOLLOW_LANGUAGES else (
        (db.get_drama(drama_id) or {}).get("source_language") or "zh")
    language = language if language in _FOLLOW_LANGUAGES else "zh"
    data, _ = cropped_read_picture(drama_id, float(at), _box(raw_box))
    rgb = np.array(Image.open(io.BytesIO(data)).convert("RGB"))
    found = ocr.rapidocr_lines(rgb[:, :, ::-1].copy(), language)
    lines = [text for text, conf, (_x, y, _w, _h) in sorted(found, key=lambda t: t[2][1]) if conf >= MIN_LINE_CONFIDENCE and text.strip()]
    text = "\n".join(lines)
    if _same_text(text, last_text or ""):
        return {"changed": False}
    if not text:
        return {"changed": True, "text": "", "english": ""}
    try:
        answer = extension_bridge_service.run_text({"text": text, "source_language": language, "store": False}, principal=principal)
    except page_server.EndpointError as exc:
        raise InvalidInputError(str(exc)) from None
    return {"changed": True, "text": text, "english": str(answer.get("translated_text") or "").strip()}
