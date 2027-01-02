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

    changed = scanlate_condense.condense_long_signs(bubbles, lambda b: sizes.get(id(b)), ask)
    assert changed == [bubbles[0]]
    assert list(asked) == ["0"]
    assert bubbles[0]["translated_text"] == "Trains stopped"
    assert bubbles[1]["translated_text"] == "Closed"
    assert bubbles[2]["translated_text"].startswith("A long line")
    assert bubbles[3]["translated_text"].startswith("Skipped")


def test_the_budget_follows_the_size_the_text_was_set_at():
    bubbles = _signs()[:1]
    asked = {}
    scanlate_condense.condense_long_signs(bubbles, lambda b: 9, lambda wanted: asked.update(wanted) or {})
    text, limit = asked["0"]
    assert limit == int(len(text) * (9 / 13) ** 2)


def test_a_short_sound_word_on_a_small_band_is_not_sent_for_shortening():
    bubbles = [{"kind": "sign", "translated_text": "Grrr..."}]
    asked = []
    scanlate_condense.condense_long_signs(bubbles, lambda b: 9, lambda wanted: asked.append(wanted) or {})
    assert asked == []


def test_an_answer_that_is_longer_empty_or_for_another_key_is_ignored():
    for answer in ({"0": "x" * 200}, {"0": "  "}, {"5": "Short"}, {"0": 7}, None):
        bubbles = _signs()[:1]
        original = bubbles[0]["translated_text"]
        scanlate_condense.condense_long_signs(bubbles, lambda b: 9, lambda wanted: answer)
        assert bubbles[0]["translated_text"] == original


def test_a_sign_with_no_band_to_fit_is_left_alone():
    bubbles = _signs()[:1]
    asked = []
    scanlate_condense.condense_long_signs(bubbles, lambda b: None, lambda wanted: asked.append(wanted) or {})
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


@pytest.mark.comic_face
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


def test_only_speech_that_overflows_is_trimmed():
    bubbles = [*_signs(), {"kind": "bubble", "translated_text": "Another long line, but this one fits its balloon."},
               {"kind": "bubble", "translated_text": "A long line that is not lettered at all.", "skip": True}]
    asked, overflowing = {}, [{0, 2, 5}, set()]
    changed = scanlate_condense.trim_overflowing_speech(
        bubbles, lambda: overflowing.pop(0),
        lambda wanted: asked.update(wanted) or {"2": "A long line of dialogue, not on a sign."})
    assert changed == [bubbles[2]] and list(asked) == ["2"]
    text, limit = asked["2"]
    assert 0.6 * len(text) < limit < 0.75 * len(text)


def test_a_balloon_prompt_names_balloons_and_the_speaker(monkeypatch):
    seen = {}
    monkeypatch.setattr("engine_backends.llm_tasks.call_llm_json",
                        lambda engine, prompt, **k: seen.update(prompt=prompt) or None)
    scanlate_condense.ask_for_shorter(object(), "Korean", {"0": ("A long line of dialogue", 12)}, kind="bubble")
    assert "speech balloons" in seen["prompt"] and "the speaker" in seen["prompt"]


def test_the_run_shortens_a_cramped_balloon_and_says_so(monkeypatch):
    from scanlate import scanlate_page_decode
    from services import scanlate_run_service as run
    monkeypatch.setattr(run.db, "get_page", lambda *a, **k: {})
    monkeypatch.setattr(run.render_svc, "original_path", lambda *a, **k: "page.png")
    monkeypatch.setattr(run.render_svc, "_custom_fonts", lambda drama_id: {})
    monkeypatch.setattr(scanlate_page_decode, "decode_page", lambda path: object())
    monkeypatch.setattr(scanlate_render, "balloons_that_overflow", lambda *a, **k: {0})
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
    monkeypatch.setattr(scanlate_render, "balloons_that_overflow", lambda *a, **k: {0})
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


def test_a_balloon_text_that_still_runs_out_is_trimmed_once_more_and_never_under_the_least_share():
    line = "I really never wanted to see you walk away from all of this again."
    first = "I never wanted to see you walk away from all this again."
    second = "I never wanted to see you leave this again."
    for answer, kept in ((second, second), ("Never leave again.", first)):
        bubbles, asked, answers = [{"kind": "bubble", "translated_text": line}], [], [first, answer]
        changed = scanlate_condense.trim_overflowing_speech(
            bubbles, lambda: {0}, lambda wanted: asked.append(wanted) or {"0": answers.pop(0)})
        assert [a["0"][0] for a in asked] == [line, first]
        assert 0.6 * len(line) < asked[1]["0"][1] < asked[0]["0"][1]
        assert changed == bubbles and bubbles[0]["translated_text"] == kept


def test_a_balloon_that_holds_the_first_trim_is_not_asked_for_again():
    bubbles = [{"kind": "bubble",
                "translated_text": "I really never wanted to see you walk away from all of this again."}]
    asked, overflowing = [], [{0}, set()]
    scanlate_condense.trim_overflowing_speech(
        bubbles, lambda: overflowing.pop(0),
        lambda wanted: asked.append(wanted) or {"0": "I never wanted to see you walk away from all this again."})
    assert len(asked) == 1


def test_a_balloon_answer_that_cuts_more_than_a_trim_keeps_the_full_text():
    line = "So, what's the deal with the Manticores at the pass?"
    bubbles = [{"kind": "bubble", "translated_text": line}]
    changed = scanlate_condense.trim_overflowing_speech(
        bubbles, lambda: {0}, lambda wanted: {"0": "Manticores at the pass?"})
    assert changed == [] and bubbles[0]["translated_text"] == line


def _overflowing(tmp_path, page, regions):
    cv2 = pytest.importorskip("cv2")
    path = str(tmp_path / "page.png")
    cv2.imwrite(path, page)
    return scanlate_render.balloons_that_overflow(path, regions)


def test_a_balloon_keeps_the_full_line_when_it_fits_only_small(tmp_path):
    cv2 = pytest.importorskip("cv2")
    page = np.full((400, 400), 255, np.uint8)
    cv2.ellipse(page, (200, 200), (45, 35), 0, 0, 360, 0, 2)
    box = {"x": 150, "y": 160, "w": 100, "h": 80, "kind": "bubble", "kind_rule": "outline", "font_size": 20}
    small = {**box, "translated_text": "Wouldn't you rather wait for the ferry there?"}
    endless = {**small, "translated_text": small["translated_text"] * 6}
    assert _overflowing(tmp_path, page, [small]) == set()
    assert _overflowing(tmp_path, page, [endless]) == {0}


def test_floating_text_overflows_only_where_no_blank_paper_makes_room(tmp_path):
    """The finder's box hugs the original's column of letters, and the letters stand on the page when it is measured."""
    line = "Which door did you want me to open now?"
    page = np.full((400, 400), 255, np.uint8)
    page[150:250:12, 192:206] = 0
    region = {"x": 190, "y": 148, "w": 18, "h": 104, "kind": "bubble", "kind_rule": "light", "font_size": 14,
              "translated_text": line}
    assert _overflowing(tmp_path, page, [region]) == set()
    page[:, :186], page[:, 212:] = 60, 60
    assert _overflowing(tmp_path, page, [region]) == {0}


def test_the_place_in_the_list_is_named_and_no_sign_or_skipped_text_is(tmp_path):
    endless = "Wouldn't you rather wait for the ferry over there than stand here in rain? " * 4
    box = {"x": 150, "y": 160, "w": 60, "h": 40, "font_size": 20, "translated_text": endless, "id": 77}
    regions = [{**box, "kind": "bubble", "skip": True}, {**box, "x": 20, "kind": "sign"}, {**box, "kind": "bubble"}]
    assert _overflowing(tmp_path, np.full((400, 400), 128, np.uint8), regions) == {2}


def test_a_page_of_roomy_balloons_is_not_opened():
    roomy = {"x": 0, "y": 0, "w": 300, "h": 200, "kind": "bubble", "translated_text": "Huh?"}
    assert scanlate_render.balloons_that_overflow("no such file.png", [roomy]) == set()


@pytest.mark.parametrize("line, size, angle, named", [
    ((20, 20, 60, 10), 14, 0.0, False),
    ((17, 20, 60, 10), 14, 0.0, False),     # a slanted letter's edge
    ((10, 20, 60, 10), 14, 0.0, True),
    ((20, 20, 60, 10), scanlate_tuning.TYPESET_SMALLEST_PX - 1, 0.0, True),
    ((10, 20, 60, 10), 14, 12.0, False),    # reported level, so its lines say nothing about where it is drawn
])
def test_what_counts_as_running_out_of_the_room(line, size, angle, named):
    lines = [dict(zip("xywh", line))]
    assert scanlate_render._overflows({"x": 20, "y": 15, "w": 60, "h": 40},
                                      {"size": size, "angle": angle, "lines": lines}) is named


def test_the_originals_letters_take_no_room_from_the_english_that_is_measured(monkeypatch, tmp_path):
    page = np.full((400, 400), 255, np.uint8)
    page[150:250:12, 192:206] = 0
    seen = []
    monkeypatch.setattr(scanlate_render, "_letter_page", lambda picture, *a, **k: seen.append(np.asarray(picture)))
    _overflowing(tmp_path, page, [{"x": 190, "y": 148, "w": 18, "h": 104, "kind": "bubble", "font_size": 14,
                                   "translated_text": "Which door did you want me to open now?"}])
    assert (seen[0] == 255).all()


def test_speech_drawn_over_the_outline_of_its_balloon_overflows_though_it_stays_in_its_box(monkeypatch, tmp_path):
    """What fits at no size in a balloon's shape is set in its box instead, corners and all."""
    box = {"x": 100, "y": 150, "w": 200, "h": 60, "kind": "bubble", "kind_rule": "detector",
           "translated_text": "Which door did you want? " * 4}
    room = np.zeros((60, 200), bool)
    room[:, 80:120] = True
    lines = [{"text": "", "x": 110, "y": y, "w": 180, "h": 12} for y in (160, 180)]

    def letter(picture, path, found, *a, lettered, **k):
        for n in lines:
            picture.paste((0, 0, 0), (n["x"], n["y"], n["x"] + n["w"], n["y"] + n["h"]))
        lettered.extend({"region": b, "box": b, "room": room, "report": {"size": 14, "lines": lines}}
                        for b in found.balloons)
    monkeypatch.setattr(scanlate_render, "_letter_page", letter)
    page = np.full((400, 400), 255, np.uint8)
    assert _overflowing(tmp_path, page, [box]) == {0}
    assert _overflowing(tmp_path, page, [{**box, "kind_rule": "light"}]) == set()
    room[:] = True
    assert _overflowing(tmp_path, page, [box]) == set()


def test_surroundings_are_the_source_and_the_nearest_lettered_english_each_side():
    bubbles = [{"translated_text": "Before."}, {"skip": True, "translated_text": "Stamp"},
               {"translated_text": "Despite how I look,", "source_text": "こう見えて"},
               {"translated_text": ""}, {"translated_text": "After."}]
    assert scanlate_condense.surroundings(bubbles, ["2"]) == {
        "2": {"source": "こう見えて", "before": "Before.", "after": "After."}}
    assert scanlate_condense.surroundings(bubbles, ["0"])["0"]["before"] == ""


def test_the_model_sees_the_source_and_neighbours_only_when_they_are_given(monkeypatch):
    prompts = []
    monkeypatch.setattr("engine_backends.llm_tasks.call_llm_json",
                        lambda engine, prompt, **k: prompts.append(prompt) or '{"shortened": {}}')
    wanted = {"0": ("Despite how I look,", 12)}
    scanlate_condense.ask_for_shorter(object(), "Japanese", wanted, kind="bubble")
    scanlate_condense.ask_for_shorter(object(), "Japanese", wanted, kind="bubble", around={
        "0": {"source": "こう見えて", "before": "Hey.", "after": "I train in Aikido."}})
    assert "source_text" not in prompts[0] and "line_before" not in prompts[0]
    assert "こう見えて" in prompts[1] and "I train in Aikido." in prompts[1] and "line_before" in prompts[1]


def test_a_neighbour_kept_from_an_earlier_run_is_seen_through_the_whole_page_list():
    kept = {"translated_text": "Kept from an earlier run."}
    new = {"translated_text": "Despite how I look,", "source_text": "こう見えて"}
    out = scanlate_condense.surroundings([new], ["0"], page=[kept, new])
    assert out["0"]["before"] == "Kept from an earlier run." and out["0"]["after"] == ""


def test_the_run_gives_a_balloon_its_source_and_the_neighbour_kept_from_an_earlier_run(monkeypatch):
    from scanlate import scanlate_page_decode
    from services import scanlate_run_service as run
    monkeypatch.setattr(run.db, "get_page", lambda *a, **k: {})
    monkeypatch.setattr(run.render_svc, "original_path", lambda *a, **k: "page.png")
    monkeypatch.setattr(run.render_svc, "_custom_fonts", lambda drama_id: {})
    monkeypatch.setattr(scanlate_page_decode, "decode_page", lambda path: object())
    monkeypatch.setattr(scanlate_render, "balloons_that_overflow", lambda *a, **k: {0})
    seen = []
    monkeypatch.setattr(scanlate_condense, "ask_for_shorter",
                        lambda engine, source, wanted, usage, kind="sign", around=None: seen.append(around) or {})
    kept = {"kind": "bubble", "translated_text": "Kept from an earlier run."}
    new = {"kind": "bubble", "source_text": "好きだから怖いのよ", "translated_text": "It's scary because I love it, you know?"}
    run._condense_signs(1, 2, [new], object(), "claude", {"source_language": "ja"}, [], page_bubbles=[kept, new])
    assert seen[0]["0"] == {"source": "好きだから怖いのよ", "before": "Kept from an earlier run.", "after": ""}


def test_without_the_page_list_a_copied_region_has_no_neighbours_and_nothing_fails():
    page = [{"translated_text": "Before."}, {"translated_text": "Line", "source_text": "x"}]
    copy_of_second = dict(page[1])
    assert scanlate_condense.surroundings([copy_of_second], ["0"], page=page)["0"] == {
        "source": "x", "before": "", "after": ""}


def test_the_prompt_forbids_the_losses_the_owner_marked(monkeypatch):
    prompts = []
    monkeypatch.setattr("engine_backends.llm_tasks.call_llm_json",
                        lambda engine, prompt, **k: prompts.append(prompt) or '{"shortened": {}}')
    scanlate_condense.ask_for_shorter(object(), "Japanese", {"0": ("It's scary because I love it!", 20)},
                                      kind="bubble", around={"0": {"source": "好きだから怖いのよ", "before": "", "after": ""}})
    for rule in ("Only these may be cut", "the question word", "return it unchanged"):
        assert rule in prompts[0]


def _answers_then_check(monkeypatch, shortened, checked):
    replies = iter([shortened, checked])
    monkeypatch.setattr("engine_backends.llm_tasks.call_llm_json", lambda engine, prompt, **k: next(replies))


def test_an_answer_the_check_says_lost_something_is_not_used(monkeypatch):
    wanted = {"0": ("Especially where many people leave behind strong memories...", 40),
              "1": ("It's scary because I love it!", 20)}
    around = {k: {"source": "x", "before": "", "after": ""} for k in wanted}
    _answers_then_check(monkeypatch,
                        '{"shortened": {"0": "Especially in places with strong memories...", "1": "I love it, so it\'s scary!"}}',
                        '{"checked": {"0": "lose", "1": "keep"}}')
    out = scanlate_condense.ask_for_shorter(object(), "Japanese", wanted, kind="bubble", around=around)
    assert out == {"1": "I love it, so it's scary!"}


def test_an_unreadable_check_keeps_every_line_in_full(monkeypatch):
    wanted = {"0": ("Despite how I look,", 12)}
    around = {"0": {"source": "x", "before": "", "after": ""}}
    for check in (None, "sorry", '{"checked": ["keep"]}', '{"checked": {"0": "maybe"}}'):
        _answers_then_check(monkeypatch, '{"shortened": {"0": "Despite looks,"}}', check)
        assert scanlate_condense.ask_for_shorter(object(), "Japanese", wanted, kind="bubble", around=around) == {}


def test_without_the_source_there_is_no_second_request(monkeypatch):
    calls = []
    monkeypatch.setattr("engine_backends.llm_tasks.call_llm_json",
                        lambda engine, prompt, **k: calls.append(prompt) or '{"shortened": {"0": "Closed"}}')
    assert scanlate_condense.ask_for_shorter(object(), "Chinese", {"0": ("Closed today", 8)}) == {"0": "Closed"}
    assert len(calls) == 1


def test_the_check_names_the_comics_own_source_language(monkeypatch):
    prompts = []
    replies = iter(['{"shortened": {"0": "I love it, so it\'s scary!"}}', '{"checked": {"0": "keep"}}'])
    monkeypatch.setattr("engine_backends.llm_tasks.call_llm_json",
                        lambda engine, prompt, **k: prompts.append(prompt) or next(replies))
    scanlate_condense.ask_for_shorter(object(), "Korean", {"0": ("It's scary because I love it!", 20)},
                                      kind="bubble", around={"0": {"source": "좋아서 무서워", "before": "", "after": ""}})
    assert "Korean source" in prompts[1] and "Japanese" not in prompts[1] and '"source": "좋아서 무서워"' in prompts[1]
