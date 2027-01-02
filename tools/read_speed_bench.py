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
# Steps nest (the page reader holds the first and second recognizer), so the seconds are not meant to add up.
_TIMED = ("decode_page", "page_gray", "_detected_boxes", "detect_bubbles", "_layout_addon_boxes", "merge_fragment_boxes",
          "split_joined_balloons", "_split_frames", "_without_censored", "analyze_page_regions", "_ocr_scored",
          "ocr_box_region", "_read_without_hangul", "_korean_balloon_read", "_keep_watermark_reading", "_guess_style",
          "_post_classify_flags", "_art_caption_regions", "_with_small_sound_words", "_leave_credits_and_titles",
          "_in_reading_order")
# Names other modules own, called as module.name from the page reader.
_TIMED_ELSEWHERE = (("scanlate_text_gate", "is_wrong_guess"), ("scanlate_detect", "detect_bubbles_ml"),
                    ("scanlate_small_sfx", "small_sound_word_regions"), ("scanlate_layout_addon", "extra_boxes"))
_totals: dict = {}
GPU_START_MAX_MIB, GPU_STOP_MIB, RAM_STOP_GB = 6000, 20000, 4.0


def _gpu_used_mib():
    import subprocess
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20).stdout
        return max(int(line) for line in out.split() if line.strip().isdigit())
    except Exception:
        return None


def _timed(module, name: str, label: str | None = None) -> None:
    original = getattr(module, name, None)
    label = label or name
    if original is None:
        return

    def wrapper(*args, **kwargs):
        started = time.monotonic()
        try:
            return original(*args, **kwargs)
        finally:
            entry = _totals.setdefault(label, [0, 0.0])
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
    import importlib
    for module_name, name in _TIMED_ELSEWHERE:
        _timed(importlib.import_module("scanlate." + module_name), name, f"{module_name}.{name}")
    used = _gpu_used_mib()
    if used is not None and used > GPU_START_MAX_MIB:
        print(f"Stopping: the card already holds {used} MiB (limit to start: {GPU_START_MAX_MIB}).")
        return 2
    config = page_server.get_translation_config()
    lang = args.lang
    ocr_backend, _interim = page_server._reader_for_page(config.get("ocr_backend") or None, lang)
    pictures = _pictures(args.pages, args.stitch)[:args.limit or None]
    rows = []
    for index, (name, content) in enumerate(pictures):
        ram, used = memory_headroom.read_memory_mb("ram"), _gpu_used_mib()
        if (ram is not None and ram[1] < RAM_STOP_GB * 1024) or (used is not None and used > GPU_STOP_MIB):
            print(f"Stopping at picture {index}: free RAM {ram and round(ram[1])} MB, card {used} MiB.")
            ocr_worker.stop()
            return 3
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
    r.add_argument("--min-free-gb", type=float, default=12.0)
    c = sub.add_parser("compare")
    c.add_argument("base")
    c.add_argument("new")
    args = parser.parse_args()
    return run(args) if args.cmd == "run" else compare(args.base, args.new)


if __name__ == "__main__":
    sys.exit(main())
