"""Times a Quick read's read step (detect + text reader, no translation, no paid call) on a folder of pages and saves what it read."""

import argparse
import glob
import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Steps of scanlate.detect_and_ocr_page whose seconds are added up per page, to name the slow one.
_TIMED = ("_detected_boxes", "_layout_addon_boxes", "merge_fragment_boxes", "split_joined_balloons", "analyze_page_regions",
          "_ocr_scored", "_hangul_fallback_read", "_keep_watermark_reading", "_guess_style", "_art_caption_regions",
          "_with_small_sound_words", "_leave_credits_and_titles", "_post_classify_flags")
_totals: dict = {}


def _timed(module, name: str) -> None:
    original = getattr(module, name, None)
    if original is None:
        return

    def wrapper(*args, **kwargs):
        started = time.monotonic()
        try:
            return original(*args, **kwargs)
        finally:
            entry = _totals.setdefault(name, [0, 0.0])
            entry[0] += 1
            entry[1] += time.monotonic() - started
    setattr(module, name, wrapper)


def _pictures(folder: str, stitch: bool) -> list:
    files = sorted(glob.glob(os.path.join(folder, "*.jpg")) + glob.glob(os.path.join(folder, "*.png")))
    if not stitch:
        return [(os.path.basename(f), open(f, "rb").read()) for f in files]
    # Four pages a request, joined as the phone's Quick read does for Korean.
    from services import page_server, quick_read_stitch
    pictures = []
    for i in range(0, len(files), 4):
        decoded = [{"key": os.path.basename(f), "url": "", "content_type": "image/jpeg", "content": open(f, "rb").read()}
                   for f in files[i:i + 4]]
        for image in quick_read_stitch.stitch(decoded, page_server.MAX_IMAGE_BYTES, dark_seams=True):
            pictures.append((image["key"], image["content"]))
    return pictures


def run(args) -> int:
    import memory_headroom
    ram = memory_headroom.read_memory_mb("ram")
    if ram is not None and ram[1] < args.min_free_gb * 1024:
        print(f"Stopping: less than {args.min_free_gb} GB of RAM is free.")
        return 2
    from image_ocr import ocr_worker
    from scanlate import scanlate
    from services import page_server
    if args.arm == "base":
        # The read as it was before the small-sound-word pass stopped asking the other recognizer.
        original = scanlate._hangul_fallback_read
        scanlate._hangul_fallback_read = lambda text, box, lang, kwargs, other_script=True: original(text, box, lang, kwargs, True)
    for name in _TIMED:
        _timed(scanlate, name)
    config = page_server.get_translation_config()
    lang = args.lang
    ocr_backend, _interim = page_server._reader_for_page(config.get("ocr_backend") or None, lang)
    pictures = _pictures(args.pages, args.stitch)[:args.limit or None]
    rows = []
    for index, (name, content) in enumerate(pictures):
        ext = ".png" if content[:4] == b"\x89PNG" else ".jpg"
        fd, path = tempfile.mkstemp(suffix=ext, prefix="baihe_bench_")
        with os.fdopen(fd, "wb") as fh:
            fh.write(content)
        _totals.clear()
        started = time.monotonic()
        try:
            bubbles, notes = page_server._detect_and_ocr_page(
                path, lang, detect_backend=page_server._detect_backend(config, lang),
                hf_token=config.get("hf_token") or None, ocr_backend=ocr_backend,
                art_captions=page_server._reads_art_captions(lang, ocr_backend),
                art_captions_max_regions=page_server._ART_CAPTION_MAX_REGIONS,
                art_caption_stamps=False, small_sound_words=True,
                tesseract_cmd=config.get("tesseract_cmd") or None, page_id=None,
                right_to_left=None, name_memory=None)
        finally:
            os.unlink(path)
        seconds = round(time.monotonic() - started, 2)
        rows.append({"picture": name, "index": index, "seconds": seconds,
                     "steps": {k: [v[0], round(v[1], 2)] for k, v in _totals.items()},
                     "regions": [[b["x"], b["y"], b["w"], b["h"], b.get("kind"), b.get("source_text")] for b in bubbles]})
        print(f"{index + 1}/{len(pictures)} {name}: {seconds} s, {len(bubbles)} regions", flush=True)
    ocr_worker.stop()
    steady = [r["seconds"] for r in rows[2:]] or [r["seconds"] for r in rows]
    summary = {"arm": args.arm, "pictures": len(rows), "first_two_seconds": [r["seconds"] for r in rows[:2]],
               "steady_mean_seconds": round(sum(steady) / len(steady), 2) if steady else None}
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump({"summary": summary, "rows": rows}, fh, ensure_ascii=False)
    print(json.dumps(summary))
    return 0


def compare(base_file: str, new_file: str) -> int:
    base, new = (json.load(open(f, encoding="utf-8")) for f in (base_file, new_file))
    same = [a["regions"] == b["regions"] for a, b in zip(base["rows"], new["rows"])]
    steady = slice(2, None)
    mean = lambda d: sum(r["seconds"] for r in d["rows"][steady]) / max(1, len(d["rows"][steady]))  # noqa: E731
    print(f"pictures: {len(same)}, with the same regions and text: {sum(same)}")
    for i, ok in enumerate(same):
        if not ok:
            print("  differs:", base["rows"][i]["picture"])
    a, b = mean(base), mean(new)
    print(f"steady mean seconds: base {a:.2f}, new {b:.2f}, {100 * (a - b) / a:.1f}% less")
    for name in sorted({k for r in base["rows"] for k in r["steps"]}):
        total = lambda d: sum(r["steps"].get(name, [0, 0])[1] for r in d["rows"][steady])  # noqa: E731
        count = lambda d: sum(r["steps"].get(name, [0, 0])[0] for r in d["rows"][steady])  # noqa: E731
        print(f"  {name}: base {count(base)} calls {total(base):.1f} s, new {count(new)} calls {total(new):.1f} s")
    return 0 if all(same) else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--pages", required=True, help="folder of page pictures, in order")
    r.add_argument("--out", required=True)
    r.add_argument("--lang", default="ko")
    r.add_argument("--arm", choices=["base", "new"], required=True)
    r.add_argument("--stitch", action="store_true", help="join pages four at a time like the phone")
    r.add_argument("--limit", type=int, default=0)
    r.add_argument("--min-free-gb", type=float, default=6.0)
    c = sub.add_parser("compare")
    c.add_argument("base")
    c.add_argument("new")
    args = parser.parse_args()
    return run(args) if args.cmd == "run" else compare(args.base, args.new)


if __name__ == "__main__":
    sys.exit(main())
