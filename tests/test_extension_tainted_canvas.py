"""
A reader that draws a cross-origin image without CORS taints the canvas the
extension reads from, so toBlob() throws. The extension then has the service
worker download the file instead. These run content.js and background.js
against a fake browser (tests/js/extension_harness.mjs): no network, no real
site, no real browser.
"""
import json
import os
import shutil
import subprocess

import pytest

HARNESS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "js", "extension_harness.mjs")
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")


def _run(kind, scenario):
    done = subprocess.run([NODE, HARNESS, kind, scenario], capture_output=True, text=True,
                          timeout=60, check=False)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


class TestChapterCapture:
    def test_the_first_batch_is_waited_for_and_later_ones_are_read_past(self):
        out = _run("content", "capture_keeps_reading_while_a_batch_is_out")
        assert out["ok"] is True
        # The first answer lands while its pages are still on screen; after that the scroll goes on.
        assert out["readWhileOut"] == [False, True]
        urls = [f"https://s1.bzcdn.net/p/{n}.jpg" for n in range(1, 8)]
        assert out["batches"] == [urls[:3], urls[3:5], urls[5:]]
        assert any("translating 1-3 of 3" in p for p in out["progress"]), out["progress"]

    def test_english_for_a_recycled_element_is_drawn_when_its_picture_shows_again(self):
        out = _run("content", "capture_answer_for_a_recycled_element_draws_when_its_picture_returns")
        assert out["ok"] is True
        # Not over the next page while it loads, though currentSrc still names this one.
        assert out["afterAnswer"] == []
        assert out["whileLoading"] == []
        assert out["returned"] == ["https://s1.bzcdn.net/p/1.jpg"]

    def test_the_first_request_is_as_many_pages_as_the_app_translates_at_once(self):
        out = _run("content", "capture_first_batch_size")
        assert out["overlay"][0] == 6
        assert out["saved"][0] == 2
        assert sum(out["overlay"]) == sum(out["saved"]) == 8


class TestScreenshotCapture:
    def test_an_unreadable_canvas_strip_is_shot_once_per_page(self):
        out = _run("content", "capture_reads_an_unreadable_canvas_by_screenshot_once")
        assert out["ok"] is True
        assert out["shots"] == 4, out
        assert "4 read by screenshot" in out["message"], out["message"]


    def test_a_canvas_whose_picture_never_arrives_does_not_hold_the_capture(self):
        out = _run("content", "capture_a_canvas_that_never_answers_is_left_out")
        assert out["ok"] is False
        assert "did not hand over its picture" in out["error"], out
        assert out["sent"] == 0


class TestPageSideFallback:
    def test_a_tainted_img_is_downloaded_by_the_worker_and_sent(self):
        out = _run("content", "img_tainted_fetches_in_worker")
        assert out["ok"] is True
        assert out["fetched"] == ["https://s1.bzcdn.net/p/1.jpg"]
        assert out["sent"] == [{"content_type": "image/jpeg", "url": "https://s1.bzcdn.net/p/1.jpg", "bytes": 12}]

    def test_a_member_sends_the_address_and_no_picture(self):
        out = _run("content", "member_sends_the_address_not_the_picture")
        assert out["ok"] is True
        [[sent]] = out["sends"]
        assert sent["fetch_url"] == "https://s1.bzcdn.net/p/1.jpg" and sent["hasData"] is False

    def test_what_the_app_could_not_fetch_is_uploaded_under_the_same_key(self):
        out = _run("content", "member_uploads_what_the_app_could_not_fetch")
        assert out["ok"] is True
        [[first], [second]] = out["sends"]
        assert first["fetch_url"] and not first["hasData"]
        assert second["hasData"] and not second["fetch_url"] and second["key"] == first["key"]
        # The picture counted once, not once per attempt.
        assert out["received"] == 1

    def test_the_pcs_own_extension_and_saved_sends_keep_uploading(self):
        out = _run("content", "own_pc_and_saved_sends_still_upload")
        assert out["own"] == [[{"fetch_url": None, "hasData": True}]]
        assert out["saved"] == [[{"fetch_url": None, "hasData": True}]]

    def test_an_older_app_gets_uploads_not_addresses(self):
        out = _run("content", "older_app_without_address_support_gets_uploads")
        assert out["sends"] == [[{"fetch_url": None, "hasData": True}]]

    def test_a_hidden_tab_does_not_hold_the_capture(self):
        # A background tab never runs animation frames; the capture must not wait for one.
        out = _run("content", "hidden_tab_capture_finishes")
        assert out["ok"] is True

    def test_a_tainted_canvas_uses_the_sibling_img_url(self):
        out = _run("content", "canvas_tainted_url_from_sibling_img")
        assert out["ok"] is True
        assert out["fetched"] == ["https://s1.bzcdn.net/p/1.jpg"]
        assert out["sent"][0]["content_type"] == "image/png"

    def test_the_worker_takes_a_tab_picture_only_when_the_switch_is_on(self):
        out = _run("background", "tab_picture")
        assert out["off"] == {"ok": False, "code": "OFF", "error": "screenshots are off"}
        assert out["on"] == {"ok": True, "data": {"data": "QUJD"}, "windowId": 7}
        assert out["noTab"]["ok"] is False
        assert out["blocked"]["ok"] is False and "click the extension icon" in out["blocked"]["error"]

    def test_a_screenshot_stands_in_only_when_the_switch_is_on_and_the_reader_can_show_the_page(self):
        out = _run("content", "canvas_screenshot")
        # Baihe's own boxes and chip are hidden for exactly the length of the picture.
        assert out["on"]["ok"] is True and len(out["on"]["sent"]) == 1
        assert out["on"]["sent"][0]["content_type"] == "image/png"
        assert out["on"]["shots"] == [["set data-baihe-shot"]]
        assert out["on"]["marks"] == ["set data-baihe-shot", "remove data-baihe-shot"]
        # Off: no picture, no page sent, and the page is not scrolled for nothing.
        assert out["off"]["shots"] == [] and out["off"]["sent"] == []
        # Taller than the window and a reader that will not scroll: refused, nothing sent.
        assert out["tall"]["sent"] == []
        assert "would not scroll" in out["tall"]["error"]
        assert "would not take a picture" in out["refused"]["error"] and out["refused"]["sent"] == []
        assert out["refused"]["marks"][-1] == "remove data-baihe-shot"

    def test_page_mode_takes_the_page_showing_not_the_first_one_mounted(self):
        out = _run("content", "page_mode_takes_the_page_in_view")
        assert out["fetched"] == [out["fetched"][0]] and "2" in out["fetched"][0], out

    def test_a_page_taller_than_the_window_is_pictured_in_strips(self):
        out = _run("content", "canvas_screenshot_tall_page_is_stitched")
        assert out["ok"] is True, out
        assert out["shots"] == 2 and out["sent"] == 1

    def test_a_tainted_canvas_uses_a_data_attribute_url(self):
        out = _run("content", "canvas_tainted_url_from_data_attribute")
        assert out["ok"] is True and len(out["sent"]) == 1

    def test_two_canvases_each_use_the_image_at_their_own_position(self):
        out = _run("content", "two_canvases_map_to_their_own_images")
        assert out["ok"] is True
        assert out["fetched"] == ["https://s1.bzcdn.net/p/1.jpg", "https://s1.bzcdn.net/p/2.jpg"]
        assert len(out["sent"]) == 2 and out["unverified"] == 2

    def test_ambiguous_sibling_images_are_refused_not_guessed(self):
        out = _run("content", "ambiguous_images_map_to_no_canvas")
        assert out["ok"] is False and out["fetched"] == [] and out["sent"] == []
        assert "wouldn't let this page's image be read" in out["error"]

    def test_a_sibling_image_that_is_elsewhere_on_screen_is_not_used(self):
        out = _run("content", "an_image_elsewhere_is_not_the_canvas_image")
        assert out["ok"] is False and out["fetched"] == []

    def test_a_partial_read_still_offers_the_missing_site(self):
        out = _run("content", "partial_read_still_asks_for_the_site")
        assert out["ok"] is True and len(out["sent"]) == 1
        assert out["partialOrigins"] == ["https://s1.bzcdn.net"]

    def test_no_discoverable_url_keeps_the_original_clear_error(self):
        out = _run("content", "canvas_tainted_no_url")
        assert out["ok"] is False and "code" not in out
        assert out["fetched"] == [] and out["sent"] == []
        assert "wouldn't let this page's image be read" in out["error"]
        assert "Tainted canvases may not be exported" in out["error"]

    def test_a_file_that_is_not_the_drawn_page_is_not_used(self):
        out = _run("content", "canvas_tainted_file_is_not_the_drawn_page")
        assert out["ok"] is False and out["sent"] == []
        assert "doesn't match what the page draws" in out["error"]

    def test_a_worker_refusal_is_reported_as_the_reason(self):
        out = _run("content", "img_tainted_worker_rejects")
        assert out["ok"] is False and out["sent"] == []
        assert "isn't a PNG, JPEG or WebP image" in out["error"]

    def test_a_missing_site_permission_asks_for_the_button(self):
        out = _run("content", "img_tainted_needs_permission")
        assert out["ok"] is False and out["sent"] == []
        assert out["code"] == "NEEDS_SITE_ACCESS"
        assert out["origins"] == ["https://s1.bzcdn.net"]
        assert '"Allow" button' in out["error"]


class TestWholeChapterCapture:
    def test_capture_downloads_a_tainted_page_the_same_way(self):
        out = _run("content", "capture_tainted_img_fetches_in_worker")
        assert out["ok"] is True
        assert out["fetched"] == ["https://s1.bzcdn.net/p/1.jpg"]
        assert len(out["sent"]) == 1

    def test_a_capture_reports_elapsed_time_while_running_and_at_the_end(self):
        out = _run("content", "capture_tainted_img_fetches_in_worker")
        import re
        assert any(re.search(r" · \d+:\d\d$", text) for text in out["progress"])
        assert re.search(r" Took \d+:\d\d\.$", out["message"])

    def test_capture_asks_for_the_site_instead_of_scrolling_for_nothing(self):
        out = _run("content", "capture_tainted_img_needs_permission")
        assert out["code"] == "NEEDS_SITE_ACCESS" and out["origins"] == ["https://s1.bzcdn.net"]

    def test_a_tainted_canvas_is_downloaded_once_across_capture_steps(self):
        out = _run("content", "capture_fetches_a_tainted_canvas_once")
        assert out["ok"] is True
        assert out["fetched"] == ["https://s1.bzcdn.net/p/1.jpg"]
        assert len(out["sent"]) == 1 and out["unverified"] == 1

    def test_capture_with_no_url_keeps_the_clear_error(self):
        out = _run("content", "capture_tainted_canvas_no_url")
        assert out["ok"] is False and "Tainted canvases" in out["error"]

    def test_capture_waits_at_the_end_for_a_page_still_loading_then_sweeps_again(self):
        out = _run("content", "capture_waits_for_a_page_still_loading")
        assert out["ok"] is True and out["fetched"] == ["https://s1.bzcdn.net/p/1.jpg", "https://s1.bzcdn.net/p/2.jpg"]

    def test_capture_stops_waiting_for_a_picture_that_never_loads(self):
        out = _run("content", "capture_gives_up_on_a_page_that_never_loads")
        assert out["ok"] is True and out["fetched"] == ["https://s1.bzcdn.net/p/1.jpg"]


class TestWorkerDownload:
    def test_a_valid_image_is_fetched_without_cookies_or_redirects_and_with_a_timeout_signal(self):
        out = _run("background", "valid_jpeg")
        assert out == {"ok": True, "content_type": "image/jpeg", "credentials": "omit",
                       "redirect": "error", "hasSignal": True}

    def test_base64_matches_the_reference_encoder_across_chunk_boundaries(self):
        out = _run("background", "base64_matches_btoa")
        assert out and all(out.values()), out

    def test_the_referrer_is_only_the_origin_of_the_page(self):
        out = _run("background", "referrer_is_only_the_page_origin")
        assert out == {"referrer": "https://reader.example/", "referrerPolicy": "origin"}

    def test_a_403_is_retried_once_with_the_page_origin_as_a_temporary_referer_rule(self):
        out = _run("background", "referer_retry")
        retried = out["retried"]
        assert retried["ok"] is True and retried["fetches"] == 2
        add, remove = retried["rules"]
        rule = add["addRules"][0]
        assert rule["action"]["requestHeaders"] == [
            {"header": "referer", "operation": "set", "value": "https://reader.example/"}]
        # Narrow: this host only, requests the extension itself makes, removed afterwards.
        assert rule["condition"]["requestDomains"] == ["s1.bzcdn.net"]
        assert rule["condition"]["initiatorDomains"] == ["extid"]
        assert remove == {"removeRuleIds": [rule["id"]]}
        # No rule unless a 403 says it is needed, and none for other errors or an unknown page.
        assert out["notNeeded"]["rules"] == [] and out["notNeeded"]["fetches"] == 1
        assert out["otherError"]["rules"] == [] and out["otherError"]["error"].endswith("HTTP 404")
        assert out["noPage"]["rules"] == [] and out["noPage"]["ok"] is False
        assert out["noPermission"]["rules"] == [] and out["noPermission"]["fetches"] == 2

    def test_no_referrer_is_sent_when_the_page_is_unknown(self):
        assert _run("background", "no_referrer_without_a_page")["keys"] == ["credentials", "redirect", "signal"]

    def test_permission_patterns_come_only_from_a_validated_host(self):
        out = _run("background", "permission_patterns")
        refused = ["https://*/x.jpg", "https://*.victim.com/x.jpg", "https://8.8.8.8/x.jpg"]
        for target in refused:
            assert out[target].get("code") is None, target
            assert out[target]["asked"] == [] and out[target]["fetchCalls"] == 0, target
        expected = {
            "https://a%2eb/x.jpg": "https://a.b/*",
            "https://u:p@host.example/x.jpg": "https://host.example/*",
            "https://HOST.Example/x.jpg": "https://host.example/*",
            "https://bücher.example/x.jpg": "https://xn--bcher-kva.example/*",
            "https://xn--bcher-kva.example/x.jpg": "https://xn--bcher-kva.example/*",
            "https://cdn.example:8443/x.jpg": "https://cdn.example:8443/*",
            "http://cdn.example:80/x.jpg": "http://cdn.example/*",
            "https://cdn.example./x.jpg": "https://cdn.example/*",
        }
        for target, pattern in expected.items():
            assert out[target]["asked"] == [pattern], target
            assert out[target]["code"] == "NEEDS_PERMISSION" and out[target]["fetchCalls"] == 0, target

    def test_the_type_is_decided_by_the_bytes_not_the_header(self):
        assert _run("background", "type_comes_from_the_bytes_not_the_header")["content_type"] == "image/png"

    @pytest.mark.parametrize("scenario", ["html_labelled_as_image", "svg_rejected"])
    def test_a_non_image_response_is_rejected(self, scenario):
        out = _run("background", scenario)
        assert out["ok"] is False and "isn't a PNG, JPEG or WebP" in out["error"]

    @pytest.mark.parametrize("scenario", ["oversize_declared", "oversize_streamed"])
    def test_an_oversize_response_is_rejected(self, scenario):
        out = _run("background", scenario)
        assert out["ok"] is False and "larger than the 12 MB" in out["error"]

    def test_a_slow_server_times_out(self):
        out = _run("background", "timeout")
        assert out["ok"] is False and "took too long" in out["error"]

    def test_an_http_error_is_reported(self):
        assert "HTTP 403" in _run("background", "http_error")["error"]

    def test_nothing_is_fetched_without_the_per_site_permission(self):
        out = _run("background", "needs_permission")
        assert out["code"] == "NEEDS_PERMISSION" and out["origin"] == "https://s1.bzcdn.net"
        assert out["fetchCalls"] == 0

    def test_local_and_private_addresses_and_other_schemes_are_never_fetched(self):
        out = _run("background", "private_hosts_refused")
        assert out and all(v == {"ok": False, "fetchCalls": 0} for v in out.values())


class TestPrivateNamesAreNeverGranted:
    def test_single_label_and_lan_suffixed_hosts_are_never_fetched(self):
        out = _run("background", "private_hosts_refused")
        for target in ("http://nas/x.jpg", "http://camera/snapshot.jpg", "http://router.lan/x.jpg",
                       "http://printer.internal/x.jpg", "http://x.home.arpa/x.jpg", "http://a.intranet/x.jpg",
                       "http://a.corp/x.jpg", "http://a.localdomain/x.jpg", "http://nas./x.jpg"):
            assert out[target] == {"ok": False, "fetchCalls": 0}, target

    def test_the_popup_refuses_the_same_origins_with_the_same_check(self):
        out = _run("popup", "site_patterns")
        assert out["https://s1.bzcdn.net"] == "https://s1.bzcdn.net/*"
        assert out["https://cdn.example:8443"] == "https://cdn.example:8443/*"
        refused = [k for k in out if k not in ("https://s1.bzcdn.net", "https://cdn.example:8443")]
        assert refused and all(out[k] is None for k in refused), out

    def test_the_popup_asks_for_one_origin_per_click(self):
        source = os.path.join(os.path.dirname(HARNESS), "..", "..", "extension", "popup.js")
        with open(source, encoding="utf-8") as fh:
            assert "origins: [pattern]" in fh.read()


class TestTaintedCanvasOverlayKey:
    def test_the_key_is_per_canvas_and_size_and_empty_urls_have_none(self):
        out = _run("popup", "tainted_keys")
        assert out["firstIsStable"] is True
        assert out["twoCanvasesDiffer"] is True
        assert out["resizedDiffers"] is True
        assert out["emptyUrl"] is None


class TestCaptureSummaryIsKept:
    def test_a_chapter_saved_into_a_title_sends_its_closing_line_to_the_app(self):
        out = _run("content", "capture_saved_into_a_title_sends_its_summary")
        assert len(out["summaries"]) == 1
        sent = out["summaries"][0]
        assert sent["dramaId"] == 5 and sent["message"] == out["message"] and "Took " in sent["message"]

    def test_a_capture_that_is_not_saved_sends_nothing(self):
        assert _run("content", "capture_not_saved_sends_no_summary")["summaries"] == []
