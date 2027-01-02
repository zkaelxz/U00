"""Quick read: reads a pair of tall pages as two parts cut at a gutter near their seam, then puts the redraws back at the original seam so each page keeps its own size."""

import base64
import io

from comic import page_capture_checks


def unit_ends(decoded: list, index: int) -> int:
    """How many pictures starting at `index` are one unit of work: 2 for the upper and lower
    half of a pair marked by the stitcher, else 1."""
    image = decoded[index]
    nxt = decoded[index + 1] if index + 1 < len(decoded) else None
    if (image.get("pair_role") == "upper" and nxt is not None and nxt.get("pair_role") == "lower"
            and nxt.get("pair_cut") == image.get("pair_cut")):
        return 2
    return 1


def _alone(image: dict) -> dict:
    return {k: v for k, v in image.items() if k not in ("pair_role", "pair_cut")}


def _part(image: dict, content: bytes) -> dict:
    """A part to read, without its page's address: a part's answer saved under the page's address would
    be served as the whole page on the next visit, whenever the joined page is not saved over it."""
    return {k: v for k, v in _alone(image).items() if k not in ("fetch_url", "fetch_origin", "fetch_cookie")} | {
        "content": content, "content_type": "image/png"}


def _parts(upper: dict, lower: dict) -> tuple:
    """The two pictures stacked and cut again at the pair's gutter row, as PNG bytes, and the lower
    picture's height in the stack (it is scaled to the upper's width)."""
    from PIL import Image
    cut = upper["pair_cut"]
    with Image.open(io.BytesIO(upper["content"])) as top, Image.open(io.BytesIO(lower["content"])) as bottom:
        top, bottom = top.convert("RGB"), bottom.convert("RGB")
        if bottom.width != top.width:   # sites cut a strip into pictures a pixel or two apart in width
            bottom = bottom.resize((top.width, max(1, round(bottom.height * top.width / bottom.width))))
        stack = Image.new("RGB", (top.width, top.height + bottom.height), (255, 255, 255))
        stack.paste(top, (0, 0))
        stack.paste(bottom, (0, top.height))
        out = []
        for box in ((0, 0, stack.width, cut), (0, cut, stack.width, stack.height)):
            buffer = io.BytesIO()
            stack.crop(box).save(buffer, "PNG", compress_level=1)
            out.append(buffer.getvalue())
    return out[0], out[1], bottom.height


def _picture(result: dict):
    from PIL import Image
    url = result.get("typeset_image") or ""
    if not url.startswith("data:image/"):
        return None
    return Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))).convert("RGB")


def _clip(region: dict, top: int, bottom: int):
    """`region` moved so row `top` is 0, cut to rows [top, bottom); None when none of it lies there."""
    first, last = max(region["y"], top), min(region["y"] + region["h"], bottom)
    if last <= first:
        return None
    return {**region, "y": first - top, "h": last - first}


def rejoin(first: dict, second: dict, upper_height: int, lower_height: int, cut: int, max_width=None):
    """(upper page, lower page) from the two parts' answers: the redraws stacked, then cut at the
    pair's own seam. None when either part came back without a picture the size it should be."""
    from PIL import Image
    top, bottom = (_picture(first), _picture(second)) if first.get("typeset") and second.get("typeset") else (None, None)
    if top is None or bottom is None or top.width != bottom.width:
        return None
    scale = top.width / first["width"]
    if abs(top.height - round(cut * scale)) > 1 or abs(bottom.height - round((upper_height + lower_height - cut) * scale)) > 1:
        return None
    stack = Image.new("RGB", (top.width, top.height + bottom.height))
    stack.paste(top, (0, 0))
    stack.paste(bottom, (0, top.height))
    seam = round(upper_height * scale)
    before = list(first.get("regions") or [])
    regions = before + [{**r, "y": r["y"] + cut, "reading_order": r.get("reading_order", 0) + len(before)}
                        for r in second.get("regions") or []]
    # A warning of either part belongs to the pair: its regions may now sit on either page.
    notes = list(first.get("notes") or []) + list(second.get("notes") or [])
    untranslated = (first.get("untranslated_lines") or 0) + (second.get("untranslated_lines") or 0)
    pages = []
    for source, box, rows in ((first, (0, 0, stack.width, seam), (0, upper_height)),
                              (second, (0, seam, stack.width, stack.height), (upper_height, upper_height + lower_height))):
        buffer = io.BytesIO()
        stack.crop(box).save(buffer, "PNG", compress_level=1)
        picture = page_capture_checks.jpeg_data_url(io.BytesIO(buffer.getvalue()), max_width)
        if not picture:
            return None
        page = {k: v for k, v in source.items() if k not in ("merged_keys",)}
        page.update(typeset=True, typeset_image=picture, width=first["width"], height=rows[1] - rows[0], notes=notes, untranslated_lines=untranslated,
                    regions=[c for c in (_clip(r, *rows) for r in regions) if c is not None], pair_half=True)
        pages.append(page)
    return pages[0], pages[1]


def read_pair(upper: dict, lower: dict, job: dict, turns: tuple, translate, lookup, remember, first_done=lambda: None,
              allowed: bool = True):
    """[(outcome, value), (outcome, value)] for the two pages of a pair, in order. `translate(image,
    turn)` reads one picture; `lookup(image)` is its saved answer or None; `remember(image, result)`
    saves a page's answer; `allowed` is False for a pair that must be read alone (a cover, or no redraw wanted);
    `first_done()` runs once the upper part has been read, so the next part's
    turn does not wait on it. A page already read alone (a saved answer that is not half of a pair)
    keeps the pair apart, so one bubble is never half in each version; a half that stopped, or a
    part that failed or came back unsized, leaves both pages to be read alone as before."""
    saved = (lookup(upper), lookup(lower))
    halves = [s is not None and bool(s.get("pair_half")) for s in saved]
    # A redo reads again whatever was saved. A saved half of a pair with its partner missing or read
    # alone brings the pair back together, so no bubble is half in each version.
    if allowed and (job.get("redo") or all(s is None for s in saved) or (any(halves) and not all(halves))):
        try:
            first_part, second_part, lower_height = _parts(upper, lower)
            heights = [page_capture_checks.image_size(upper["content"])[1], lower_height]
        except Exception:
            first_part = None
        if first_part is not None:
            one = translate(_part(upper, first_part), turns[0])
            first_done()
            if one[0] != "page":
                return _alone_pair(upper, lower, turns, translate, one)
            two = translate(_part(lower, second_part), turns[1])
            if two[0] != "page":
                return _alone_pair(upper, lower, turns, translate, one, two)
            joined = None
            try:
                joined = rejoin(one[1], two[1], heights[0], heights[1], upper["pair_cut"], job.get("typeset_max_width"))
            except Exception:
                joined = None
            if joined is not None:
                for image, page in zip((upper, lower), joined):
                    page["key"], page["url"] = image["key"], image["url"]
                    remember(image, page)
                return [("page", joined[0]), ("page", joined[1])]
    return _alone_pair(upper, lower, turns, translate)


def _alone_pair(upper, lower, turns, translate, *earlier):
    """Both pages read alone, the way a page that is not part of a pair is. A run that was stopped or
    hit a fatal error says so for both without reading on."""
    for outcome in earlier:
        if outcome[0] in ("stopped", "fatal"):
            # The fatal entry names the page it came from; the other page is only stopped.
            return [outcome, ("stopped", None)] if earlier.index(outcome) == 0 else [("stopped", None), outcome]
    return [translate(_alone(upper), turns[0]), translate(_alone(lower), turns[1])]
