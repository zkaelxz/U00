"""Scanlate regression sheet: `python tools/scanlate_regress.py SAMPLES_DIR [--out DIR]
[--detector-judge] [--save-baseline FILE] [--baseline FILE]`.

SAMPLES_DIR holds pageNN.jpg (or .png) beside pageNN.json, a Quick read cache entry or stored
regions with `translated_text`. Each page is typeset by the app's own render code twice, once
with its text and once with the text blanked, and every balloon is checked for fill outside its
outline, off-centre text, tiny text, English that runs into a
neighbour's and source lettering left behind. Writes a report and a
before|after sheet per page. The samples are private art: keep them out of the repository.

`--save-baseline` keeps each balloon's problems (no text, no paths); `--baseline` then lists every
balloon with a problem it did not have, or more lettering left for the detector, and exits 1 if
there is one. Keep the baseline beside the samples, never in the repository.
"""
import argparse
import json
import sys
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import cv2

import memory_headroom
import whisper_models
from scanlate import scanlate_balloons, scanlate_checks, scanlate_render, scanlate_watermark
from scanlate.scanlate import suggest_font_size

# Text the renderer draws as nothing, so the render shows only what the erase left.
_BLANK_TEXT = "​"


def _pages(folder: Path):
    for json_path in sorted(folder.glob("page*.json")):
        for ext in (".jpg", ".png", ".jpeg"):
            image = json_path.with_suffix(ext)
            if image.exists():
                yield json_path.stem, image, json_path
                break


def _as_the_app_would_have_them(regions: list, gray) -> list:
    """The regions with what the app sets before typesetting: the start size when the sample's
    regions carry none (a Quick read cache entry drops it) and the site-stamp skips."""
    out = [dict(r, skip=False) for r in regions]
    for r in out:
        if not r.get("font_size"):
            r["font_size"] = suggest_font_size(gray, r)
    height, width = gray.shape[:2]
    scanlate_watermark.flag_site_marks(out, [], width, height)
    scanlate_watermark.flag_edge_fragments(out, width, height)
    scanlate_watermark.flag_page_numbers(out, width, height)
    scanlate_watermark.flag_already_english(out, "ko")
    return out


def _detector_boxes(path: Path, bgr) -> list:
    """The reader's own detector's boxes on `path`: Koharu's for a page it reads, else the live detector's."""
    from scanlate import scanlate_detect, scanlate_koharu
    if scanlate_koharu.ready():
        found = scanlate_koharu.detect_boxes(bgr, [])
        if found is not None:
            return found
    return scanlate_detect.detect_bubbles(str(path), image=bgr)


def check_page(image: Path, regions: list, out_dir: Path, stem: str, judge: bool = False):
    """(report rows, path of the typeset page) for one page. `judge`: also count, per balloon, the lettering the
    reader's detector still finds on the erase-only render (`detector-left`), loading the detector."""
    original = cv2.imread(str(image), cv2.IMREAD_GRAYSCALE)
    regions = _as_the_app_would_have_them(regions, original)
    shown = [dict(r) for r in regions]
    blank = [dict(r, translated_text=_BLANK_TEXT) for r in regions]
    typeset = out_dir / f"{stem}-after.png"
    erased = out_dir / f"{stem}-erased.png"
    drawn_in = {}
    real_draw = scanlate_render.render_text_in_box

    def keep_mask(target, drawn_box, text, **kwargs):
        # The last call for a box is the real drawing; earlier ones only find the size.
        if kwargs.get("mask") is not None:
            drawn_in[(drawn_box["x"], drawn_box["y"], drawn_box["w"], drawn_box["h"])] = kwargs["mask"]
        return real_draw(target, drawn_box, text, **kwargs)

    with mock.patch.object(scanlate_render, "render_text_in_box", keep_mask):
        scanlate_render.process_page(str(image), shown, str(typeset), notes=[])
    # A zero-width character is not in every font; one that draws a missing-glyph box makes every
    # balloon look like it still has lettering, so the blank pass skips drawing text instead.
    with mock.patch.object(scanlate_render, "_letter_balloons", lambda *a, **k: None), \
            mock.patch.object(scanlate_render, "_render_captions", lambda *a, **k: None):
        scanlate_render.process_page(str(image), blank, str(erased), notes=[])
    after = cv2.imread(str(typeset), cv2.IMREAD_GRAYSCALE)
    cleaned = cv2.imread(str(erased), cv2.IMREAD_GRAYSCALE)
    rows, extents = [], []
    seen = _detector_boxes(erased, cv2.imread(str(erased))) if judge else []
    for index, region in enumerate(regions):
        if not (region.get("translated_text") or "").strip() or region.get("kind", "bubble") != "bubble":
            continue
        interior = scanlate_balloons.bubble_erase_mask(str(image), region, image=original)
        if interior is None:
            continue
        own = drawn_in.get((region["x"], region["y"], region["w"], region["h"]))
        row = {"balloon": _balloon_key(region, index), "text": region["translated_text"][:40],
               "problems": scanlate_checks.region_problems(original, after, cleaned, region, interior, own)}
        if judge:
            row["detector_left"] = scanlate_checks.detector_text_in(seen, region, interior)
        rows.append(row)
        extents.append(scanlate_checks.text_extent(after, cleaned, region, interior, own))
    for index in scanlate_checks.colliding_texts(extents):
        rows[index]["problems"].append("text-overlap")
    erased.unlink(missing_ok=True)
    return rows, typeset


def _balloon_key(region: dict, index: int) -> str:
    """A balloon's name across runs: its stored id, else its place in the page's regions."""
    return f"id {region['id']}" if region.get("id") is not None else f"region {index + 1}"


BASELINE_FORMAT = 1


def baseline_record(report: dict, judged: bool) -> dict:
    """Each balloon's problems by page and balloon, without its text."""
    return {"format": BASELINE_FORMAT, "detector_judge": judged,
            "pages": {stem: {r["balloon"]: {"problems": sorted(r["problems"]),
                                            **({"detector_left": r["detector_left"]} if judged else {})}
                             for r in rows}
                      for stem, rows in report.items()}}


def compare(baseline: dict, current: dict) -> dict:
    """Balloons that gained a problem or kept more lettering for the detector than in the
    baseline, those that lost one, and pages or balloons only one side has."""
    worse, better, unmatched = [], [], []
    for stem in sorted(set(baseline["pages"]) | set(current["pages"])):
        old, new = baseline["pages"].get(stem), current["pages"].get(stem)
        if old is None or new is None:
            unmatched.append(f"{stem}: only in the {'run' if old is None else 'baseline'}")
            continue
        for key in sorted(set(old) | set(new)):
            if key not in old or key not in new:
                unmatched.append(f"{stem} {key}: only in the {'run' if key not in old else 'baseline'}")
                continue
            gained = sorted(set(new[key]["problems"]) - set(old[key]["problems"]))
            lost = sorted(set(old[key]["problems"]) - set(new[key]["problems"]))
            if gained:
                worse.append(f"{stem} {key}: new {', '.join(gained)}")
            if lost:
                better.append(f"{stem} {key}: no longer {', '.join(lost)}")
            before, after = old[key].get("detector_left"), new[key].get("detector_left")
            if before is not None and after is not None and after != before:
                (worse if after > before else better).append(
                    f"{stem} {key}: detector finds {after} lettering boxes after the erase, was {before}")
    return {"worse": worse, "better": better, "unmatched": unmatched}


def _read_baseline(path: str) -> dict:
    try:
        record = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"scanlate_regress: cannot read the baseline {path}: {exc}") from exc
    if not isinstance(record, dict) or record.get("format") != BASELINE_FORMAT:
        raise SystemExit(f"scanlate_regress: {path} is not a regression baseline (format {BASELINE_FORMAT}).")
    return record


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("samples")
    parser.add_argument("--out", default="scanlate-regress")
    parser.add_argument("--detector-judge", action="store_true",
                        help="also count lettering the reader's detector still finds in each balloon after the erase")
    parser.add_argument("--save-baseline", metavar="FILE", help="keep each balloon's problems in FILE")
    parser.add_argument("--baseline", metavar="FILE",
                        help="list balloons worse than in FILE and exit 1 if there is one")
    args = parser.parse_args(argv)
    baseline = _read_baseline(args.baseline) if args.baseline else None
    if baseline and baseline["detector_judge"] != args.detector_judge:
        print("scanlate_regress: the baseline was saved "
              f"{'with' if baseline['detector_judge'] else 'without'} --detector-judge; run the same way.",
              file=sys.stderr)
        return 2
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    report, failing = {}, 0
    for stem, image, json_path in _pages(Path(args.samples)):
        regions = json.loads(json_path.read_text(encoding="utf-8")).get("regions", [])
        try:
            memory_headroom.wait_for_free_ram(f"page {len(report) + 1}", release=whisper_models.release_gpu_models,
                                              say=lambda line: print(line, file=sys.stderr))
        except memory_headroom.LowRamError as exc:
            print(f"scanlate_regress: {exc}", file=sys.stderr)
            return 2
        rows, typeset = check_page(image, regions, out_dir, stem, judge=args.detector_judge)
        before, after = cv2.imread(str(image)), cv2.imread(str(typeset))
        cv2.imwrite(str(out_dir / f"{stem}-sheet.jpg"), cv2.hconcat([before, after]))
        report[stem] = rows
        failing += sum(1 for r in rows if r["problems"])
    (out_dir / "report.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
    total = sum(len(rows) for rows in report.values())
    print(f"{failing} of {total} balloons fail a check; see {out_dir / 'report.json'}")
    if args.detector_judge:
        left = sum(1 for rows in report.values() for r in rows if r.get("detector_left"))
        print(f"{left} of {total} balloons still hold lettering the detector sees after the erase")
    record = baseline_record(report, args.detector_judge)
    if args.save_baseline:
        Path(args.save_baseline).write_text(json.dumps(record, indent=1, sort_keys=True), encoding="utf-8")
    if baseline is None:
        return 1 if failing else 0
    result = compare(baseline, record)
    for line in result["unmatched"]:
        print(f"not compared: {line}")
    for line in result["better"]:
        print(f"better: {line}")
    for line in result["worse"]:
        print(f"WORSE: {line}")
    print(f"{len(result['worse'])} balloons worse than the baseline, {len(result['better'])} better")
    return 1 if result["worse"] else 0


if __name__ == "__main__":
    sys.exit(main())
