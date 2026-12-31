"""The Scanlate run job across pages: a caption cut by the page break, the
typeset image after a redo, and the detector note. Detection, rendering and
the engine are doubles, so no OpenCV or model is needed."""

import io
import json
import os
import time

import pytest

PIL = pytest.importorskip("PIL")
from PIL import Image

import background_jobs
import db
from jobs import job_launch, job_results
from scanlate import scanlate
from scanlate import scanlate_detect
from scanlate import scanlate_box_merge
from services import notification_service
from services import scanlate_run_service as run_svc
from tests.job_helpers import wait_for_job
from lib.errors import ConflictError, InvalidInputError
from tests.saved_settings import patch_setting

PAGE_H = 80


class _MT:
    """Pure-MT double (one call per region): fixed English per source text."""
    supports_reference = False
    name = "mt"
    model = "mt-test"
    ENGLISH = {"你好": "Hello", "世界": "World", "破裂": "shatters",
               "世界破裂": "The world shatters apart"}

    def __init__(self):
        self.calls = []
        self.last_usage = {"input_tokens": 0, "output_tokens": 0}

    def translate_batch(self, lines, context):
        self.calls.extend(lines)
        return [self.ENGLISH.get(t, f"EN {t}") for t in lines]


def _region(text, kind="bubble", y=10, h=30, **kw):
    b = {"x": 10, "y": y, "w": 100, "h": h, "source_text": text, "translated_text": "",
         "kind": kind, "font_size": 12, "skip": False, "include_sfx": False, "language": "zh",
         "orientation": "horizontal", "panel_id": None, "kind_confidence": 0.5,
         "confidence": None, "font_category": "regular"}
    b.update(kw)
    return b


def _page(did, idx):
    folder = os.path.join(db.drama_dir(did), "pages")
    os.makedirs(folder, exist_ok=True)
    name = f"page_{idx:04d}.png"
    buf = io.BytesIO()
    Image.new("RGB", (120, PAGE_H), "white").save(buf, "PNG")
    with open(os.path.join(folder, name), "wb") as f:
        f.write(buf.getvalue())
    return db.create_page(did, idx, f"pages/{name}", 120, PAGE_H)


@pytest.fixture
def harness(isolated_db, monkeypatch):
    monkeypatch.setattr(run_svc.render_svc, "check_cancel", lambda jid: None)
    monkeypatch.setattr(background_jobs, "update_progress", lambda *a, **k: None)
    monkeypatch.setattr(run_svc.settings_service, "resolve_ocr_backend", lambda lang: "auto")
    monkeypatch.setattr(run_svc.settings_service, "resolve_key", lambda k: None)
    patch_setting(monkeypatch, "tesseract_cmd", None)
    renders = []

    def render(drama_id, page_id, notes=None, cancel_check=None):
        renders.append((page_id, [b["translated_text"] for b in db.load_bubbles(page_id)]))
        db.update_page(page_id, rendered_filename=f"pages/typeset_id{page_id}.png")
        return {"rendered": True, "blank": 0}
    monkeypatch.setattr(run_svc.render_svc, "render_page", render)
    return renders


def _detect_by_page(monkeypatch, regions_by_page):
    monkeypatch.setattr(scanlate, "detect_and_ocr_page",
                        lambda path, lang, page_id=None, **kw: (
                            [dict(r) for r in regions_by_page[page_id]], []))


def _texts(pid):
    return {b["source_text"]: b["translated_text"] for b in db.load_bubbles(pid)}


def test_a_caption_cut_by_the_page_break_is_translated_as_one_line(harness, monkeypatch):
    did = db.create_drama(title_en="Comic", source_language="zh")
    p1, p2 = _page(did, 0), _page(did, 1)
    _detect_by_page(monkeypatch, {
        p1: [_region("你好"), _region("世界", kind="caption", y=PAGE_H - 20, h=20)],
        p2: [_region("破裂", kind="caption", y=0, h=20), _region("你好", y=40)]})
    engine = _MT()
    run_svc._run_job("j", did, "all", [p1, p2], "mt", engine, "auto", art_captions=True)
    assert "世界破裂" in engine.calls
    assert _texts(p1) == {"你好": "Hello", "世界": "The world"}
    assert _texts(p2) == {"破裂": "shatters apart", "你好": "Hello"}
    # Both pages were typeset before the join, so each is typeset again with its half.
    assert [pid for pid, _ in harness] == [p1, p2, p2, p1]
    assert harness[2] == (p2, ["shatters apart", "Hello"])
    assert harness[3] == (p1, ["Hello", "The world"])


def _cut_caption_pages(monkeypatch):
    did = db.create_drama(title_en="Comic", source_language="zh")
    p1, p2 = _page(did, 0), _page(did, 1)
    _detect_by_page(monkeypatch, {
        p1: [_region("世界", kind="caption", y=PAGE_H - 20, h=20)],
        p2: [_region("破裂", kind="caption", y=0, h=20)]})
    return did, p1, p2


@pytest.mark.parametrize("half", ["世界", "破裂"])
def test_a_caption_with_a_locked_half_is_not_joined(harness, monkeypatch, half):
    did = db.create_drama(title_en="Comic", source_language="zh")
    p1, p2 = _page(did, 0), _page(did, 1)
    read = {p1: [_region("你好"), _region("世界", kind="caption", y=PAGE_H - 20, h=20)],
            p2: [_region("破裂", kind="caption", y=0, h=20), _region("你好", y=40)]}
    _detect_by_page(monkeypatch, read)
    locked_on = p1 if half == "世界" else p2
    db.save_bubbles(locked_on, [{**b, "translated_text": "Typed by hand", "locked": True}
                                if b["source_text"] == half else b for b in read[locked_on]])
    engine = _MT()
    run_svc._run_job("j", did, "all", [p1, p2], "mt", engine, "auto", art_captions=True)
    assert _texts(p1)["你好"] == _texts(p2)["你好"] == "Hello"
    assert _texts(locked_on)[half] == "Typed by hand"
    assert "世界破裂" not in engine.calls


def test_a_timed_out_join_still_leaves_the_page_typeset(harness, monkeypatch):
    from engine_backends.shared import LLMTaskTimeout
    did, p1, p2 = _cut_caption_pages(monkeypatch)
    real = scanlate.translate_page_bubbles

    def hangs_on_the_join(bubbles, *a, **k):
        if bubbles[0]["source_text"] == "世界破裂":
            raise LLMTaskTimeout("did not answer")
        return real(bubbles, *a, **k)
    monkeypatch.setattr(scanlate, "translate_page_bubbles", hangs_on_the_join)
    with pytest.raises(LLMTaskTimeout):
        run_svc._run_job("j", did, "all", [p1, p2], "mt", _MT(), "auto", art_captions=True)
    assert [pid for pid, _ in harness] == [p1, p2]
    assert db.get_page(p2)["rendered_filename"] == f"pages/typeset_id{p2}.png"


@pytest.mark.parametrize("half", ["世界", "破裂"])
@pytest.mark.parametrize("change", [{"translated_text": "Hand-made"}, {"locked": True}])
def test_a_caption_edited_or_locked_during_the_join_is_not_left_half_joined(harness, monkeypatch, half, change):
    did, p1, p2 = _cut_caption_pages(monkeypatch)
    real = scanlate.translate_page_bubbles

    def edit_meanwhile(bubbles, *a, **k):
        if bubbles[0]["source_text"] == "世界破裂":
            edited = db.load_bubbles(p1 if half == "世界" else p2)[0]
            db.update_bubble_fields(edited["id"], change)
        return real(bubbles, *a, **k)
    monkeypatch.setattr(scanlate, "translate_page_bubbles", edit_meanwhile)
    run_svc._run_job("j", did, "all", [p1, p2], "mt", _MT(), "auto", art_captions=True)
    as_translated = {"世界": "World", "破裂": "shatters"}
    typed = {half: change["translated_text"]} if "translated_text" in change else {}
    assert {**_texts(p1), **_texts(p2)} == {**as_translated, **typed}
    assert [pid for pid, _ in harness] == [p1, p2]        # nothing was written, so neither is typeset again


def test_captions_away_from_the_page_break_are_not_joined(harness, monkeypatch):
    did = db.create_drama(title_en="Comic", source_language="zh")
    p1, p2 = _page(did, 0), _page(did, 1)
    _detect_by_page(monkeypatch, {
        p1: [_region("世界", kind="caption", y=10, h=20)],
        p2: [_region("破裂", kind="caption", y=0, h=20)]})
    engine = _MT()
    run_svc._run_job("j", did, "all", [p1, p2], "mt", engine, "auto", art_captions=True)
    assert "世界破裂" not in engine.calls
    assert _texts(p1) == {"世界": "World"} and _texts(p2) == {"破裂": "shatters"}
    assert [pid for pid, _ in harness] == [p1, p2]


def test_a_page_the_run_skipped_is_not_joined_with_the_next(harness, monkeypatch):
    did = db.create_drama(title_en="Comic", source_language="zh")
    p1, p2 = _page(did, 0), _page(did, 1)
    db.save_bubbles(p1, [_region("世界", kind="caption", y=PAGE_H - 20, h=20,
                                 translated_text="Hand-made")])
    _detect_by_page(monkeypatch, {p2: [_region("破裂", kind="caption", y=0, h=20)]})
    engine = _MT()
    run_svc._run_job("j", did, "missing", [p1, p2], "mt", engine, "auto", art_captions=True)
    assert _texts(p1) == {"世界": "Hand-made"} and _texts(p2) == {"破裂": "shatters"}


def test_a_redo_whose_render_fails_does_not_keep_the_old_typeset_image(harness, monkeypatch):
    did = db.create_drama(title_en="Comic", source_language="zh")
    pid = _page(did, 0)
    db.save_bubbles(pid, [_region("你好", translated_text="Old hello")])
    db.update_page(pid, rendered_filename=f"pages/typeset_id{pid}.png")
    _detect_by_page(monkeypatch, {pid: [_region("你好")]})

    def render_fails(*a, **k):
        raise RuntimeError("out of disk")
    monkeypatch.setattr(run_svc.render_svc, "render_page", render_fails)
    run_svc._run_job("j", did, "page", [pid], "mt", _MT(), "auto")
    page = db.get_page(pid)
    assert _texts(pid) == {"你好": "Hello"}
    assert page["rendered_filename"] is None       # the reader shows the original instead
    assert any("Render failed" in n["message"] for n in json.loads(page["run_notes"]))


def test_detector_note_blames_the_ml_detector_only_for_its_own_fallback():
    no_bubbles = [("warning", "No bubbles found on this page.")]
    assert run_svc._detector_note("ml", no_bubbles) == ("info", "Detector: ML model.")
    fell_back = [("warning", "The ML detector failed: OSError: x\n\n"
                  + scanlate_detect.ML_FALLBACK_SENTENCE)]
    assert run_svc._detector_note("ml", fell_back) == (
        "info", "Detector: OpenCV heuristic (the ML detector could not run).")


@pytest.mark.parametrize("failure", [ImportError("no transformers"), OSError("bad weights")])
def test_every_ml_fallback_message_carries_the_fallback_sentence(monkeypatch, failure):
    def ml(*a, **k):
        raise failure
    monkeypatch.setattr(scanlate_detect, "detect_bubbles_ml", ml)
    monkeypatch.setattr(scanlate_detect, "_ml_failure", None)
    with pytest.raises(scanlate_detect.BubbleModelUnavailable) as caught:
        scanlate_detect.detect_bubbles("page.png", backend="ml")
    assert scanlate_detect.ML_FALLBACK_SENTENCE in str(caught.value)


def test_a_timed_out_join_stops_the_run_instead_of_keeping_quiet(monkeypatch):
    """A timed-out request still holds the job's slot, so swallowing it would
    leave the next page refused and written up as a failure."""
    from engine_backends.shared import LLMTaskTimeout

    def hangs(*a, **k):
        raise LLMTaskTimeout("did not answer")
    monkeypatch.setattr(scanlate, "translate_page_bubbles", hangs)
    upper = _region("世界", kind="caption", y=PAGE_H - 20, h=20, translated_text="World")
    lower = _region("破裂", kind="caption", y=0, h=20, translated_text="shatters")
    with pytest.raises(LLMTaskTimeout):
        scanlate.join_caption_across_pages({"id": 1, "bubbles": [upper], "height": PAGE_H},
                                           [lower], _MT(), {}, "", None, None)
    assert (upper["translated_text"], lower["translated_text"]) == ("World", "shatters")


class TestMergeFragmentBoxes:
    @staticmethod
    def _box(x, y, w, h, label=None, conf=0.5, **kw):
        b = {"x": x, "y": y, "w": w, "h": h, "confidence": conf}
        if label is not None:
            b["label"] = label
        b.update(kw)
        return b

    def test_same_label_heavy_overlap_merges_into_the_union_keeping_best_label(self):
        a = self._box(0, 0, 100, 100, "text_bubble", 0.9)
        b = self._box(10, 0, 100, 100, "text_bubble", 0.6)
        out = scanlate_box_merge.merge_fragment_boxes([a, b])
        assert len(out) == 1
        assert (out[0]["x"], out[0]["y"], out[0]["w"], out[0]["h"]) == (0, 0, 110, 100)
        assert out[0]["label"] == "text_bubble" and out[0]["confidence"] == 0.9

    def test_five_character_boxes_in_a_column_become_one_tall_box(self):
        col = [self._box(50, 10 + i * 34, 30, 30, "text_free", 0.7) for i in range(5)]
        out = scanlate_box_merge.merge_fragment_boxes(col)
        assert len(out) == 1
        assert (out[0]["x"], out[0]["y"], out[0]["w"], out[0]["h"]) == (50, 10, 30, 4 * 34 + 30)

    def test_closely_stacked_bubbles_stay_separate(self):
        a = self._box(0, 0, 100, 50, "bubble")
        b = self._box(0, 55, 100, 50, "bubble")
        assert len(scanlate_box_merge.merge_fragment_boxes([a, b])) == 2

    def test_different_labels_do_not_merge(self):
        a = self._box(0, 0, 100, 100, "bubble")
        b = self._box(0, 0, 100, 100, "text_free")
        assert len(scanlate_box_merge.merge_fragment_boxes([a, b])) == 2

    def test_unlabeled_boxes_merge_on_overlap_but_not_adjacency(self):
        overlapping = [self._box(0, 0, 100, 100), self._box(20, 0, 100, 100)]
        adjacent = [self._box(0, 0, 30, 30), self._box(0, 34, 30, 30)]
        assert len(scanlate_box_merge.merge_fragment_boxes(overlapping)) == 1
        assert len(scanlate_box_merge.merge_fragment_boxes(adjacent)) == 2

    def test_result_order_follows_the_first_member_of_each_group(self):
        a = self._box(0, 0, 100, 100, "bubble", tag="a")
        far = self._box(500, 0, 50, 50, "bubble", tag="far")
        a2 = self._box(5, 0, 100, 100, "bubble", conf=0.9, tag="a2")
        out = scanlate_box_merge.merge_fragment_boxes([a, far, a2])
        assert [b["tag"] for b in out] == ["a2", "far"]
        assert out[0]["x"] == 0 and out[0]["w"] == 105


def _engines(**usable):
    return [{"name": n, "label": n.title(), "free": n == "ollama", "key_configured": ok}
            for n, ok in usable.items()]


def test_default_engine_is_openai_when_it_can_run_and_none_was_saved(isolated_db):
    from services import scanlate_pages_service as svc
    assert svc.default_engine(_engines(claude=True, openai=True, deepseek=True)) == "openai"
    assert svc.default_engine(_engines(claude=False, openai=True, deepseek=False)) == "openai"


def test_default_engine_is_the_cheapest_usable_without_an_openai_key(isolated_db):
    from services import scanlate_pages_service as svc
    assert svc.default_engine(_engines(claude=True, openai=False, deepseek=True)) == "deepseek"
    assert svc.default_engine(_engines(claude=True, deepseek=True, ollama=True)) == "ollama"


def test_default_engine_honours_a_usable_saved_choice(isolated_db):
    from services import scanlate_pages_service as svc, settings_service
    settings_service.set_settings({"default_engine": "claude"})
    assert svc.default_engine(_engines(claude=True, deepseek=True)) == "claude"


def test_default_engine_ignores_a_saved_choice_that_cannot_run(isolated_db):
    from services import scanlate_pages_service as svc, settings_service
    settings_service.set_settings({"default_engine": "claude"})
    assert svc.default_engine(_engines(claude=False, openai=True, deepseek=True)) == "openai"


def test_default_engine_is_the_settings_default_when_nothing_can_run(isolated_db):
    from services import scanlate_pages_service as svc
    assert svc.default_engine(_engines(claude=False, deepseek=False)) == "claude"
    assert svc.default_engine([]) == "claude"


def test_a_stamp_repeated_in_place_from_the_pages_before_is_not_translated(harness, monkeypatch):
    did = db.create_drama(title_en="Comic", source_language="zh")
    p1, p2 = _page(did, 0), _page(did, 1)
    stamp = dict(x=10, y=PAGE_H - 12, h=12)
    _detect_by_page(monkeypatch, {
        p1: [_region("你好"), _region("水印站", **stamp)],
        p2: [_region("世界"), _region("水印站", **stamp)]})
    engine = _MT()
    run_svc._run_job("j", did, "all", [p1, p2], "mt", engine, "auto")
    # The first page has nothing before it to repeat, so its copy is still read.
    assert "水印站" in engine.calls and engine.calls.count("水印站") == 1
    assert _texts(p2)["水印站"] == ""


class _LLM:
    """Reference-capable engine double: every request goes through the patched
    call_llm_json, which answers a brief request or a page-translation request."""
    supports_reference = True
    client = object()
    name = "llm"
    model = "llm-test"
    last_usage = {"input_tokens": 0, "output_tokens": 0}


def _llm_calls(monkeypatch, brief_reply='{"brief": "Ming is the hero."}'):
    from engine_backends import llm_tasks
    prompts = []

    def fake(engine, prompt, max_tokens=2000, fallback="[]", usage_cb=None, **kw):
        prompts.append(prompt)
        if "comic chapter" in prompt:
            return brief_reply
        sent = json.loads(prompt[prompt.index("(JSON):\n") + 8:prompt.index("\n\nReturn ONLY")])
        return json.dumps({"translations": {i["id"]: f"EN {i['text']}" for i in sent}})
    monkeypatch.setattr(llm_tasks, "call_llm_json", fake)
    return prompts


def _two_pages(monkeypatch):
    did = db.create_drama(title_en="Comic", source_language="zh")
    p1, p2 = _page(did, 0), _page(did, 1)
    detected = []

    def detect(path, lang, page_id=None, **kw):
        detected.append(page_id)
        return [_region("你好" if page_id == p1 else "世界")], []
    monkeypatch.setattr(scanlate, "detect_and_ocr_page", detect)
    return did, p1, p2, detected


def test_every_page_is_detected_once_when_the_chapter_is_read_first(harness, monkeypatch):
    did, p1, p2, detected = _two_pages(monkeypatch)
    run_svc._run_job("j", did, "all", [p1, p2], "mt", _MT(), "auto")
    assert sorted(detected) == [p1, p2]


def test_the_chapter_brief_reaches_each_pages_translation_and_is_cached(harness, monkeypatch):
    did, p1, p2, _ = _two_pages(monkeypatch)
    prompts = _llm_calls(monkeypatch)
    run_svc._run_job("j", did, "all", [p1, p2], "llm", _LLM(), "auto")
    page_prompts = [p for p in prompts if "comic chapter" not in p]
    assert len(prompts) - len(page_prompts) == 1
    assert page_prompts and all("Ming is the hero." in p for p in page_prompts)
    assert "Page 1: 你好" in next(p for p in prompts if "comic chapter" in p)
    # Running the same chapter again reads the brief from disk, not from the engine.
    prompts.clear()
    run_svc._run_job("j", did, "all", [p1, p2], "llm", _LLM(), "auto")
    assert not any("comic chapter" in p for p in prompts)


def test_another_engine_or_model_writes_its_own_chapter_brief(harness, monkeypatch):
    did, p1, p2, _ = _two_pages(monkeypatch)
    prompts = _llm_calls(monkeypatch)
    run_svc._run_job("j", did, "all", [p1, p2], "llm", _LLM(), "auto")
    prompts.clear()
    other = _LLM()
    other.model = "llm-better"
    run_svc._run_job("j", did, "all", [p1, p2], "llm", other, "auto")
    assert sum("comic chapter" in p for p in prompts) == 1


def test_a_chapter_run_records_its_read_brief_and_page_stages(harness, monkeypatch):
    import job_timing
    did, p1, p2, _ = _two_pages(monkeypatch)
    _llm_calls(monkeypatch)
    stages = []
    monkeypatch.setattr(job_timing, "mark_stage", lambda jid, stage: stages.append(stage))

    run_svc._run_job("j", did, "all", [p1, p2], "llm", _LLM(), "auto")

    assert stages == ["Read every page", "Chapter brief", "Translate and typeset pages"]


def test_the_bar_counts_pages_while_the_chapter_is_read_and_then_keeps_climbing(harness, monkeypatch):
    did, p1, p2, _ = _two_pages(monkeypatch)
    _llm_calls(monkeypatch)
    seen = []
    monkeypatch.setattr(background_jobs, "update_progress",
                        lambda jid, fraction, message=None: seen.append((fraction, message)))
    run_svc._run_job("j", did, "all", [p1, p2], "llm", _LLM(), "auto")
    messages = [m for _, m in seen]
    assert messages.index("Reading page 1 of 2") < messages.index("Reading page 2 of 2")
    assert messages.index("Reading page 2 of 2") < messages.index("Page 1 of 2")
    fractions = [f for f, m in seen if m and m.startswith(("Reading page", "Writing", "Page "))]
    assert fractions == sorted(fractions), "the bar must not drop back to 0% after the read-through"


def test_the_chapter_brief_can_be_turned_off(harness, monkeypatch):
    did, p1, p2, _ = _two_pages(monkeypatch)
    patch_setting(monkeypatch, "scanlate_chapter_brief", False)
    prompts = _llm_calls(monkeypatch)
    run_svc._run_job("j", did, "all", [p1, p2], "llm", _LLM(), "auto")
    assert prompts and not any("comic chapter" in p or "Ming is the hero." in p for p in prompts)


def test_a_brief_that_is_not_json_does_not_stop_the_run(harness, monkeypatch):
    did, p1, p2, _ = _two_pages(monkeypatch)
    _llm_calls(monkeypatch, brief_reply="sorry, no")
    run_svc._run_job("j", did, "all", [p1, p2], "llm", _LLM(), "auto")
    assert _texts(p1) == {"你好": "EN 你好"}
    assert _texts(p2) == {"世界": "EN 世界"}


def test_a_single_page_run_reads_no_brief(harness, monkeypatch):
    did, p1, _, _ = _two_pages(monkeypatch)
    prompts = _llm_calls(monkeypatch)
    run_svc._run_job("j", did, "all", [p1], "llm", _LLM(), "auto")
    assert not any("comic chapter" in p for p in prompts)


class _HostedLLM(_LLM):
    """Named as a hosted engine, so a run with a chapter brief translates pages side by side."""
    name = "claude"


def _three_pages(monkeypatch):
    did = db.create_drama(title_en="Comic", source_language="zh")
    pages = [_page(did, i) for i in range(3)]
    _detect_by_page(monkeypatch, {pid: [_region(text)] for pid, text in zip(pages, ("你好", "世界", "破裂"))})
    patch_setting(monkeypatch, "scanlate_page_image", False)
    return did, pages


def _page_prompt(prompts, text):
    return next(p for p in prompts if "comic chapter" not in p and f'"text": "{text}"' in p)


def test_a_hosted_engine_translates_three_pages_at_once(harness, monkeypatch):
    import threading
    from engine_backends import llm_tasks
    did, pages = _three_pages(monkeypatch)
    prompts = _llm_calls(monkeypatch)
    answer = llm_tasks.call_llm_json
    # Only three requests in flight together get past the barrier; one at a time would time out.
    together = threading.Barrier(3, timeout=5)

    def meets_the_others(engine, prompt, *a, **k):
        if "comic chapter" not in prompt:
            together.wait()
        return answer(engine, prompt, *a, **k)
    monkeypatch.setattr(llm_tasks, "call_llm_json", meets_the_others)
    run_svc._run_job("j", did, "all", pages, "llm", _HostedLLM(), "auto")
    assert [_texts(pid) for pid in pages] == [{"你好": "EN 你好"}, {"世界": "EN 世界"},
                                               {"破裂": "EN 破裂"}]
    assert [pid for pid, _ in harness] == pages       # typeset in page order


def test_a_page_beside_its_predecessor_gets_that_pages_text_not_its_old_english(harness, monkeypatch):
    did, pages = _three_pages(monkeypatch)
    db.save_bubbles(pages[0], [_region("你好", translated_text="Old hello")])
    db.update_page(pages[0], context_summary="An old summary.")
    prompts = _llm_calls(monkeypatch)
    run_svc._run_job("j", did, "all", pages, "llm", _HostedLLM(), "auto")
    second = _page_prompt(prompts, "世界")
    assert "source only" in second and "你好" in second
    assert "Old hello" not in second and "An old summary." not in second


def test_a_page_beside_its_predecessor_sees_the_english_of_the_newest_stored_page(harness, monkeypatch):
    did = db.create_drama(title_en="Comic", source_language="zh")
    pages = [_page(did, i) for i in range(4)]
    _detect_by_page(monkeypatch, {pid: [_region(text)] for pid, text in
                                  zip(pages, ("你好", "世界", "破裂", "再见"))})
    patch_setting(monkeypatch, "scanlate_page_image", False)
    prompts = _llm_calls(monkeypatch)
    run_svc._run_job("j", did, "all", pages, "llm", _HostedLLM(), "auto")
    # The fourth page starts once the first is stored, while the third is still in flight.
    fourth = _page_prompt(prompts, "再见")
    assert "你好 => EN 你好" in fourth and "source only" in fourth and "破裂" in fourth


def test_an_engine_on_this_pc_still_carries_the_previous_pages_english(harness, monkeypatch):
    did, pages = _three_pages(monkeypatch)
    prompts = _llm_calls(monkeypatch)
    run_svc._run_job("j", did, "all", pages, "llm", _LLM(), "auto")
    assert "你好 => EN 你好" in _page_prompt(prompts, "世界")


def test_a_page_translated_ahead_of_a_stop_is_still_stored(harness, monkeypatch):
    from engine_backends import llm_tasks
    from engine_backends.run_limits import TranslateRunStopped
    did, pages = _three_pages(monkeypatch)
    _llm_calls(monkeypatch)
    answer = llm_tasks.call_llm_json

    def stops_on_the_second(engine, prompt, *a, **k):
        if '"text": "世界"' in prompt:
            raise TranslateRunStopped("spending cap reached")
        return answer(engine, prompt, *a, **k)
    monkeypatch.setattr(llm_tasks, "call_llm_json", stops_on_the_second)
    run_svc._run_job("j", did, "all", pages, "llm", _HostedLLM(), "auto")
    assert _texts(pages[0]) == {"你好": "EN 你好"}
    assert db.load_bubbles(pages[1]) == []
    assert _texts(pages[2]) == {"破裂": "EN 破裂"}      # paid for before the stop, so kept


def test_a_stamp_is_found_on_a_page_translated_beside_the_one_before(harness, monkeypatch):
    did = db.create_drama(title_en="Comic", source_language="zh")
    p1, p2 = _page(did, 0), _page(did, 1)
    stamp = dict(x=10, y=PAGE_H - 12, h=12)
    _detect_by_page(monkeypatch, {
        p1: [_region("你好"), _region("水印站", **stamp)],
        p2: [_region("世界"), _region("水印站", **stamp)]})
    patch_setting(monkeypatch, "scanlate_page_image", False)
    prompts = _llm_calls(monkeypatch)
    run_svc._run_job("j", did, "all", [p1, p2], "llm", _HostedLLM(), "auto")
    assert "水印站" not in _page_prompt(prompts, "世界").split("Regions on this page")[1]


def test_a_redo_that_keeps_the_text_does_not_detect_or_read_again(harness, monkeypatch):
    did, p1, p2, detected = _two_pages(monkeypatch)
    db.save_bubbles(p1, [_region("你好", translated_text="Old hello", skip=False)])
    engine = _MT()
    run_svc._run_job("j", did, "all", [p1], "mt", engine, "auto", keep_text=True)
    assert detected == []
    assert _texts(p1) == {"你好": "Hello"}
    assert engine.calls == ["你好"]
    assert "reused" in json.dumps(json.loads(db.get_page(p1)["run_notes"]))


def test_a_redo_keeps_a_locked_box_and_drops_the_box_read_over_it(harness, monkeypatch):
    did, p1, _, _ = _two_pages(monkeypatch)
    db.save_bubbles(p1, [_region("你好", translated_text="Hi there, friend", locked=True),
                         _region("世界", y=50, h=20, translated_text="Old")])
    _detect_by_page(monkeypatch, {p1: [_region("你好", y=12), _region("世界", y=50, h=20)]})
    engine = _MT()
    run_svc._run_job("j", did, "all", [p1], "mt", engine, "auto")
    rows = db.load_bubbles(p1)
    assert [(b["source_text"], b["translated_text"], bool(b["locked"])) for b in rows] == [
        ("你好", "Hi there, friend", True), ("世界", "World", False)]
    assert engine.calls == ["世界"]


def test_a_redo_that_reads_fewer_boxes_keeps_a_locked_one_in_its_place(harness, monkeypatch):
    did, p1, _, _ = _two_pages(monkeypatch)
    first, second = _region("你好", y=30, h=15), _region("世界", y=60, h=15)
    db.save_bubbles(p1, [_region("ミ", y=0, h=10), _region("ミ", x=50, y=0, h=10),
                         {**first, "translated_text": "Hi there", "locked": True}, second])
    _detect_by_page(monkeypatch, {p1: [first, second]})
    run_svc._run_job("j", did, "all", [p1], "mt", _MT(), "auto")
    assert [b["source_text"] for b in db.load_bubbles(p1)] == ["你好", "世界"]


@pytest.mark.parametrize("art_captions", [True, False])
def test_a_redo_keeps_a_balloon_drawn_inside_a_locked_caption(harness, monkeypatch, art_captions):
    did = db.create_drama(title_en="Comic", source_language="zh")
    p1 = _page(did, 0)
    balloon, other = _region("你好", x=40, w=30, h=20), _region("破裂", y=60, h=15)
    caption = _region("世界", kind="caption", x=0, y=0, w=80, h=40)
    db.save_bubbles(p1, [{**balloon, "translated_text": "Old"}, {**other, "translated_text": "Old too"},
                         {**caption, "translated_text": "Typed by hand", "locked": True}])
    _detect_by_page(monkeypatch, {p1: [balloon, other, caption] if art_captions else [balloon, other]})
    run_svc._run_job("j", did, "page", [p1], "mt", _MT(), "auto", art_captions=art_captions)
    assert _texts(p1) == {"你好": "Hello", "破裂": "shatters", "世界": "Typed by hand"}


def test_a_locked_caption_does_not_stop_a_redo_of_the_rest_of_the_page(harness, monkeypatch):
    did = db.create_drama(title_en="Comic", source_language="zh")
    p1 = _page(did, 0)
    db.save_bubbles(p1, [_region("你好", translated_text="Old"),
                         _region("世界", kind="caption", y=50, h=20, translated_text="Typed by hand", locked=True)])
    _detect_by_page(monkeypatch, {p1: [_region("你好"), _region("世界", kind="caption", y=50, h=20)]})
    run_svc._run_job("j", did, "page", [p1], "mt", _MT(), "auto", art_captions=True)
    assert _texts(p1) == {"你好": "Hello", "世界": "Typed by hand"}


def test_a_half_answered_redo_is_kept_when_only_a_locked_box_had_english(harness, monkeypatch):
    did = db.create_drama(title_en="Comic", source_language="zh")
    p1 = _page(did, 0)
    boxes = [_region("你好"), _region("破裂", y=60, h=15)]
    db.save_bubbles(p1, [_region("世界", y=42, h=15, translated_text="Typed by hand", locked=True), *boxes])
    _detect_by_page(monkeypatch, {p1: boxes})

    def half(bubbles, *a, **k):
        next(b for b in bubbles if b["source_text"] == "你好")["translated_text"] = "Hello"
        return False, None
    monkeypatch.setattr(run_svc, "_translate", half)
    run_svc._run_job("j", did, "page", [p1], "mt", _MT(), "auto")
    assert _texts(p1) == {"世界": "Typed by hand", "你好": "Hello", "破裂": ""}


def test_a_redo_that_would_lose_a_caption_keeps_the_page_and_pays_for_nothing(harness, monkeypatch):
    did = db.create_drama(title_en="Comic", source_language="zh")
    p1 = _page(did, 0)
    db.save_bubbles(p1, [_region("你好", translated_text="Old"),
                         _region("世界", kind="caption", y=50, h=20, translated_text="The world")])
    _detect_by_page(monkeypatch, {p1: [_region("你好")]})
    engine = _MT()
    run_svc._run_job("j", did, "page", [p1], "mt", engine, "auto")
    assert _texts(p1) == {"你好": "Old", "世界": "The world"}
    assert engine.calls == []


def test_a_locked_caption_does_not_stand_in_for_one_the_redo_missed(harness, monkeypatch):
    did = db.create_drama(title_en="Comic", source_language="zh")
    p1 = _page(did, 0)
    locked = _region("世界", kind="caption", y=55, h=20)
    db.save_bubbles(p1, [_region("你好", translated_text="Old"),
                         _region("破裂", kind="caption", y=42, h=10, translated_text="Old caption"),
                         {**locked, "translated_text": "Typed by hand", "locked": True}])
    _detect_by_page(monkeypatch, {p1: [_region("你好"), locked]})
    engine = _MT()
    run_svc._run_job("j", did, "page", [p1], "mt", engine, "auto", art_captions=True)
    assert _texts(p1) == {"你好": "Old", "破裂": "Old caption", "世界": "Typed by hand"}
    assert engine.calls == []


def test_the_english_in_a_locked_box_is_not_a_redo_that_worked(harness, monkeypatch):
    did = db.create_drama(title_en="Comic", source_language="zh")
    p1 = _page(did, 0)
    db.save_bubbles(p1, [_region("你好", translated_text="Old"),
                         _region("世界", y=50, h=20, translated_text="Typed by hand", locked=True)])
    _detect_by_page(monkeypatch, {p1: [_region("你好"), _region("世界", y=50, h=20)]})
    monkeypatch.setattr(run_svc, "_translate", lambda bubbles, *a, **k: (True, None))
    run_svc._run_job("j", did, "page", [p1], "mt", _MT(), "auto")
    assert _texts(p1) == {"你好": "Old", "世界": "Typed by hand"}


def test_a_part_failed_read_is_kept_when_only_a_locked_box_had_text(harness, monkeypatch):
    did = db.create_drama(title_en="Comic", source_language="zh")
    p1 = _page(did, 0)
    db.save_bubbles(p1, [_region("世界", y=55, h=20, translated_text="Typed by hand", locked=True)])
    monkeypatch.setattr(scanlate, "detect_and_ocr_page", lambda *a, **k: (
        [_region("你好"), _region("", y=42, h=10)], [("error", "OCR failed on 1 of 2 regions.")]))
    run_svc._run_job("j", did, "page", [p1], "mt", _MT(), "auto")
    assert _texts(p1) == {"你好": "Hello", "": "", "世界": "Typed by hand"}


@pytest.mark.parametrize("english", ["Also kept", ""])
def test_a_redo_that_reads_nothing_keeps_the_page_even_with_a_locked_box(harness, monkeypatch, english):
    did, p1, _, _ = _two_pages(monkeypatch)
    db.save_bubbles(p1, [_region("你好", translated_text="Kept by lock", locked=True),
                         _region("世界", y=50, h=20, translated_text=english)])
    _detect_by_page(monkeypatch, {p1: []})
    run_svc._run_job("j", did, "all", [p1], "mt", _MT(), "auto")
    assert _texts(p1) == {"你好": "Kept by lock", "世界": english}


def test_the_run_does_not_flag_a_locked_box(harness, monkeypatch):
    from scanlate import scanlate_watermark
    did, p1, _, _ = _two_pages(monkeypatch)
    monkeypatch.setattr(scanlate_watermark, "flag_page_numbers",
                        lambda boxes, w, h: [b.update(skip=True) for b in boxes])
    locked, loose = _region("你好", locked=True), _region("世界", y=50)
    run_svc._flag_repeated_site_marks(did, p1, [locked, loose])
    assert (locked["skip"], loose["skip"]) == (False, True)


def test_a_redo_does_not_shorten_a_sign_the_person_typed_by_hand(harness, monkeypatch):
    from scanlate import scanlate_render
    did, p1, _, _ = _two_pages(monkeypatch)
    typed = "Typed by hand: a long line that nobody asked the engine to shorten"
    db.save_bubbles(p1, [_region("你好", kind="sign", translated_text="Old hello"),
                         _region("", kind="sign", y=60, translated_text=typed)])
    measured = []
    monkeypatch.setattr(scanlate_render, "sign_fitted_size",
                        lambda page, b, text, fonts: measured.append(text) or 9)
    run_svc._run_job("j", did, "all", [p1], "mt", _MT(), "auto", keep_text=True)
    assert measured == ["Hello"]
    assert typed in [b["translated_text"] for b in db.load_bubbles(p1)]


def test_a_redo_that_keeps_the_text_still_reads_a_page_with_no_text(harness, monkeypatch):
    did, p1, p2, detected = _two_pages(monkeypatch)
    run_svc._run_job("j", did, "all", [p1, p2], "mt", _MT(), "auto", keep_text=True)
    assert sorted(detected) == [p1, p2]


def test_start_run_pages_needs_a_confirm_and_pages_of_this_title(isolated_db, monkeypatch):
    did = db.create_drama(title_en="Comic", source_language="zh")
    other = db.create_drama(title_en="Other", source_language="zh")
    pid, foreign = _page(did, 0), _page(other, 0)
    with pytest.raises(ConflictError):
        run_svc.start_run(did, mode="pages", page_ids=[pid])
    with pytest.raises(InvalidInputError):
        run_svc.start_run(did, mode="pages", page_ids=[foreign], confirm=True)
    with pytest.raises(InvalidInputError):
        run_svc.start_run(did, mode="pages", confirm=True)
    with pytest.raises(InvalidInputError):
        run_svc.start_run(did, mode="all", page_ids=[pid], confirm=True)
    with pytest.raises(InvalidInputError):
        run_svc.start_run(did, mode="missing", keep_text=True)


def _run_missing(did, pids, engine):
    run_svc._run_job("j", did, "missing", pids, "mt", engine, "auto")


def test_a_missing_run_translates_a_page_whose_ocr_text_has_no_english(harness):
    did = db.create_drama(title_en="Comic", source_language="zh")
    pid = _page(did, 0)
    db.save_bubbles(pid, [_region("你好")])
    assert run_svc._missing_run_has_work(did, pid)
    _run_missing(did, [pid], _MT())
    assert _texts(pid) == {"你好": "Hello"}
    assert [p for p, _ in harness] == [pid]


def test_regions_left_untranslated_on_purpose_do_not_make_a_page_missing_work(harness, monkeypatch):
    patch_setting(monkeypatch, "scanlate_sfx_gloss", False)
    did = db.create_drama(title_en="Comic", source_language="zh")
    pid = _page(did, 0)
    db.save_bubbles(pid, [_region("ドン", kind="sfx"), _region("SCHOOL CHILD", skip=True, y=50)])
    db.update_page(pid, rendered_filename="pages/typeset.png")
    assert not run_svc._missing_run_has_work(did, pid)
    engine = _MT()
    _run_missing(did, [pid], engine)
    assert engine.calls == []


def test_a_page_with_some_english_is_left_alone_by_a_missing_run(harness):
    did = db.create_drama(title_en="Comic", source_language="zh")
    pid = _page(did, 0)
    db.save_bubbles(pid, [_region("你好", translated_text="Hand typed"), _region("世界", y=50)])
    db.update_page(pid, rendered_filename="pages/typeset.png")
    assert not run_svc._missing_run_has_work(did, pid)


def test_a_run_where_every_page_fails_ends_as_failed_without_the_key(harness, monkeypatch):
    did = db.create_drama(title_en="Comic", source_language="zh")
    p1, p2 = _page(did, 0), _page(did, 1)

    def detect(*a, **k):
        raise RuntimeError("boom sk-abcdefghijklmnop1234")
    monkeypatch.setattr(scanlate, "detect_and_ocr_page", detect)
    with pytest.raises(RuntimeError) as err:
        run_svc._run_job("j", did, "all", [p1, p2], "mt", _MT(), "auto")
    assert "boom" in str(err.value) and "sk-abcdefghijklmnop1234" not in str(err.value)


def test_a_run_with_one_failed_page_and_one_good_page_still_finishes(harness, monkeypatch):
    did = db.create_drama(title_en="Comic", source_language="zh")
    p1, p2 = _page(did, 0), _page(did, 1)

    def detect(path, lang, page_id=None, **kw):
        if page_id == p1:
            raise RuntimeError("boom")
        return [_region("你好")], []
    monkeypatch.setattr(scanlate, "detect_and_ocr_page", detect)
    run_svc._run_job("j", did, "all", [p1, p2], "mt", _MT(), "auto")
    assert _texts(p2) == {"你好": "Hello"}


def test_a_page_the_engine_answered_blank_is_not_paid_for_again(harness):
    class Blank(_MT):
        def translate_batch(self, lines, context):
            self.calls.extend(lines)
            return ["" for _ in lines]
    did = db.create_drama(title_en="Comic", source_language="zh")
    pid = _page(did, 0)
    db.save_bubbles(pid, [_region("你好")])
    _run_missing(did, [pid], Blank())
    engine = Blank()
    _run_missing(did, [pid], engine)
    assert engine.calls == []


def test_unusable_answers_are_the_echoed_source_and_wordless_symbols():
    from scanlate import scanlate_translate as st
    keyed = {"a": "我知道了", "b": "お前は誰だ", "c": "제목", "d": "标题", "e": "你好", "f": "什么"}
    result = {"a": "我知道了", "b": "Who are you だ", "c": "13<3", "d": "Title", "e": "", "f": "What?"}
    assert sorted(st.unusable_answers(keyed, result)) == ["a", "c"]
    real = {"a": "#1", "b": "<3", "c": "10~11", "d": "1+1=2", "e": "OK", "f": "No.1"}
    assert st.unusable_answers(keyed, real) == []


def test_an_answer_that_is_not_words_is_left_as_drawn_with_a_note(monkeypatch):
    from scanlate import scanlate_translate
    patch_setting(monkeypatch, "scanlate_sfx_gloss", False)
    answers = {"0": "13<3", "1": "Good morning."}
    monkeypatch.setattr(scanlate_translate, "translate_regions_by_id",
                        lambda keyed, engine, drama, **kw: (dict(answers), None))
    notes = []
    regions = [{"x": 0, "y": 0, "w": 50, "h": 20, "kind": "bubble", "skip": False,
                "source_text": "제목", "translated_text": ""},
               {"x": 0, "y": 40, "w": 50, "h": 20, "kind": "bubble", "skip": False,
                "source_text": "안녕", "translated_text": ""}]
    ok, _ = run_svc._translate(regions, object(), "claude", {}, None, "", 1, notes)
    assert ok
    assert [r["translated_text"] for r in regions] == ["", "Good morning."]
    assert any("left as drawn" in n[1] for n in notes)


def test_a_page_whose_every_answer_is_unusable_is_not_paid_for_again(monkeypatch):
    from scanlate import scanlate_translate
    patch_setting(monkeypatch, "scanlate_sfx_gloss", False)
    monkeypatch.setattr(scanlate_translate, "translate_regions_by_id",
                        lambda keyed, engine, drama, **kw: ({"0": "13<3"}, None))
    notes = []
    regions = [{"x": 0, "y": 0, "w": 50, "h": 20, "kind": "bubble", "skip": False,
                "source_text": "제목", "translated_text": ""}]
    run_svc._translate(regions, object(), "claude", {}, None, "", 1, notes)
    page = {"run_notes": json.dumps([{"level": n[0], "message": n[1]} for n in notes])}
    assert not run_svc._read_but_untranslated(regions, page)


def test_a_junk_title_answer_is_asked_again_with_the_picture_and_never_kept(monkeypatch):
    from scanlate import scanlate_translate as st
    bubbles = [{"source_text": "女友達は頼めば", "x": 0, "y": 0, "w": 10, "h": 10}]
    answers = iter(["13<3", "Even a girlfriend will say yes"])
    calls = []

    def fake_picture(by_key, page_image, *a):
        calls.append(sorted(by_key))
        return {k: next(answers) for k in by_key}, ""

    monkeypatch.setattr(st, "_translate_with_page_image", fake_picture)
    monkeypatch.setattr(st, "recheck_source_script", lambda texts, result, *a, **k: (result, []))
    st.translate_page_bubbles(bubbles, object(), {"source_language": "ja"},
                              page_image={"data": b"", "mime": "image/png", "scale": 1.0})
    assert calls == [["0"], ["0"]]
    assert bubbles[0]["translated_text"] == "Even a girlfriend will say yes"


def test_a_junk_answer_that_stays_junk_is_left_blank(monkeypatch):
    from scanlate import scanlate_translate as st
    bubbles = [{"source_text": "女友達は頼めば", "x": 0, "y": 0, "w": 10, "h": 10}]
    monkeypatch.setattr(st, "_translate_with_page_image", lambda by_key, *a: ({k: "13<3" for k in by_key}, ""))
    monkeypatch.setattr(st, "recheck_source_script", lambda texts, result, *a, **k: (result, []))
    st.translate_page_bubbles(bubbles, object(), {"source_language": "ja"},
                              page_image={"data": b"", "mime": "image/png", "scale": 1.0})
    assert bubbles[0]["translated_text"] == ""


def test_a_run_without_the_ml_detector_downloaded_warns_that_the_rougher_one_read_it(monkeypatch):
    monkeypatch.setattr(scanlate_detect, "bubble_ml_weights_cached", lambda: False)
    assert run_svc._detector_note("auto", []) == ("warning", scanlate_detect.ML_MISSING_NOTE)


def test_a_run_reads_with_the_detector_picked_in_settings(harness, monkeypatch):
    did = db.create_drama(title_en="Comic", source_language="ja")
    pid = _page(did, 0)
    seen = []
    monkeypatch.setattr(scanlate, "detect_and_ocr_page",
                        lambda path, lang, page_id=None, **kw: (seen.append(kw["detect_backend"]) or [], []))
    patch_setting(monkeypatch, "scanlate_detector", "koharu_highres")
    run_svc._run_job("j", did, "page", [pid], "mt", _MT(), "auto")
    run_svc._run_job("j", did, "page", [pid], "mt", _MT(), "cv")
    assert seen == ["koharu", "cv"]


def _named_llm(monkeypatch, names=None, cast=None, english="Mira is here."):
    """An engine that answers every region with `english` and reports `names` and `cast`."""
    from engine_backends import llm_tasks
    prompts = []

    def fake(engine, prompt, max_tokens=2000, fallback="[]", usage_cb=None, **kw):
        prompts.append(prompt)
        sent = json.loads(prompt[prompt.index("(JSON):\n") + 8:prompt.index("\n\nReturn ONLY")])
        return json.dumps({"translations": {i["id"]: english for i in sent},
                           "names": names or {}, "cast": cast or {}})
    monkeypatch.setattr(llm_tasks, "call_llm_json", fake)
    patch_setting(monkeypatch, "scanlate_page_image", False)
    patch_setting(monkeypatch, "scanlate_chapter_brief", False)
    return prompts


def _chapter(monkeypatch, did, text="ミラ が いる"):
    pid = _page(did, len(db.list_pages(did)))
    _detect_by_page(monkeypatch, {pid: [_region(text)]})
    return pid


def _title_memory(did):
    with open(os.path.join(db.drama_dir(did), "title_memory.json"), encoding="utf-8") as fh:
        return json.load(fh)


def test_names_and_pronouns_carry_into_the_titles_next_chapter(harness, monkeypatch):
    did = db.create_drama(title_en="Comic", source_language="zh")
    prompts = _named_llm(monkeypatch, names={"ミラ": "Mira"}, cast={"Mira": "she"})
    run_svc._run_job("j", did, "all", [_chapter(monkeypatch, did)], "llm", _LLM(), "auto")
    assert not any("ミラ → Mira" in p for p in prompts)
    prompts.clear()
    run_svc._run_job("j", did, "all", [_chapter(monkeypatch, did)], "llm", _LLM(), "auto")
    assert "ミラ → Mira" in prompts[0] and "Mira: she" in prompts[0]


def test_a_name_the_page_does_not_contain_is_not_kept(harness, monkeypatch):
    did = db.create_drama(title_en="Comic", source_language="zh")
    _named_llm(monkeypatch, names={"ケンジ": "Kenji"}, cast={"Mira": "she"})
    run_svc._run_job("j", did, "all", [_chapter(monkeypatch, did)], "llm", _LLM(), "auto")
    assert _title_memory(did)["names"] == {}


def test_a_glossary_entry_beats_a_learned_spelling(harness, monkeypatch):
    did = db.create_drama(title_en="Comic", source_language="zh")
    prompts = _named_llm(monkeypatch, names={"ミラ": "Mira"}, cast={"Mira": "she"})
    run_svc._run_job("j", did, "all", [_chapter(monkeypatch, did)], "llm", _LLM(), "auto")
    monkeypatch.setattr(run_svc, "load_translation_guide", lambda drama: (
        [{"term_original": "ミラ", "term_translation": "Myra"}], ""))
    prompts.clear()
    run_svc._run_job("j", did, "all", [_chapter(monkeypatch, did)], "llm", _LLM(), "auto")
    # The earlier page's English may still carry the name as context; only the memory's lines go.
    assert "ミラ → Mira" not in prompts[0] and "Mira: she" not in prompts[0]


@pytest.mark.parametrize("content", ["not json {", '{"names": [1], "cast": "x"}', '["x"]'])
def test_a_broken_title_memory_does_not_stop_the_run_and_is_rewritten(harness, monkeypatch, content):
    did = db.create_drama(title_en="Comic", source_language="zh")
    with open(os.path.join(db.drama_dir(did), "title_memory.json"), "w", encoding="utf-8") as fh:
        fh.write(content)
    _named_llm(monkeypatch, names={"ミラ": "Mira"})
    pid = _chapter(monkeypatch, did)
    run_svc._run_job("j", did, "all", [pid], "llm", _LLM(), "auto")
    assert _texts(pid) == {"ミラ が いる": "Mira is here."}
    assert _title_memory(did)["names"] == {"ミラ": "Mira"}


def test_a_cancelled_run_keeps_what_its_earlier_pages_learned(harness, monkeypatch):
    did = db.create_drama(title_en="Comic", source_language="zh")
    _named_llm(monkeypatch, names={"ミラ": "Mira"}, cast={"Mira": "she"})
    p1 = _chapter(monkeypatch, did)
    p2 = _page(did, 1)
    _detect_by_page(monkeypatch, {p1: [_region("ミラ が いる")], p2: [_region("世界")]})

    def cancels_once_the_first_page_is_stored(jid):
        if any(b["translated_text"] for b in db.load_bubbles(p1)):
            raise background_jobs.JobCancelled(jid)
    monkeypatch.setattr(run_svc.render_svc, "check_cancel", cancels_once_the_first_page_is_stored)
    with pytest.raises(background_jobs.JobCancelled):
        run_svc._run_job("j", did, "all", [p1, p2], "llm", _LLM(), "auto")
    assert _title_memory(did) == {"names": {"ミラ": "Mira"}, "cast": {"Mira": {"she": 1}}}


def test_a_replaced_spelling_does_not_come_back_through_the_pronouns(isolated_db):
    did = db.create_drama(title_en="Comic", source_language="zh")
    memory = run_svc._TitleMemory()
    memory.names = {"ミラ": "Mira"}
    memory.cast = {"Mira": {"she": 2}, "Kenji": {"he": 1}}
    block = memory.prompt_block([{"term_original": "ミラ", "term_translation": "Myra"}])
    assert "Mira" not in block and "Kenji: he" in block
    memory.save(did)
    assert run_svc._TitleMemory.load(did).cast["Mira"] == {"she": 2}


class _MiraMT(_MT):
    ENGLISH = {"你好": "Mira is here.", "世界": "The world", "破裂": "shatters"}


def _series_drama(replacements=(("Mira", "Myra"),)):
    sid = db.get_or_create_series("Swaps")
    for find, replace in replacements:
        db.save_word_replacement(sid, find, replace)
    return db.create_drama(title_en="Comic", source_language="zh", series_id=sid)


def test_a_series_word_replacement_swaps_the_english_a_run_writes(harness, monkeypatch):
    did = _series_drama()
    p1 = _page(did, 0)
    db.save_bubbles(p1, [_region("世界", y=50, h=20, translated_text="Mira waves.", locked=True)])
    _detect_by_page(monkeypatch, {p1: [_region("你好"), _region("世界", y=50, h=20)]})
    run_svc._run_job("j", did, "all", [p1], "mt", _MiraMT(), "auto")
    assert _texts(p1)["你好"] == "Myra is here."
    # Typed by hand and not translated again, so it is the person's text and keeps its word.
    assert _texts(p1)["世界"] == "Mira waves."


def test_a_title_with_no_series_keeps_the_engines_english(harness, monkeypatch):
    did = db.create_drama(title_en="Comic", source_language="zh")
    p1 = _page(did, 0)
    _detect_by_page(monkeypatch, {p1: [_region("你好")]})
    run_svc._run_job("j", did, "all", [p1], "mt", _MiraMT(), "auto")
    assert _texts(p1) == {"你好": "Mira is here."}


def test_a_shortened_sign_still_gets_the_series_word_replacement(harness, monkeypatch):
    did = _series_drama()
    p1 = _page(did, 0)
    _detect_by_page(monkeypatch, {p1: [_region("你好", kind="sign")]})
    monkeypatch.setattr(run_svc, "_condense_signs", lambda drama_id, page_id, regions, *a, **k: [
        b.update(translated_text="Mira, here") for b in regions])
    run_svc._run_job("j", did, "all", [p1], "mt", _MiraMT(), "auto")
    assert _texts(p1) == {"你好": "Myra, here"}


def test_the_shortening_step_gets_the_whole_page_to_find_neighbours_in(harness, monkeypatch):
    did = _series_drama()
    p1 = _page(did, 0)
    _detect_by_page(monkeypatch, {p1: [_region("你好", kind="sign"), _region("再见", kind="sign", y=300)]})
    seen = []
    monkeypatch.setattr(run_svc, "_condense_signs", lambda drama_id, page_id, regions, *a, page_bubbles=None, **k:
                        seen.append((regions, page_bubbles)))
    run_svc._run_job("j", did, "all", [p1], "mt", _MiraMT(), "auto")
    regions, page = seen[0]
    assert page is not None and all(any(r is b for b in page) for r in regions)


def test_a_caption_joined_across_the_page_break_gets_the_series_word_replacement(harness, monkeypatch):
    did = _series_drama()
    p1, p2 = _page(did, 0), _page(did, 1)
    _detect_by_page(monkeypatch, {
        p1: [_region("世界", kind="caption", y=PAGE_H - 20, h=20)],
        p2: [_region("破裂", kind="caption", y=0, h=20)]})

    def joined(upper, lower, *a, **k):
        upper["bubbles"][0]["translated_text"] = "Mira stands"
        lower[0]["translated_text"] = "Mira falls"
    monkeypatch.setattr(scanlate, "join_caption_across_pages", joined)
    run_svc._run_job("j", did, "all", [p1, p2], "mt", _MiraMT(), "auto", art_captions=True)
    assert _texts(p1) == {"世界": "Myra stands"} and _texts(p2) == {"破裂": "Myra falls"}


def test_a_page_only_partly_answered_still_gets_the_series_word_replacement(harness, monkeypatch):
    did = _series_drama()
    p1 = _page(did, 0)
    _detect_by_page(monkeypatch, {p1: [_region("你好")]})

    def partly(bubbles, *a, **k):
        bubbles[0]["translated_text"] = "Mira is here."
        return False, None
    monkeypatch.setattr(run_svc, "_translate", partly)
    run_svc._run_job("j", did, "all", [p1], "mt", _MiraMT(), "auto")
    assert _texts(p1) == {"你好": "Myra is here."}


def test_a_learned_spelling_of_an_off_page_glossary_term_stays_out(harness, monkeypatch):
    did = db.create_drama(title_en="Comic", source_language="zh")
    prompts = _named_llm(monkeypatch, names={"ミラ": "Mira"})
    run_svc._run_job("j", did, "all", [_chapter(monkeypatch, did)], "llm", _LLM(), "auto")
    monkeypatch.setattr(run_svc, "load_translation_guide", lambda drama: (
        [{"term_original": "ミラ", "term_translation": "Myra"}], ""))
    prompts.clear()
    run_svc._run_job("j", did, "all", [_chapter(monkeypatch, did, "元気")], "llm", _LLM(), "auto")
    assert "ミラ → Mira" not in prompts[0] and "Myra" not in prompts[0]


LOOPED = "I'm sorry. " * 30


def test_a_looping_answer_is_unusable():
    from scanlate import scanlate_translate as st
    assert st.unusable_answers({"a": "对不起"}, {"a": LOOPED}) == ["a"]


@pytest.mark.parametrize("second,shown", [("Sorry.", "Sorry."), (LOOPED, "")])
def test_a_looping_answer_is_asked_again_once_with_the_picture(monkeypatch, second, shown):
    from scanlate import scanlate_translate
    answers = [LOOPED, second]
    calls = []

    def with_image(regions, image, mime, engine, drama_meta, **kwargs):
        calls.append(regions)
        return {regions[0]["id"]: answers[len(calls) - 1]}, "ctx"
    monkeypatch.setattr(scanlate_translate, "translate_regions_with_image", with_image)
    bubbles = [_region("对不起")]
    scanlate_translate.translate_page_bubbles(
        bubbles, _LLM(), {}, page_image={"data": b"jpg", "mime": "image/jpeg", "scale": 1.0})
    assert len(calls) == 2 and bubbles[0]["translated_text"] == shown


def test_a_runs_looping_answer_is_left_as_drawn_with_a_note(harness, monkeypatch):
    did = db.create_drama(title_en="Comic", source_language="zh")
    _named_llm(monkeypatch, english=LOOPED)
    pid = _chapter(monkeypatch, did, "对不起")
    run_svc._run_job("j", did, "all", [pid], "llm", _LLM(), "auto")
    assert _texts(pid) == {"对不起": ""}
    notes = " ".join(n["message"] for n in run_svc.pages_svc.parse_notes(db.get_page(pid).get("run_notes")))
    assert "one phrase repeated over and over" in notes


@pytest.fixture
def results(monkeypatch):
    stored = {}
    monkeypatch.setattr(background_jobs, "set_result", stored.__setitem__)
    return stored


def test_a_translate_run_that_left_pages_out_finishes_with_problems(harness, results, monkeypatch):
    did = db.create_drama(title_en="Comic", source_language="zh")
    pages = [_page(did, i) for i in range(3)]

    def detect(path, lang, page_id=None, **kw):
        if page_id == pages[1]:
            raise RuntimeError("unreadable page")
        return [_region("破裂" if page_id == pages[2] else "你好")], []
    monkeypatch.setattr(scanlate, "detect_and_ocr_page", detect)

    class Refuses(_MT):
        def translate_batch(self, lines, context):
            if "破裂" in lines:
                raise RuntimeError("refused")
            return super().translate_batch(lines, context)

    run_svc._run_job("j", did, "all", pages, "mt", Refuses(), "auto")
    assert job_results.derive_outcome("done", None, job_results.project_result(results["j"])) == (
        "partial", "2 pages left out (pages 2, 3). See the page notes.")


def test_an_export_that_left_a_page_out_finishes_with_problems(harness, results, monkeypatch):
    did = db.create_drama(title_en="Comic", source_language="zh")
    pages = [_page(did, i) for i in range(2)]

    def typeset(drama_id, page, cancel_check):
        if page["id"] == pages[1]:
            raise RuntimeError("cannot draw")
        return None, 0
    monkeypatch.setattr(run_svc.render_svc, "_typeset_for_export", typeset)
    run_svc.render_svc._export_job("j", did, ["zip"])
    assert job_results.derive_outcome("done", None, job_results.project_result(results["j"])) == (
        "partial", "1 page left out (page 2). See the page notes.")


def test_the_bell_says_how_many_pages_a_comic_job_left_out(isolated_db):
    def job():
        background_jobs.set_result("scanlate_1", {"left_out_count": 1, "left_out_pages": [2]})

    assert job_launch.start_job("scanlate_1", job, description="Scanlate export (title 1)", line_fields=())
    wait_for_job("scanlate_1")

    def bell():
        return [n["text"] for n in notification_service.list_recent() if n["job_id"] == "scanlate_1"]
    until = time.monotonic() + 5
    while not bell() and time.monotonic() < until:
        time.sleep(0.01)                        # the bell is told just after the job reads done
    assert bell()[-1].startswith("Finished with errors: Scanlate export")
    assert bell()[-1].endswith("1 page left out (page 2). See the page notes.")
