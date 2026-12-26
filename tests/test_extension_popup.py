"""extension/popup.js: the result line must show how many pages were captured,
sent, received and stored, and name failures, so a mismatch is visible. Run in
Node with a stub DOM."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

HARNESS = Path(__file__).resolve().parent / "js" / "extension_harness.mjs"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")


def _node(kind, argument):
    out = subprocess.run(["node", str(HARNESS), kind, argument],
                         capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


def js(expression):
    return _node("popup_expression", expression)


def summary(data, store=True, drama=True):
    return js(f"summarizeCapture({json.dumps(data)}, {json.dumps({'store': store, 'dramaId': 5 if drama else None})})")


def pages(n):
    return [{"key": f"k{i}", "notes": []} for i in range(n)]


def test_a_clean_chapter_shows_every_count_and_is_not_flagged():
    out = summary({"captured": 47, "sent": 47, "received": 47, "stored": 47, "pages": pages(47),
                   "skipped": [], "failed": [], "unreadable": []})
    assert out["bad"] is False
    for part in ("47 captured", "47 sent", "47 received", "47 stored"):
        assert part in out["text"]


def test_a_sent_vs_received_mismatch_is_flagged_and_failures_named():
    out = summary({"captured": 47, "sent": 47, "received": 8, "stored": 8, "pages": pages(8),
                   "skipped": [], "unreadable": [],
                   "failed": [{"key": "a", "position": 9, "error": "HTTP 413"},
                              {"key": "b", "position": 10, "error": "HTTP 413"}]})
    assert out["bad"] is True
    assert "8 received" in out["text"] and "47 sent" in out["text"]
    assert "page 9" in out["text"] and "HTTP 413" in out["text"]


def test_unreadable_pages_are_named_by_position():
    out = summary({"captured": 5, "sent": 4, "received": 4, "stored": 4, "pages": pages(4),
                   "skipped": [], "failed": [],
                   "unreadable": [{"position": 2, "error": "the page was still blank"}]})
    assert out["bad"] is True and "page 2" in out["text"] and "blank" in out["text"]


def test_stored_short_of_translated_is_flagged():
    out = summary({"captured": 3, "sent": 3, "received": 3, "stored": 1, "pages": pages(3),
                   "skipped": [], "failed": [], "unreadable": []})
    assert out["bad"] is True and "1 stored" in out["text"]


def test_not_saving_does_not_report_stored_or_flag():
    out = summary({"captured": 2, "sent": 2, "received": 2, "stored": 0, "pages": pages(2),
                   "skipped": [], "failed": [], "unreadable": []}, store=False)
    assert out["bad"] is False and "stored" not in out["text"]


def test_the_no_engine_note_says_where_to_set_one_and_offers_ollama():
    note = js("NO_ENGINE_NOTE")
    assert "Settings" in note and "Browser extension" in note
    # Ollama is hosted and billed now, so the note must not call it free.
    assert "Ollama" in note and "billed" in note and "free" not in note.lower()


def test_a_copy_on_another_computer_is_told_who_picks_the_engine():
    note = js("NO_ENGINE_NOTE_REMOTE")
    assert "whoever runs the Baihe PC" in note and "Browser extension" in note


def test_a_stopped_run_shows_its_message_and_is_flagged():
    out = summary({"captured": 10, "sent": 3, "received": 3, "stored": 3, "pages": pages(3),
                   "skipped": [], "failed": [], "unreadable": [],
                   "stopped": {"message": "Translated 3 of 10 pages; stopped at page 4 because "
                                          "the app stopped answering"}})
    assert out["bad"] is True and "stopped at page 4" in out["text"]


def tally(found, counts, first_failure, unreadable):
    expression = ("window.__baihe.captureTally(" +
                  ", ".join(json.dumps(a) for a in (found, counts, first_failure, unreadable)) + ")")
    return _node("content_expression", expression)


def test_a_chapter_capture_names_the_pages_it_could_not_read():
    counts = {"translated": 2, "cached": 0, "skipped": 0, "failed": 0}
    text = tally(3, counts, "", [{"position": 2, "error": "the page was still blank after waiting for it to draw"}])
    assert "2 translated" in text
    assert "1 unreadable (page 2: the page was still blank after waiting for it to draw)" in text


def test_many_unreadable_pages_are_counted_and_only_some_named():
    counts = {"translated": 0, "cached": 0, "skipped": 0, "failed": 0}
    text = tally(5, counts, "", [{"position": i, "error": "blank"} for i in range(1, 6)])
    assert "5 unreadable" in text and "and 2 more" in text


def test_a_clean_capture_mentions_no_unreadable_pages():
    counts = {"translated": 3, "cached": 0, "skipped": 0, "failed": 0}
    assert "unreadable" not in tally(3, counts, "", [])


def test_pages_already_in_the_library_are_not_called_translated():
    out = summary({"captured": 47, "sent": 47, "received": 47, "stored": 47, "alreadyStored": 47,
                   "pages": pages(47), "skipped": [], "failed": [], "unreadable": []})
    assert "0 translated" in out["text"] and "47 already in library" in out["text"]
    assert out["bad"] is False


def test_a_recycled_canvas_is_counted_again_but_a_repeat_failure_is_not():
    expression = """(() => {
        const log = window.__baihe.unreadableLog();
        const canvas = {};
        const out = [log.isNew(canvas, "canvas|800x1200"), log.isNew(canvas, "canvas|800x1200")];
        log.read(canvas);
        out.push(log.isNew(canvas, "canvas|800x1200"));
        const img = {};
        out.push(log.isNew(img, "a.png|10x10"), log.isNew(img, "b.png|10x10"));
        return out;
    })()"""
    assert _node("content_expression", expression) == [True, False, True, True, True]


def test_two_failed_pages_on_one_recycled_canvas_are_both_counted():
    expression = """(() => {
        const { canvasSignature, unreadableLog } = window.__baihe;
        const log = unreadableLog();
        const canvas = { tagName: "CANVAS", width: 800, height: 1200 };
        return [log.isNew(canvas, canvasSignature(canvas, 3)),
                log.isNew(canvas, canvasSignature(canvas, 3)),
                log.isNew(canvas, canvasSignature(canvas, 4))];
    })()"""
    assert _node("content_expression", expression) == [True, False, True]


def _place(region, kind="bubble", natural=(800, 1200), shown=(400, 600), text_height_per_px=5):
    """placeBox on a fake box whose text needs text_height_per_px * fontSize of height."""
    expression = f"""(() => {{
        const box = {{ dataset: {{ kind: {json.dumps(kind)} }}, style: {{}}, clientHeight: 0, clientWidth: 0,
          get scrollHeight() {{ return {text_height_per_px} * parseFloat(this.style.fontSize); }},
          get scrollWidth() {{ return 0; }} }};
        // clientHeight follows the box height set by placeBox
        Object.defineProperty(box, "clientHeight", {{ get() {{ return parseFloat(this.style.height); }} }});
        window.__baihe.placeBox(box, {json.dumps(region)}, {shown[0] / natural[0]}, {shown[1] / natural[1]}, {shown[0]}, {shown[1]});
        return box.style;
    }})()"""
    return _node("content_expression", expression)


def test_a_box_hanging_off_the_left_of_the_page_is_kept_inside_it():
    style = _place({"x": -60, "y": 100, "w": 200, "h": 100})
    assert style["left"] == "0px" and float(style["width"][:-2]) <= 400


def test_text_shrinks_until_it_fits_the_box_but_not_below_a_legible_size():
    fits = _place({"x": 100, "y": 100, "w": 400, "h": 400})
    cramped = _place({"x": 100, "y": 100, "w": 40, "h": 20})
    assert float(fits["fontSize"][:-2]) > float(cramped["fontSize"][:-2]) >= 7


def test_speech_balloons_are_round_and_narration_stays_a_box():
    assert _place({"x": 10, "y": 10, "w": 200, "h": 100})["borderRadius"] == "50%"
    assert _place({"x": 10, "y": 10, "w": 200, "h": 100}, kind="narration")["borderRadius"] == ""


def test_a_capture_that_ends_short_says_which_pages_were_skipped_and_how_many_got_no_answer():
    counts = {"translated": 85, "cached": 0, "alreadyStored": 0, "skipped": 3, "failed": 0}
    text = tally(89, counts, "", [])
    assert "3 skipped as not a page (no reason was given)" in text and "1 not sent or not answered" in text


def test_the_first_skip_reason_is_named():
    counts = {"translated": 2, "cached": 0, "alreadyStored": 0, "skipped": 1, "failed": 0}
    expression = ('window.__baihe.captureTally(3, ' + json.dumps(counts) +
                  ', "", [], "looks like an ad banner")')
    assert "1 skipped as not a page (looks like an ad banner)" in _node("content_expression", expression)


def test_a_fully_accounted_capture_reports_nothing_missing():
    counts = {"translated": 3, "cached": 0, "alreadyStored": 0, "skipped": 0, "failed": 0}
    assert "not sent" not in tally(3, counts, "", [])


def test_the_typeset_image_rides_with_a_page_s_regions_so_the_cache_and_redraws_carry_it():
    expression = """(() => {
        const out = window.__baihe.regionsByKey({ pages: [
            { key: "a", regions: [{ x: 1 }], typeset_image: "data:image/jpeg;base64,AAAA" },
            { key: "b", regions: [{ x: 2 }] }] });
        return [out.get("a").typesetImage, out.get("b").typesetImage, out.get("a").length];
    })()"""
    assert _node("content_expression", expression) == ["data:image/jpeg;base64,AAAA", "", 1]


def test_pages_saved_without_text_or_without_english_are_told_apart_in_the_closing_line():
    counts = {"translated": 6, "cached": 0, "alreadyStored": 0, "skipped": 0, "failed": 0,
              "noText": 2, "noEnglish": 3}
    expression = ('window.__baihe.captureTally(6, ' + json.dumps(counts) +
                  ', "", [], "", "translation failed (the engine did not answer)")')
    text = _node("content_expression", expression)
    assert "2 saved with no text found" in text
    assert "3 saved with text read but no English back (translation failed (the engine did not answer))" in text


def test_cancel_is_in_the_always_visible_area_not_on_the_chapter_tab():
    html = (Path(__file__).resolve().parents[1] / "extension" / "popup.html").read_text(encoding="utf-8")
    chapter = html[html.index('id="panel-chapter"'):html.index("</section>", html.index('id="panel-chapter"'))]
    assert 'id="cancelCapture"' not in chapter
    assert html.index('id="status"') < html.index('id="cancelCapture"')


def test_a_cancel_stops_sending_between_requests_and_keeps_what_was_sent():
    expression = """(async () => {
        let cancelled = false;
        const sent = [];
        const items = Array.from({ length: 30 }, (_, i) => ({ i }));
        const outcome = await window.__baihe.sendInBatches(
            items,
            async (batch) => { sent.push(batch.length); return { ok: true, data: {} }; },
            () => { cancelled = true; },
            12,
            () => cancelled);
        return { sent, cancelled: outcome.cancelled, done: outcome.done };
    })()"""
    out = _node("content_expression", expression)
    assert out == {"sent": [12], "cancelled": True, "done": 12}


def test_cancel_says_so_at_once_aborts_the_request_in_flight_and_stays_cancelled():
    expression = """(async () => {
        const messages = [];
        chrome.runtime.sendMessage = (m) => { messages.push(m.type + (m.text ? ":" + m.text : "")); return Promise.resolve(); };
        const labels = [];
        const run = { cancelled: false, text: "157 pages found — translating 1-12 of 12", ui: { set: (t) => labels.push(t) } };
        window.__baihe.requestCancel(run);
        window.__baihe.requestCancel(run);
        const done = [];
        const outcome = await window.__baihe.sendInBatches(
            Array.from({ length: 24 }, (_, i) => ({ i })),
            async (batch) => { done.push(batch.length); return { ok: false, cancelled: true, error: "Cancelled." }; },
            () => {}, 12, () => run.cancelled);
        return { cancelled: run.cancelled, text: run.text, labels, messages, sends: done.length, outcome: outcome.cancelled };
    })()"""
    out = _node("content_expression", expression)
    assert out["cancelled"] is True and out["text"].startswith("Cancelling")
    assert out["labels"] == [out["text"]]
    assert [m for m in out["messages"] if m.startswith("abortSends")] == ["abortSends"]
    assert out["sends"] == 0 and out["outcome"] is True


def _complete(found, entries, repeats=(), unreadable=(), counts=None, timing=None, expected=0, store=True):
    counts = counts or {"untranslatedLines": 0}
    timing = timing or {"read": 0, "translate": 0, "typeset": 0, "pages": 0}
    expression = ("window.__baihe.completenessLine(" + ", ".join(json.dumps(a) for a in (
        found, list(entries), list(repeats), list(unreadable), counts, timing, expected, store)) + ")")
    return _node("content_expression", expression)


def test_the_closing_line_names_every_page_that_is_not_saved_and_why():
    entries = [{"position": 1, "status": "saved", "typeset": True},
               {"position": 2, "status": "saved", "typeset": False, "noText": True},
               {"position": 3, "status": "saved", "typeset": False, "noText": False},
               {"position": 4, "status": "skipped", "reason": "looks like an ad banner"},
               {"position": 5, "status": "failed", "reason": "the app stopped answering"},
               {"position": 6, "status": "queued"}]
    text = _complete(7, entries, repeats=[1], unreadable=[{"position": 7, "error": "blank"}],
                     counts={"untranslatedLines": 2},
                     timing={"read": 4, "translate": 10, "typeset": 2, "pages": 2})
    assert text.startswith("Saved 3 of 7 pages; typeset 1 of 3; 3 missed: ")
    assert "page 4 (skipped: looks like an ad banner)" in text
    assert "page 5 (failed: the app stopped answering)" in text
    assert "page 6 (never sent or no answer)" in text
    assert "1 unreadable: page 7 (blank)" in text
    assert "2 saved without a typeset image: page 2 (no text found), page 3 (typeset failed)" in text
    assert "1 repeat of an earlier page left out" in text and "2 lines with no English" in text
    assert "per page: read text 2.0s, translate 5.0s, typeset 1.0s" in text


def test_a_clean_capture_says_all_saved_and_names_nothing_missing():
    entries = [{"position": i, "status": "saved"} for i in range(1, 4)]
    text = _complete(3, entries)
    assert text == "Saved 3 of 3 pages"


def test_a_quick_translate_capture_says_translated_not_saved():
    entries = [{"position": i, "status": "read"} for i in range(1, 4)]
    assert _complete(3, entries, store=False) == "Translated 3 of 3 pages, drawn on this page only"
    counts = {"translated": 3, "noText": 1, "noEnglish": 1}
    tally = _node("content_expression", "window.__baihe.captureTally(3, " + json.dumps(counts) + ', "", [], "", "", false)')
    assert "1 with no text found" in tally and "1 with text read but no English back" in tally and "saved" not in tally


def test_the_closing_line_says_when_the_reader_shows_more_pages_than_were_found():
    entries = [{"position": 1, "status": "saved"}, {"position": 2, "status": "saved"}]
    assert "the reader shows 80 pages, found 2" in _complete(2, entries, expected=80)
    assert "the reader shows" not in _complete(2, entries, expected=2)
    assert "the reader shows" not in _complete(2, entries)


@pytest.mark.parametrize("found, expected, loading, tries, wait", [
    (12, 80, 0, 0, True),    # the counter says more pages exist
    (12, 0, 3, 0, True),     # no counter, images still loading
    (80, 80, 0, 0, False),   # everything found and loaded
    (12, 80, 0, 3, False),   # bounded: a wrong counter cannot hold the run forever
])
def test_the_run_waits_for_more_pages_only_while_something_says_they_are_coming(
        found, expected, loading, tries, wait):
    expression = f"window.__baihe.keepWaiting({found}, {expected}, {loading}, {tries})"
    assert _node("content_expression", expression) is wait


def test_the_clean_and_typeset_switch_is_in_the_always_visible_area_not_on_the_auto_tab():
    html = (Path(__file__).resolve().parents[1] / "extension" / "popup.html").read_text(encoding="utf-8")
    auto = html[html.index('id="panel-auto"'):html.index("</section>", html.index('id="panel-auto"'))]
    assert 'id="typeset"' not in auto
    assert html.index('id="typeset"') < html.index('id="tab-page"')


def _picked(store):
    return js(f"(() => {{ els.store.checked = {json.dumps(store)}; els.drama.value = '5'; return pickedDrama(); }})()")


def test_quick_translate_ignores_the_title_picked_earlier():
    assert _picked(False) is None


def test_saving_uses_the_picked_title():
    assert _picked(True) == 5


def _answers(steps):
    return _node("content_expression", "(() => { const b = window.__baihe; " + steps + " })()")


def test_a_save_after_a_quick_translate_sends_the_picture_again():
    out = _answers("b.rememberAnswer('h', [1], false); "
                   "return [!!b.answerFor('h', false), !!b.answerFor('h', true)];")
    assert out == [True, False]


def test_a_saved_answer_serves_both_modes():
    out = _answers("b.rememberAnswer('h', [1], true); return [!!b.answerFor('h', true), !!b.answerFor('h', false)];")
    assert out == [True, True]


def test_saving_after_a_quick_translate_makes_the_answer_a_saved_one():
    out = _answers("b.rememberAnswer('h', [1], false); b.rememberAnswer('h', [1], true); return !!b.answerFor('h', true);")
    assert out is True


def test_video_and_live_send_only_the_page_link_and_refuse_a_private_page():
    out = _node("background", "video_and_live_send_only_the_link")
    assert out["video"] == {"ok": True, "data": {"drama_id": 9}}
    assert out["live"]["ok"] is True
    video, live = out["sent"][:2]
    # The fragment is page state; the browser's cookies never ride along.
    assert video == {"path": "/video", "body": {"url": "https://video.example.com/watch?v=abc"}, "credentials": "omit"}
    assert live["path"] == "/live" and live["body"] == {"url": "https://live.example.com/room/7", "source_language": "ja"}
    assert out["local"]["ok"] is False and "public website" in out["local"]["error"]
    assert out["localCalls"] == 0


def test_a_second_press_while_sending_sends_nothing_more_and_the_result_links_the_title():
    out = _node("popup_video", "")
    assert out["sends"] == 1 and out["url"] == "https://video.example.com/watch?v=abc"
    assert out["disabledWhileSending"] is True and out["enabledAfter"] is True
    assert "downloading and subtitling" in out["status"]
    assert out["linkShown"] is True and out["link"].endswith("/#/drama/12")
    html = (Path(__file__).resolve().parents[1] / "extension" / "popup.html").read_text(encoding="utf-8")
    for element_id in ("tab-video", "panel-video", "sendVideo", "startLive", "liveLanguage", "openInBaihe"):
        assert f'id="{element_id}"' in html


def test_quick_translate_hides_the_several_chapters_controls_and_says_why():
    out = _node("popup_controls", "x")
    assert out["quick"] == {"continueComic": False, "seriesCountRow": False, "continueQuickNote": True}
    assert out["save"] == {"continueComic": True, "seriesCountRow": True, "continueQuickNote": False}


def test_picks_outlive_a_popup_closed_before_anything_was_sent():
    out = _node("popup_picks", "x")
    assert out["before"] == {"drama": "", "textDirection": "zh:en", "typesetFont": "default"}
    assert out["kept"] == {"drama": "5", "textDirection": "ja:en", "typesetFont": "wild_words"}
    assert out["elsewhere"] == ""


def test_picking_auto_forgets_the_sites_title_and_a_title_auto_found_is_not_kept():
    out = _node("popup_picks", "x")
    assert out["backToAuto"] == ""
    assert (out["autoFound"], out["afterAutoRun"]) == ("6", "")


def test_the_draw_over_page_switch_is_saved_and_applied_to_the_open_page_at_once():
    out = _node("popup_controls", "x")
    assert out["stored"] == [{"overlay": False}]
    assert [7, {"type": "setOverlays", "visible": False}] in out["toTab"]
