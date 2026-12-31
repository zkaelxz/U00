"""Condensing a sign's English when it is too long for the band it sits on."""
import numpy as np
import pytest

from scanlate import scanlate_condense
from scanlate import scanlate_render, scanlate_tuning
def _signs():
    return [{"kind": "sign", "translated_text": "Traffic is jammed. All AB line trains have stopped running."},
            {"kind": "sign", "translated_text": "Closed"},
            {"kind": "bubble", "translated_text": "A long line of dialogue that is not on a sign at all."},
            {"kind": "sign", "translated_text": "Skipped sign text that is far too long", "skip": True}]


def test_only_a_sign_set_below_the_readable_size_is_shortened():
    bubbles = _signs()
    sizes = {id(bubbles[0]): 9, id(bubbles[1]): 16}
    asked = {}

    def ask(wanted):
        asked.update(wanted)
        return {k: "Trains stopped" for k in wanted}

    changed = scanlate_condense.condense_long_texts(bubbles, lambda b: sizes.get(id(b)), ask)
    assert changed == [bubbles[0]]
    assert list(asked) == ["0"]
    assert bubbles[0]["translated_text"] == "Trains stopped"
    assert bubbles[1]["translated_text"] == "Closed"
    assert bubbles[2]["translated_text"].startswith("A long line")
    assert bubbles[3]["translated_text"].startswith("Skipped")


def test_the_budget_follows_the_size_the_text_was_set_at():
    bubbles = _signs()[:1]
    asked = {}
    scanlate_condense.condense_long_texts(bubbles, lambda b: 9, lambda wanted: asked.update(wanted) or {})
    text, limit = asked["0"]
    assert limit == int(len(text) * (9 / 13) ** 2)


def test_a_short_sound_word_on_a_small_band_is_not_sent_for_shortening():
    bubbles = [{"kind": "sign", "translated_text": "Grrr..."}]
    asked = []
    scanlate_condense.condense_long_texts(bubbles, lambda b: 9, lambda wanted: asked.append(wanted) or {})
    assert asked == []


def test_an_answer_that_is_longer_empty_or_for_another_key_is_ignored():
    for answer in ({"0": "x" * 200}, {"0": "  "}, {"5": "Short"}, {"0": 7}, None):
        bubbles = _signs()[:1]
        original = bubbles[0]["translated_text"]
        scanlate_condense.condense_long_texts(bubbles, lambda b: 9, lambda wanted: answer)
        assert bubbles[0]["translated_text"] == original


def test_a_sign_with_no_band_to_fit_is_left_alone():
    bubbles = _signs()[:1]
    asked = []
    scanlate_condense.condense_long_texts(bubbles, lambda b: None, lambda wanted: asked.append(wanted) or {})
    assert asked == []


def test_the_answer_is_matched_by_key_from_the_engine_reply(monkeypatch):
    reply = '```json\n{"shortened": {"1": "Trains stopped", "0": "Closed"}}\n```'
    monkeypatch.setattr("engine_backends.llm_tasks.call_llm_json", lambda *a, **k: reply)
    out = scanlate_condense.ask_for_shorter(object(), "Chinese", {"0": ("Closed today", 8), "1": ("Trains are stopped", 12)})
    assert out == {"0": "Closed", "1": "Trains stopped"}


def test_an_unreadable_engine_reply_gives_no_answer(monkeypatch):
    for reply in (None, "sorry", '{"other": 1}', '{"shortened": ["a"]}'):
        monkeypatch.setattr("engine_backends.llm_tasks.call_llm_json", lambda *a, reply=reply, **k: reply)
        assert scanlate_condense.ask_for_shorter(object(), "Chinese", {"0": ("Closed today", 8)}) == {}


def test_a_long_text_on_a_one_line_band_is_set_smaller_than_a_short_one():
    cv2 = pytest.importorskip("cv2")
    from tests.test_scanlate_layout_fixes import _band_over_art_page
    page, _band, _glyphs = _band_over_art_page()
    bgr = cv2.cvtColor(page, cv2.COLOR_GRAY2BGR)
    box = {"x": 0, "y": 40, "w": 400, "h": 140, "kind": "sign"}
    short = scanlate_render.sign_fitted_size(bgr, box, "Closed")
    long = scanlate_render.sign_fitted_size(
        bgr, box, "Traffic congestion on both lines, service suspended until further notice, so please plan another route")
    assert short is not None and long is not None
    assert long < short


def test_a_sentence_on_a_band_is_measured_in_the_capitals_it_is_drawn_in(monkeypatch):
    band = (np.ones((50, 500), bool), 0.0, 30)
    monkeypatch.setattr(scanlate_render, "sign_text_line", lambda page, box: band)
    line = "Why is she crying like that all of a sudden, did something happen while we were gone?"
    box = {"x": 0, "y": 0, "w": 500, "h": 50, "kind": "sign", "language": "ko"}
    sentence = {**box, "kind_rule": "wordy_sfx"}
    capitals = scanlate_render.sign_fitted_size(None, box, line.upper())
    assert scanlate_render.sign_fitted_size(None, sentence, line) == capitals
    assert capitals < scanlate_render.sign_fitted_size(None, box, line)


def test_a_sign_without_a_band_has_no_fitted_size():
    pytest.importorskip("cv2")
    page = np.full((100, 200, 3), 255, np.uint8)
    assert scanlate_render.sign_fitted_size(page, {"x": 0, "y": 0, "w": 200, "h": 100}, "Closed") is None


def test_the_run_shortens_a_long_sign_and_says_so(monkeypatch):
    from scanlate import scanlate_page_decode
    from services import scanlate_run_service as run
    monkeypatch.setattr(run.db, "get_page", lambda *a, **k: {})
    monkeypatch.setattr(run.render_svc, "original_path", lambda *a, **k: "page.png")
    monkeypatch.setattr(run.render_svc, "_custom_fonts", lambda drama_id: {})
    monkeypatch.setattr(scanlate_page_decode, "decode_page", lambda path: object())
    monkeypatch.setattr(scanlate_render, "sign_fitted_size", lambda page, b, text, fonts: 9)
    monkeypatch.setattr(scanlate_condense, "ask_for_shorter", lambda *a, **k: {"0": "Trains stopped"})
    bubbles = [{"kind": "sign", "translated_text": "Traffic is jammed. All AB line trains have stopped."}]
    notes = []
    run._condense_signs(1, 2, bubbles, object(), "claude", {"source_language": "zh"}, notes)
    assert bubbles[0]["translated_text"] == "Trains stopped"
    assert "shortened" in notes[0][1]


def test_a_page_that_cannot_be_read_keeps_the_full_translation(monkeypatch):
    from services import scanlate_run_service as run
    monkeypatch.setattr(run.db, "get_page", lambda *a, **k: {})
    monkeypatch.setattr(run.render_svc, "original_path", lambda *a, **k: (_ for _ in ()).throw(OSError("gone")))
    bubbles = [{"kind": "sign", "translated_text": "Traffic is jammed."}]
    notes = []
    run._condense_signs(1, 2, bubbles, object(), "claude", {}, notes)
    assert bubbles[0]["translated_text"] == "Traffic is jammed." and notes == []


def test_the_reply_is_allowed_room_for_the_whole_json_even_for_one_sign(monkeypatch):
    seen = {}

    def fake(engine, prompt, max_tokens, **kwargs):
        seen["max_tokens"] = max_tokens
        return '{"shortened": {"0": "Closed"}}'

    monkeypatch.setattr("engine_backends.llm_tasks.call_llm_json", fake)
    scanlate_condense.ask_for_shorter(object(), "Chinese", {"0": ("Closed today", 8)})
    assert seen["max_tokens"] >= 1500        # a 400-token cap cut one sign's answer off on a real engine


def test_only_the_english_a_translation_call_wrote_is_up_for_shortening():
    from services import scanlate_run_service as run
    typed_by_hand = {"kind": "sign", "translated_text": "Typed by hand, kept from an earlier run"}
    translated = {"kind": "sign", "source_text": "交通阻塞", "translated_text": None}
    before = [b.get("translated_text") for b in (typed_by_hand, translated)]
    translated["translated_text"] = "Traffic is jammed."
    assert run._translated_since([typed_by_hand, translated], before) == [translated]


def test_only_a_balloon_is_shortened_when_asked_for_balloons():
    bubbles = _signs()
    sizes = {id(bubbles[0]): 9, id(bubbles[2]): 12}
    asked = {}
    changed = scanlate_condense.condense_long_texts(
        bubbles, lambda b: sizes.get(id(b)), lambda wanted: asked.update(wanted) or {"2": "A long line of dialogue, not on a sign."}, "bubble")
    assert changed == [bubbles[2]] and list(asked) == ["2"]
    assert bubbles[0]["translated_text"].startswith("Traffic")


def test_a_balloon_prompt_names_balloons_and_the_speaker(monkeypatch):
    seen = {}
    monkeypatch.setattr("engine_backends.llm_tasks.call_llm_json",
                        lambda engine, prompt, **k: seen.update(prompt=prompt) or None)
    scanlate_condense.ask_for_shorter(object(), "Korean", {"0": ("A long line of dialogue", 12)}, kind="bubble")
    assert "speech balloons" in seen["prompt"] and "the speaker" in seen["prompt"]


def _small_balloon(cv2):
    page = np.full((400, 400), 255, np.uint8)
    cv2.ellipse(page, (200, 200), (45, 35), 0, 0, 360, 0, 2)
    return page, {"x": 150, "y": 160, "w": 100, "h": 80, "kind": "bubble", "font_size": 20}


def test_a_small_balloon_with_a_long_line_is_measured_below_the_readable_size():
    cv2 = pytest.importorskip("cv2")
    page, box = _small_balloon(cv2)
    long_line = "Wouldn't you be able to show your talent more in a sports club than here?"
    size = scanlate_render.balloon_fitted_size("unused", page, box, long_line)
    assert size is not None and size < scanlate_tuning.TYPESET_COMFORT_PX
    assert scanlate_render.balloon_fitted_size("unused", page, box, "Huh?") is None


def test_a_sign_is_not_measured_as_a_balloon():
    cv2 = pytest.importorskip("cv2")
    page, box = _small_balloon(cv2)
    assert scanlate_render.balloon_fitted_size("unused", page, dict(box, kind="sign"), "x" * 40) is None


def test_the_run_shortens_a_cramped_balloon_and_says_so(monkeypatch):
    from scanlate import scanlate_page_decode
    from services import scanlate_run_service as run
    monkeypatch.setattr(run.db, "get_page", lambda *a, **k: {})
    monkeypatch.setattr(run.render_svc, "original_path", lambda *a, **k: "page.png")
    monkeypatch.setattr(run.render_svc, "_custom_fonts", lambda drama_id: {})
    monkeypatch.setattr(scanlate_page_decode, "decode_page", lambda path: object())
    monkeypatch.setattr(scanlate_page_decode, "page_gray", lambda path, page: object())
    monkeypatch.setattr(scanlate_render, "balloon_fitted_size", lambda *a, **k: 12)
    monkeypatch.setattr(scanlate_condense, "ask_for_shorter", lambda *a, **k: {"0": "Traffic's jammed. All AB trains have stopped."})
    bubbles = [{"kind": "bubble", "translated_text": "Traffic is jammed. All AB line trains have stopped."}]
    notes = []
    run._condense_signs(1, 2, bubbles, object(), "claude", {"source_language": "ko"}, notes)
    assert bubbles[0]["translated_text"] == "Traffic's jammed. All AB trains have stopped."
    assert "balloon" in notes[0][1] and "shortened" in notes[0][1]


def test_a_balloon_trimmed_before_the_second_request_failed_is_still_named(monkeypatch):
    from scanlate import scanlate_page_decode
    from services import scanlate_run_service as run
    monkeypatch.setattr(run.db, "get_page", lambda *a, **k: {})
    monkeypatch.setattr(run.render_svc, "original_path", lambda *a, **k: "page.png")
    monkeypatch.setattr(run.render_svc, "_custom_fonts", lambda drama_id: {})
    monkeypatch.setattr(scanlate_page_decode, "decode_page", lambda path: object())
    monkeypatch.setattr(scanlate_page_decode, "page_gray", lambda path, page: object())
    monkeypatch.setattr(scanlate_render, "balloon_fitted_size",
                        lambda *a, **k: scanlate_tuning.TYPESET_SMALLEST_PX - 1)
    line = "I really never wanted to see you walk away from all of this again."
    trimmed = "I never wanted to see you walk away from this again."
    answers = [{"0": trimmed}]

    def ask(*a, **k):
        if not answers:
            raise RuntimeError("busy")
        return answers.pop()

    monkeypatch.setattr(scanlate_condense, "ask_for_shorter", ask)
    bubbles = [{"kind": "bubble", "translated_text": line}]
    notes = []
    run._condense_signs(1, 2, bubbles, object(), "claude", {"source_language": "ko"}, notes)
    assert bubbles[0]["translated_text"] == trimmed
    assert [text for _level, text in notes if "1 balloon text was shortened" in text]


def test_a_balloon_that_would_need_more_than_a_trim_is_left_at_its_small_size():
    bubbles = [{"kind": "bubble", "translated_text": "So, what's the deal with the Manticores at the pass?"}]
    asked = []
    scanlate_condense.condense_long_texts(bubbles, lambda b: 9, lambda wanted: asked.append(wanted) or {}, "bubble")
    assert asked == []
    scanlate_condense.condense_long_texts(bubbles, lambda b: 12, lambda wanted: asked.append(wanted) or {}, "bubble")
    assert len(asked) == 1 and asked[0]["0"][1] >= 0.6 * len(bubbles[0]["translated_text"])


def test_a_balloon_whose_text_fits_at_no_size_is_trimmed_as_far_as_allowed():
    line = "So, what's the deal with the Manticores at the pass?"
    bubbles, asked = [{"kind": "bubble", "translated_text": line}], []
    changed = scanlate_condense.condense_long_texts(
        bubbles, lambda b: scanlate_tuning.TYPESET_SMALLEST_PX - 1,
        lambda wanted: asked.append(wanted) or {"0": "What's the deal with the Manticores?"}, "bubble")
    assert 0.6 * len(line) < asked[0]["0"][1] < 0.75 * len(line)
    assert changed == bubbles and bubbles[0]["translated_text"] == "What's the deal with the Manticores?"


def test_a_balloon_text_that_still_runs_out_is_trimmed_once_more_and_never_under_the_least_share():
    line = "So, what's the deal with the Manticores at the pass?"
    first, second = "So what's the deal with the Manticores up there?", "What's the deal with the Manticores?"
    for last, kept in ((second, second), ("Manticores?", first)):
        bubbles, asked, answers = [{"kind": "bubble", "translated_text": line}], [], [first, last]
        changed = scanlate_condense.condense_long_texts(
            bubbles, lambda b: scanlate_tuning.TYPESET_SMALLEST_PX - 1,
            lambda wanted: asked.append(wanted) or {"0": answers[len(asked) - 1]}, "bubble")
        assert [a["0"][0] for a in asked] == [line, first]
        assert 0.6 * len(line) < asked[1]["0"][1] < asked[0]["0"][1]
        assert changed == bubbles and bubbles[0]["translated_text"] == kept


def test_floating_text_without_an_outline_is_shortened_only_when_it_runs_out_of_its_box():
    pytest.importorskip("cv2")
    page = np.full((400, 400), 128, np.uint8)
    line = "Which side am I supposed to take here?"
    sizes = [scanlate_render.balloon_fitted_size("unused", page, {
        "x": 150, "y": 160, "w": w, "h": h, "kind": "bubble", "kind_rule": "light", "font_size": 14}, line)
        for w, h in ((26, 60), (216, 44), (96, 100))]
    assert sizes == [scanlate_tuning.TYPESET_SMALLEST_PX - 1, None, None]


def test_a_balloon_answer_that_cuts_more_than_a_trim_keeps_the_full_text():
    line = "So, what's the deal with the Manticores at the pass?"
    bubbles = [{"kind": "bubble", "translated_text": line}]
    changed = scanlate_condense.condense_long_texts(
        bubbles, lambda b: 12, lambda wanted: {"0": "Manticores at the pass?"}, "bubble")
    assert changed == [] and bubbles[0]["translated_text"] == line


def test_a_balloon_still_crowded_at_the_comfortable_size_is_measured_below_it(monkeypatch):
    cv2 = pytest.importorskip("cv2")
    from PIL import ImageFont
    page, box = _small_balloon(cv2)
    line = "Wouldn't you be able to show your talent more in a sports club than here?"
    comfort = scanlate_tuning.TYPESET_COMFORT_PX
    laid = (ImageFont.load_default(comfort), [("a", 0, 10, 0)])
    monkeypatch.setattr(scanlate_render, "_layout_balloon_text", lambda *a, **k: laid)
    monkeypatch.setattr(scanlate_render, "_ink_share", lambda *a, **k: 0.9)
    crowded = scanlate_render.balloon_fitted_size("unused", page, box, line)
    # The budget the shortening asks for is the share that sits well: len * (size / comfort) ** 2.
    assert crowded == int(comfort * (scanlate_tuning.TYPESET_MAX_FILL / 0.9) ** 0.5) < comfort
    monkeypatch.setattr(scanlate_render, "_ink_share", lambda *a, **k: 0.3)
    assert scanlate_render.balloon_fitted_size("unused", page, box, line) == comfort
