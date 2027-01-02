"""
tests/test_page_server.py -- Step 34's localhost endpoint.

Mocked throughout, per this repo's testing rules: no real browser, no
real OCR backend, no model download, no network. `scanlate`'s pipeline
functions are monkeypatched, so what's under test here is the endpoint's
own job -- who it answers, what it refuses, and whether it hands back
boxes in the coordinates it promised -- not the translation pipeline,
which has its own tests.

The security assertions are the point of this file. Each one stands for a
rule from the module docstring: local callers only, a token required in a
header, no CORS preflight answered (which is what stops any open tab
driving the app), and bounded input.
"""
import base64
import io
import json
import os
import threading

import pytest

from comic import page_capture_checks
from services import page_server
from comic import page_turns


def _png_bytes(width=600, height=900, colour=(240, 240, 240), blank=False):
    """A page-like image. A mark is drawn unless `blank`, because the
    endpoint refuses a single-colour image as an unpainted page."""
    Image = pytest.importorskip("PIL.Image", reason="Pillow builds the fixture image")
    img = Image.new("RGB", (width, height), colour)
    if not blank:
        img.paste((10, 10, 10), (width // 4, height // 4, width // 2, height // 2))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _b64(data):
    return base64.b64encode(data).decode("ascii")


class _FakeHeaders(dict):
    """`BaseHTTPRequestHandler.headers` is a mapping with a `.get`, which
    is all the handler ever uses."""


class _FakeHandler(page_server._Handler):
    """Drives the real handler's routing and checks without a socket.

    Only the transport is faked: `_check_access`, `_read_body`, the route
    table and `_run` are all the real implementations, so a test that
    passes here is exercising the shipped logic.
    """

    server = None       # matches page_server._server while no real server runs

    def __init__(self, path="/health", method="GET", headers=None, body=b"",
                 client=("127.0.0.1", 51000)):
        self.path = path
        self.command = method
        self.headers = _FakeHeaders(headers or {})
        self.client_address = client
        self.rfile = io.BytesIO(body)
        self.wfile = io.BytesIO()
        self.sent = {"status": None, "headers": [], "body": None}

    # -- transport stubs ----------------------------------------------
    def send_response(self, status, message=None):
        self.sent["status"] = status

    def send_header(self, key, value):
        self.sent["headers"].append((key, value))

    def end_headers(self):
        pass

    def log_message(self, fmt, *args):
        pass

    # -- what the test reads ------------------------------------------
    @property
    def status(self):
        return self.sent["status"]

    @property
    def payload(self):
        return json.loads(self.wfile.getvalue().decode("utf-8"))

    def header(self, name):
        for key, value in self.sent["headers"]:
            if key.lower() == name.lower():
                return value
        return None


def _post(token, payload, path="/page", client=("127.0.0.1", 51000), draw_saved_pages=False):
    # These tests are about reading and translating; a saved page's drawing has its own tests.
    if not draw_saved_pages and isinstance(payload, dict) and payload.get("store") is True:
        payload = {"typeset": False, **payload}
    body = json.dumps(payload).encode("utf-8")
    headers = {"Content-Length": str(len(body))}
    if token is not None:
        headers[page_server.TOKEN_HEADER] = token
    handler = _FakeHandler(path, "POST", headers, body, client)
    handler.do_POST()
    return handler


def _get(token, path="/health", client=("127.0.0.1", 51000)):
    headers = {}
    if token is not None:
        headers[page_server.TOKEN_HEADER] = token
    handler = _FakeHandler(path, "GET", headers, b"", client)
    handler.do_GET()
    return handler


@pytest.fixture
def token(isolated_db):
    """A real token, created in the isolated library dir so no test ever
    reads or writes the real one."""
    return page_server.load_or_create_token()


@pytest.fixture
def fake_pipeline(monkeypatch):
    """Stands in for scanlate: one bubble with known coordinates, so the
    test can assert the endpoint passes boxes through unchanged."""
    calls = {"detect": [], "translate": [], "saved": []}

    def detect_and_ocr_page(image_path, source_language, **kwargs):
        calls["detect"].append({"path": image_path, "language": source_language,
                                "kwargs": kwargs})
        return ([{"x": 11, "y": 22, "w": 33, "h": 44, "source_text": "原文",
                  "translated_text": "", "kind": "bubble", "font_category": "regular",
                  "reading_order": 0}], [])

    def translate_page_bubbles(bubbles, engine, drama_meta, **kwargs):
        calls["translate"].append({"engine": engine, "kwargs": kwargs})
        for b in bubbles:
            b["translated_text"] = "the translation"
        return "context after this page"

    from scanlate import scanlate
    from scanlate import scanlate_translate
    monkeypatch.setattr(scanlate, "detect_and_ocr_page", detect_and_ocr_page)
    monkeypatch.setattr(scanlate_translate, "translate_page_bubbles", translate_page_bubbles)
    return calls


@pytest.fixture(autouse=True)
def _reset_module_state():
    page_server.set_translation_config(engine=None, api_key="", base_url=None,
                                       free_tier=False)
    with page_turns._context_lock:
        page_turns._contexts.clear()
        page_turns._chain_locks.clear()
        page_turns._chain_users.clear()
    with page_turns._inflight_lock:
        page_turns._inflight.clear()
    yield


class TestTheEndpointRefusesWhatItShould:
    """Each of these is a security rule, not a nicety -- any page in any
    tab can reach localhost."""

    def test_a_request_with_no_token_is_refused(self, token, fake_pipeline):
        handler = _post(None, {"images": [{"data": _b64(_png_bytes()),
                                           "content_type": "image/png"}]})
        assert handler.status == 401
        assert "token" in handler.payload["error"]

    def test_a_request_with_the_wrong_token_is_refused(self, token, fake_pipeline):
        handler = _post(token + "x", {"images": [{"data": _b64(_png_bytes()),
                                                  "content_type": "image/png"}]})
        assert handler.status == 401

    def test_a_non_local_caller_is_refused_even_with_a_valid_token(self, token):
        handler = _get(token, client=("192.168.1.50", 51000))
        assert handler.status == 403
        assert "this computer" in handler.payload["error"]

    def test_health_also_requires_the_token(self, token):
        assert _get(None).status == 401
        assert _get(token).status == 200

    def test_no_cors_preflight_is_answered(self, token):
        """Without a preflight, no web page can get the browser's
        permission to send the token header cross-origin. Answering one
        -- or sending Access-Control-Allow-Origin -- would hand every
        open tab an endpoint that drives this app."""
        handler = _FakeHandler("/page", "OPTIONS",
                               {page_server.TOKEN_HEADER: token})
        handler.do_OPTIONS()
        assert handler.status == 405
        assert handler.header("Access-Control-Allow-Origin") is None

    def test_a_successful_response_carries_no_permissive_cors_header(self, token):
        handler = _get(token)
        assert handler.status == 200
        assert handler.header("Access-Control-Allow-Origin") is None

    def test_an_oversized_body_is_refused_without_being_read(self, token):
        headers = {page_server.TOKEN_HEADER: token,
                   "Content-Length": str(page_server.MAX_BODY_BYTES + 1)}
        handler = _FakeHandler("/page", "POST", headers, b"")
        handler.do_POST()
        assert handler.status == 413

    def test_a_non_image_payload_is_refused(self, token, fake_pipeline, isolated_db):
        handler = _post(token, {"images": [{"data": _b64(b"this is not an image"),
                                            "content_type": "text/html"}]})
        assert handler.status == 415

    def test_bytes_that_are_not_the_claimed_image_type_are_refused(self, token, fake_pipeline,
                                                                    isolated_db):
        Image = pytest.importorskip("PIL.Image")
        buf = io.BytesIO()
        Image.new("RGB", (40, 40), (200, 10, 10)).save(buf, "TIFF")
        handler = _post(token, {"images": [{"data": _b64(buf.getvalue()),
                                            "content_type": "image/png"}]})
        assert handler.status == 415

    def test_an_image_over_the_pixel_cap_is_refused_before_decoding(self, token, fake_pipeline,
                                                                    isolated_db, monkeypatch):
        from comic import page_import_limits
        monkeypatch.setattr(page_import_limits, "MAX_IMAGE_PIXELS", 1000)
        handler = _post(token, {"images": [{"data": _b64(_png_bytes(100, 100)),
                                            "content_type": "image/png"}]})
        assert handler.status == 413

    def test_too_many_images_are_refused(self, token, fake_pipeline):
        one = {"data": _b64(_png_bytes()), "content_type": "image/png"}
        handler = _post(token, {"images": [one] * (page_server.MAX_IMAGES_PER_REQUEST + 1)},
                        path="/pages")
        assert handler.status == 413

    def test_the_limit_reply_names_the_limit_the_extension_parses(self, token, fake_pipeline):
        # extension/content.js re-splits its batches from this exact wording.
        one = {"data": _b64(_png_bytes()), "content_type": "image/png"}
        handler = _post(token, {"images": [one] * (page_server.MAX_IMAGES_PER_REQUEST + 1)},
                        path="/pages")
        assert handler.payload["error"] == (
            f"at most {page_server.MAX_IMAGES_PER_REQUEST} images per request")

    def test_a_full_batch_is_accepted(self, token, fake_pipeline):
        images = [{"data": _b64(_png_bytes(colour=(240, 240 - i, 240))),
                   "content_type": "image/png", "key": str(i)}
                  for i in range(page_server.MAX_IMAGES_PER_REQUEST)]
        handler = _post(token, {"images": images, "store": False, "filter_pages": False},
                        path="/pages")
        assert handler.status == 200
        assert len(handler.payload["pages"]) == page_server.MAX_IMAGES_PER_REQUEST

    def test_a_read_page_starts_the_readers_idle_release(self, token, fake_pipeline, monkeypatch):
        noted = []
        monkeypatch.setattr(page_server, "_note_read_done", lambda: noted.append(1))
        handler = _post(token, {"images": [{"data": _b64(_png_bytes()), "content_type": "image/png"}],
                                "store": False, "filter_pages": False}, path="/pages")
        assert handler.status == 200
        assert noted == [1]

    def test_sequential_batches_are_stored_in_send_order(self, token, fake_pipeline,
                                                         isolated_db):
        # The extension sends a long chapter as sequential batches in DOM
        # order; saved page order is then chapter order.
        import db
        drama_id = db.create_drama(title_en="Strip", media_type="manga", source_language="ja")
        ids = []
        for batch in range(2):
            images = [{"data": _b64(_png_bytes(colour=(240, 240 - batch * 40 - i, 240))),
                       "content_type": "image/png", "key": f"{batch}-{i}"} for i in range(3)]
            handler = _post(token, {"images": images, "drama_id": drama_id, "store": True,
                                    "filter_pages": False}, path="/pages")
            assert handler.status == 200
            ids += [p["page_id"] for p in handler.payload["pages"]]
        assert [p["id"] for p in db.list_pages(drama_id)] == ids

    def test_page_takes_exactly_one_image(self, token, fake_pipeline):
        one = {"data": _b64(_png_bytes()), "content_type": "image/png"}
        assert _post(token, {"images": [one, one]}, path="/page").status == 400

    def test_malformed_json_is_refused_plainly(self, token):
        body = b"{not json"
        handler = _FakeHandler("/page", "POST",
                               {page_server.TOKEN_HEADER: token,
                                "Content-Length": str(len(body))}, body)
        handler.do_POST()
        assert handler.status == 400
        assert "JSON" in handler.payload["error"]

    def test_bad_base64_is_refused_plainly(self, token):
        handler = _post(token, {"images": [{"data": "!!!not base64!!!",
                                            "content_type": "image/png"}]})
        assert handler.status == 400

    def test_oversized_base64_is_refused_before_decoding(self, token, monkeypatch):
        def no_decode(*a, **k):
            raise AssertionError("decoded an oversized image")
        monkeypatch.setattr("base64.b64decode", no_decode)
        too_big = "A" * (page_server.MAX_IMAGE_BYTES * 4 // 3 + 8)
        handler = _post(token, {"images": [{"data": too_big, "content_type": "image/png"}]})
        assert handler.status == 413

    def test_an_unknown_endpoint_is_a_404(self, token):
        assert _get(token, path="/anything-else").status == 404
        assert _post(token, {"images": []}, path="/other").status == 404

    def test_a_refusal_closes_the_connection_instead_of_desyncing_it(self, token):
        """Keep-alive is on, and a POST is refused on its headers before
        its body is read. Leaving that body in the socket would make the
        next request on the same connection parse from the middle of it,
        so a refusal must close rather than keep the connection."""
        body = json.dumps({"images": [{"data": "", "content_type": "image/png"}]}).encode()
        handler = _FakeHandler("/page", "POST", {"Content-Length": str(len(body))}, body)
        handler.do_POST()
        assert handler.status == 401
        assert handler.close_connection is True

    def test_the_handler_has_a_per_connection_timeout(self):
        """A peer that opens a socket and stops talking must not hold a
        worker thread for ever."""
        assert page_server._Handler.timeout == page_server.REQUEST_TIMEOUT_SECONDS
        assert page_server._Handler.timeout > 0


class TestTheTokenItself:
    def test_the_token_is_reused_across_calls_not_regenerated(self, isolated_db):
        first = page_server.load_or_create_token()
        assert page_server.load_or_create_token() == first
        assert len(first) >= 32

    def test_the_token_lives_in_the_library_dir_not_the_database(self, isolated_db):
        page_server.load_or_create_token()
        import db
        assert os.path.dirname(page_server.token_path()) == db.LIBRARY_DIR
        assert os.path.exists(page_server.token_path())

    def test_comparison_rejects_a_non_ascii_header_without_raising(self, isolated_db):
        real = page_server.load_or_create_token()
        assert page_server._token_matches("tökén", real) is False
        assert page_server._token_matches("", real) is False
        assert page_server._token_matches(real, real) is True


class TestTranslatingAPage:
    def test_boxes_come_back_in_the_images_own_pixel_coordinates(self, token, fake_pipeline,
                                                                 isolated_db):
        """The overlay maps these by the element's own scale, so they
        must be the pixels of the image that was sent -- unnormalised."""
        data = _png_bytes(700, 1100)
        handler = _post(token, {"images": [{"data": _b64(data), "content_type": "image/png",
                                            "key": "img-1"}], "store": False})
        assert handler.status == 200
        page = handler.payload["pages"][0]
        assert (page["width"], page["height"]) == (700, 1100)
        assert page["regions"] == [{
            "x": 11, "y": 22, "w": 33, "h": 44,
            "source_text": "原文", "translated_text": "",
            "kind": "bubble", "font_category": "regular", "reading_order": 0, "caps": False,
            "paper": "#f0f0f0", "left_alone": False, "untranslated": True}]
        assert page["key"] == "img-1"

    def test_with_no_engine_configured_the_source_text_still_comes_back(self, token,
                                                                       fake_pipeline,
                                                                       isolated_db):
        """And it says so, rather than presenting untranslated text as a
        translation."""
        handler = _post(token, {"images": [{"data": _b64(_png_bytes()),
                                            "content_type": "image/png"}], "store": False})
        page = handler.payload["pages"][0]
        assert page["regions"][0]["source_text"] == "原文"
        assert page["regions"][0]["translated_text"] == ""
        assert any("no translation engine" in note[1] for note in page["notes"])
        assert fake_pipeline["translate"] == []

    def test_a_configured_engine_is_used_and_the_translation_returned(self, token,
                                                                     fake_pipeline,
                                                                     isolated_db, monkeypatch):
        from engine_backends import engine_registry
        monkeypatch.setattr(engine_registry, "get_engine",
                            lambda *a, **kw: object())
        page_server.set_translation_config(engine="claude", api_key="test-key")
        handler = _post(token, {"images": [{"data": _b64(_png_bytes()),
                                            "content_type": "image/png"}], "store": False})
        page = handler.payload["pages"][0]
        assert page["regions"][0]["translated_text"] == "the translation"
        assert len(fake_pipeline["translate"]) == 1

    def test_the_page_goes_to_the_translation_with_a_vision_engine(self, token, fake_pipeline,
                                                                  isolated_db, monkeypatch):
        """The same extras a Scanlate run sends: the page picture, scaled to the
        sent size, and the cast's notes (none for a title without a series)."""
        from engine_backends import engine_registry
        monkeypatch.setattr(engine_registry, "get_engine", lambda *a, **kw: object())
        page_server.set_translation_config(engine="gemini", api_key="test-key")
        _post(token, {"images": [{"data": _b64(_png_bytes()), "content_type": "image/png"}],
                      "store": False})
        extras = fake_pipeline["translate"][0]["kwargs"]
        assert extras["character_notes"] == ""
        assert extras["page_image"]["mime"] and extras["page_image"]["data"]
        assert extras["page_image"]["scale"] > 0

    def test_an_engine_without_pictures_gets_text_only(self, token, fake_pipeline,
                                                       isolated_db, monkeypatch):
        from engine_backends import engine_registry
        monkeypatch.setattr(engine_registry, "get_engine", lambda *a, **kw: object())
        page_server.set_translation_config(engine="deepseek", api_key="test-key")
        _post(token, {"images": [{"data": _b64(_png_bytes()), "content_type": "image/png"}],
                      "store": False})
        assert "page_image" not in fake_pipeline["translate"][0]["kwargs"]

    def test_the_page_picture_setting_turns_the_picture_off(self, token, fake_pipeline,
                                                            isolated_db, monkeypatch):
        from engine_backends import engine_registry
        import db
        monkeypatch.setattr(engine_registry, "get_engine", lambda *a, **kw: object())
        db.set_app_setting("pref.scanlate_page_image", False)
        page_server.set_translation_config(engine="gemini", api_key="test-key")
        _post(token, {"images": [{"data": _b64(_png_bytes()), "content_type": "image/png"}],
                      "store": False})
        assert "page_image" not in fake_pipeline["translate"][0]["kwargs"]

    def test_translation_runs_outside_the_pipeline_lock(self, token, fake_pipeline,
                                                        isolated_db, monkeypatch):
        from scanlate import scanlate_translate
        from engine_backends import engine_registry
        monkeypatch.setattr(engine_registry, "get_engine", lambda *a, **kw: object())
        held_during = []

        def translate(bubbles, engine, drama_meta, **kwargs):
            held_during.append(page_server.PIPELINE_LOCK.locked())
            for bubble in bubbles:
                bubble["translated_text"] = "answered"
            return "context"
        monkeypatch.setattr(scanlate_translate, "translate_page_bubbles", translate)
        page_server.set_translation_config(engine="claude", api_key="test-key")
        handler = _post(token, {"images": [{"data": _b64(_png_bytes()),
                                            "content_type": "image/png"}], "store": False})
        assert handler.status == 200
        assert held_during == [False]

    def test_a_reused_page_is_translated_outside_the_pipeline_lock(self, token, fake_pipeline,
                                                                   isolated_db, monkeypatch):
        import db
        from scanlate import scanlate_translate
        from engine_backends import engine_registry
        monkeypatch.setattr(engine_registry, "get_engine", lambda *a, **kw: object())
        page_server.set_translation_config(engine="claude", api_key="test-key")
        drama_id = db.create_drama(title_en="Strip", media_type="manga", source_language="ja")
        body = {"images": [{"data": _b64(_png_bytes()), "content_type": "image/png"}],
                "drama_id": drama_id, "store": True, "filter_pages": False}
        # The fake engine's translation is dropped so the second send has
        # an untranslated stored page to fill.
        monkeypatch.setattr(scanlate_translate, "translate_page_bubbles", lambda *a, **kw: "ctx")
        assert _post(token, body, path="/pages").status == 200
        held_during = []

        def translate(bubbles, engine, drama_meta, **kwargs):
            held_during.append(page_server.PIPELINE_LOCK.locked())
            return "ctx"
        monkeypatch.setattr(scanlate_translate, "translate_page_bubbles", translate)
        assert _post(token, body, path="/pages").status == 200
        assert held_during == [False]

    def test_a_failing_engine_still_returns_the_ocr_text(self, token, fake_pipeline,
                                                         isolated_db, monkeypatch):
        """A translation failure must not throw away real OCR text -- the
        same choice the Scanlate tab makes."""
        from scanlate import scanlate_translate
        from engine_backends import engine_registry
        monkeypatch.setattr(engine_registry, "get_engine", lambda *a, **kw: object())

        def boom(*a, **kw):
            raise ValueError("the engine returned nothing")
        monkeypatch.setattr(scanlate_translate, "translate_page_bubbles", boom)
        page_server.set_translation_config(engine="claude", api_key="test-key")
        handler = _post(token, {"images": [{"data": _b64(_png_bytes()),
                                            "content_type": "image/png"}], "store": False})
        assert handler.status == 200
        page = handler.payload["pages"][0]
        assert page["regions"][0]["source_text"] == "原文"
        assert any("translation failed" in note[1] for note in page["notes"])

    def test_a_page_read_leaves_out_the_slow_stamp_search(self, token, fake_pipeline):
        _post(token, {"images": [{"data": _b64(_png_bytes()),
                                  "content_type": "image/png"}], "store": False})
        assert fake_pipeline["detect"][0]["kwargs"]["art_caption_stamps"] is False

    def test_a_cover_with_only_a_logo_is_left_raw_and_a_page_with_a_balloon_is_not(self):
        logo = {"kind": "caption", "source_text": "标题", "skip": False}
        balloon = {"kind": "bubble", "source_text": "你好", "skip": False}
        assert page_server._is_cover_page([logo, dict(logo)])
        assert not page_server._is_cover_page([logo, dict(logo), dict(logo)])
        assert not page_server._is_cover_page([logo, balloon])

    def test_a_cover_is_not_sent_for_translation(self, token, fake_pipeline):
        page_server.set_translation_config(engine="claude", api_key="test-key")
        bubbles = [{"kind": "caption", "source_text": "标题", "translated_text": "", "skip": False}]
        notes = []
        seconds = page_server._translate_read_page(bubbles, page_server.get_translation_config(), None, None,
                                                   "", notes, False, cover=True)
        assert seconds == 0.0 and fake_pipeline["translate"] == []
        assert bubbles[0]["skip"] is True and page_server._lines_without_english(bubbles) == []

    @staticmethod
    def _cover(*texts):
        return [{"kind": "sign", "source_text": t, "translated_text": "", "skip": False} for t in texts]

    def _read_cover(self, bubbles):
        page_server._translate_read_page(bubbles, page_server.get_translation_config(), None, None,
                                         "", [], False, cover=True)
        return [b["skip"] for b in bubbles]

    @pytest.mark.parametrize("texts", [
        ["标题"],
        ["标题", "副标题"],
        ["最快最稳最好看的漫画！"],
        ["出品：某某工作室"],
    ])
    def test_a_cover_of_titles_and_slogans_stays_raw(self, token, fake_pipeline, texts):
        page_server.set_translation_config(engine="claude", api_key="test-key")
        bubbles = self._cover(*texts)
        assert self._read_cover(bubbles) == [True] * len(texts)
        assert fake_pipeline["translate"] == []

    def test_a_cover_the_person_confirmed_stays_raw_even_with_a_story_caption(self, token, fake_pipeline, monkeypatch):
        monkeypatch.setattr(page_server, "_build_engine", lambda config: object())
        page_server.set_translation_config(engine="claude", api_key="test-key")
        bubbles = self._cover("当你在夜空中寻觅许久后，突然发现——")
        page_server._translate_read_page(bubbles, page_server.get_translation_config(), None, None,
                                         "", [], False, cover_confirmed=True)
        assert bubbles[0]["skip"] is True and fake_pipeline["translate"] == []

    def test_a_story_caption_on_a_cover_is_translated_and_a_title_beside_it_stays_as_drawn(
            self, token, fake_pipeline, monkeypatch):
        monkeypatch.setattr(page_server, "_build_engine", lambda config: object())
        page_server.set_translation_config(engine="claude", api_key="test-key")
        bubbles = self._cover("标题", "当你在夜空中寻觅许久后，突然发现——")
        assert self._read_cover(bubbles) == [True, False]
        assert bubbles[1]["translated_text"] == "the translation"
        assert len(fake_pipeline["translate"]) == 1
        assert page_server._lines_without_english(bubbles) == []

    def test_a_caption_the_engine_returns_nothing_for_still_counts_as_untranslated(self, token, fake_pipeline, monkeypatch):
        from scanlate import scanlate_translate
        monkeypatch.setattr(scanlate_translate, "translate_page_bubbles", lambda bubbles, *a, **k: bubbles)
        monkeypatch.setattr(page_server, "_build_engine", lambda config: object())
        page_server.set_translation_config(engine="claude", api_key="test-key")
        bubbles = self._cover("标题", "当你在夜空中寻觅许久后，突然发现——")
        self._read_cover(bubbles)
        assert page_server._lines_without_english(bubbles) == [bubbles[1]]

    def test_a_cover_the_person_confirmed_is_left_raw_even_with_a_balloon(self, token, fake_pipeline):
        page_server.set_translation_config(engine="claude", api_key="test-key")
        bubbles = [{"kind": "bubble", "source_text": "你好", "translated_text": "", "skip": False}]
        page_server._translate_read_page(bubbles, page_server.get_translation_config(), None, None,
                                         "", [], False, cover=True)
        assert not bubbles[0]["skip"]
        sent_before = len(fake_pipeline["translate"])
        page_server._translate_read_page(bubbles, page_server.get_translation_config(), None, None,
                                         "", [], False, cover_confirmed=True)
        assert bubbles[0]["skip"] is True and len(fake_pipeline["translate"]) == sent_before

    def test_a_page_reports_where_its_time_went_inside_each_step(self, token, fake_pipeline, monkeypatch):
        monkeypatch.setattr(page_server, "_build_engine", lambda config: object())
        handler = _post(token, {"images": [{"data": _b64(_png_bytes()),
                                            "content_type": "image/png"}], "store": False})
        seconds = handler.payload["pages"][0]["seconds"]
        for key in ("read", "translate", "read_wait", "translate_wait", "extras", "reread"):
            assert isinstance(seconds[key], float), key
        assert seconds["reread_changed"] == 0

    def test_the_page_time_log_line_names_the_split(self):
        from services import extension_bridge_service
        text = extension_bridge_service._split_text({"read": 1.0, "read_wait": 0.5, "typeset_wait": 0.2})
        assert text == "; split: read_wait 0.5, typeset_wait 0.2"
        assert extension_bridge_service._split_text({"read": 1.0}) == ""

    def test_an_unstored_page_leaves_no_temp_file_behind(self, token, fake_pipeline,
                                                        isolated_db):
        seen = {}

        from scanlate import scanlate
        real = scanlate.detect_and_ocr_page

        def capture(image_path, *a, **kw):
            seen["path"] = image_path
            return real(image_path, *a, **kw)
        scanlate.detect_and_ocr_page = capture
        try:
            _post(token, {"images": [{"data": _b64(_png_bytes()),
                                      "content_type": "image/png"}], "store": False})
        finally:
            scanlate.detect_and_ocr_page = real
        assert seen["path"] and not os.path.exists(seen["path"])

    def test_a_page_can_be_stored_into_a_drama_with_its_bubbles(self, token, fake_pipeline,
                                                                isolated_db):
        import db
        drama_id = db.create_drama(title_en="Test Manga", media_type="manga",
                                   source_language="ja")
        handler = _post(token, {"images": [{"data": _b64(_png_bytes()),
                                            "content_type": "image/png"}],
                                "drama_id": drama_id, "store": True})
        assert handler.status == 200
        page = handler.payload["pages"][0]
        assert page["stored"] is True and page["page_id"]
        # It went in through the real import path, so the library has the
        # page row and its bubbles.
        assert len(db.list_pages(drama_id)) == 1
        assert db.load_bubbles(page["page_id"])[0]["source_text"] == "原文"

    def test_a_rotate_tagged_jpeg_is_read_upright(self, token, fake_pipeline, isolated_db):
        """A downloaded JPEG stored sideways with an EXIF rotate tag shows
        upright in the browser; its boxes must be found on that view."""
        Image = pytest.importorskip("PIL.Image")
        seen = {}
        from scanlate import scanlate
        real = scanlate.detect_and_ocr_page

        def capture(image_path, *a, **kw):
            with Image.open(image_path) as im:
                seen["size"] = im.size
            return real(image_path, *a, **kw)
        scanlate.detect_and_ocr_page = capture
        img = Image.new("RGB", (900, 600), (240, 240, 240))
        img.paste((10, 10, 10), (100, 100, 300, 300))
        exif = Image.Exif()
        exif[0x0112] = 6     # rotate 90 degrees clockwise to view
        buf = io.BytesIO()
        img.save(buf, format="JPEG", exif=exif)
        try:
            handler = _post(token, {"images": [{"data": _b64(buf.getvalue()),
                                                "content_type": "image/jpeg"}], "store": False})
        finally:
            scanlate.detect_and_ocr_page = real
        assert handler.status == 200
        assert seen["size"] == (600, 900)

    def test_the_dramas_own_source_language_is_used(self, token, fake_pipeline, isolated_db):
        import db
        drama_id = db.create_drama(title_en="JP", media_type="manga", source_language="ja")
        _post(token, {"images": [{"data": _b64(_png_bytes()), "content_type": "image/png"}],
                      "drama_id": drama_id, "store": False})
        assert fake_pipeline["detect"][-1]["language"] == "ja"

    def test_a_title_typed_manga_is_read_right_to_left_and_no_title_leaves_it_to_the_language(
            self, token, fake_pipeline, isolated_db):
        import db
        manga = db.create_drama(title_en="CN", media_type="manga", source_language="zh")
        manhua = db.create_drama(title_en="CN2", media_type="manhua", source_language="zh")
        for drama_id in (manga, manhua, None):
            body = {"images": [{"data": _b64(_png_bytes()), "content_type": "image/png"}], "store": False,
                    "source_language": "zh"}
            if drama_id:
                body["drama_id"] = drama_id
            _post(token, body)
        assert [c["kwargs"]["right_to_left"] for c in fake_pipeline["detect"][-3:]] == [True, False, None]

    def test_an_unknown_drama_is_refused(self, token, fake_pipeline, isolated_db):
        handler = _post(token, {"images": [{"data": _b64(_png_bytes()),
                                            "content_type": "image/png"}],
                                "drama_id": 999999})
        assert handler.status == 404

    def test_health_lists_the_dramas_the_extension_can_send_to(self, token, isolated_db):
        import db
        drama_id = db.create_drama(title_en="Pick me", media_type="manhua")
        payload = _get(token).payload
        assert payload["ok"] is True
        assert any(d["id"] == drama_id and d["title"] == "Pick me"
                   for d in payload["dramas"])


class TestSeveralImagesAtOnce:
    def test_obvious_non_pages_are_dropped_by_the_existing_filter(self, token, fake_pipeline,
                                                                 isolated_db):
        """Reuses `sources/generic_import.py`'s filter rather than a
        second implementation in JavaScript that would drift from it."""
        pages = [{"data": _b64(_png_bytes(800, 1200, (240, 240 - i * 20, 240))),
                  "content_type": "image/png",
                  "key": f"p{i}", "url": f"https://site.invalid/p{i}.png"} for i in range(3)]
        icon = {"data": _b64(_png_bytes(48, 48)), "content_type": "image/png",
                "key": "icon", "url": "https://site.invalid/icon.png"}
        handler = _post(token, {"images": pages + [icon], "store": False,
                                "source_url": "https://site.invalid/chapter/1"},
                        path="/pages")
        assert handler.status == 200
        assert [p["key"] for p in handler.payload["pages"]] == ["p0", "p1", "p2"]
        assert [s["key"] for s in handler.payload["skipped"]] == ["icon"]

    def test_a_single_deliberate_send_is_never_filtered_away(self, token, fake_pipeline,
                                                            isolated_db):
        """A person pointing at one image means that image, even if it is
        small enough that the page filter would have dropped it."""
        handler = _post(token, {"images": [{"data": _b64(_png_bytes(120, 120)),
                                            "content_type": "image/png"}], "store": False})
        assert handler.status == 200
        assert len(handler.payload["pages"]) == 1

    def test_a_set_with_nothing_page_shaped_is_refused_clearly(self, token, fake_pipeline,
                                                              isolated_db):
        icons = [{"data": _b64(_png_bytes(40, 40 + i, (10 * i, 20, 30))),
                  "content_type": "image/png",
                  "key": f"i{i}", "url": f"https://site.invalid/i{i}.png"} for i in range(3)]
        handler = _post(token, {"images": icons, "store": False,
                                "source_url": "https://site.invalid/x"}, path="/pages")
        assert handler.status == 422
        # The phone keeps PC download on for a filtered batch only when it can tell it apart.
        assert handler.payload == {"error": "none of those images look like comic pages",
                                   "code": "no_comic_pages"}


class TestTranslatingCapturedText:
    """Step 96's text-capture mode: `/text` runs the same security checks
    as `/page`/`/pages` (covered generically above, since `_check_access`
    is shared code) plus its own input rules, then funnels into
    `standalone.standalone_translate` -- the same function
    `tabs/translate_tab.py` already uses -- rather than a second
    translation path.
    """

    def _post_text(self, token, **payload):
        body = {"text": "some captured page text"}
        body.update(payload)
        return _post(token, body, path="/text")

    def test_text_is_required(self, token):
        assert self._post_text(token, text="").status == 400
        assert self._post_text(token, text="   ").status == 400

    def test_oversized_text_is_refused(self, token):
        handler = self._post_text(token, text="x" * (page_server.MAX_TEXT_CHARS + 1))
        assert handler.status == 413

    def test_an_unknown_language_is_refused(self, token):
        assert self._post_text(token, source_language="fr").status == 400

    def test_source_and_target_must_differ(self, token):
        assert self._post_text(token, source_language="en", target_language="en").status == 400

    def test_one_side_must_be_english(self, token):
        """standalone_translate only ever translates one side of a pair
        with English -- see its own docstring -- so a zh->ja request must
        be refused rather than silently mistranslated."""
        handler = self._post_text(token, source_language="zh", target_language="ja")
        assert handler.status == 400

    def test_with_no_engine_configured_the_source_text_still_comes_back(self, token, isolated_db):
        handler = self._post_text(token, text="原文内容")
        assert handler.status == 200
        payload = handler.payload
        assert payload["source_text"] == "原文内容"
        assert payload["translated_text"] == ""
        assert any("no translation engine" in note[1] for note in payload["notes"])
        assert payload["saved_to_history"] is False

    def test_a_configured_engine_translates_and_saves_to_history(self, token, isolated_db,
                                                                 monkeypatch):
        from engine_backends import engine_registry

        class _FakeEngine:
            name = "claude"

            def translate_batch(self, chunks, context):
                return [f"[TEST] {c}" for c in chunks]

        monkeypatch.setattr(engine_registry, "get_engine", lambda *a, **kw: _FakeEngine())
        page_server.set_translation_config(engine="claude", api_key="test-key")
        handler = self._post_text(token, text="原文内容", source_language="zh",
                                  target_language="en")
        assert handler.status == 200
        payload = handler.payload
        assert payload["translated_text"] == "[TEST] 原文内容"
        assert payload["saved_to_history"] is True

        import db
        history = db.list_translate_history()
        assert history and history[0]["source_text"] == "原文内容"
        assert history[0]["translated_text"] == "[TEST] 原文内容"

    def test_store_false_skips_history(self, token, isolated_db, monkeypatch):
        from engine_backends import engine_registry

        class _FakeEngine:
            name = "claude"

            def translate_batch(self, chunks, context):
                return [f"[TEST] {c}" for c in chunks]

        monkeypatch.setattr(engine_registry, "get_engine", lambda *a, **kw: _FakeEngine())
        page_server.set_translation_config(engine="claude", api_key="test-key")
        handler = self._post_text(token, text="原文内容", store=False)
        assert handler.payload["saved_to_history"] is False

        import db
        assert db.list_translate_history() == []

    def test_a_failing_engine_still_returns_the_captured_text(self, token, isolated_db,
                                                              monkeypatch):
        """A translation failure must not throw away the captured text --
        the same choice translate_image makes on this failure."""
        from engine_backends import engine_registry

        class _BoomEngine:
            name = "claude"

            def translate_batch(self, chunks, context):
                raise ValueError("the engine returned nothing")

        monkeypatch.setattr(engine_registry, "get_engine", lambda *a, **kw: _BoomEngine())
        page_server.set_translation_config(engine="claude", api_key="test-key")
        handler = self._post_text(token, text="原文内容")
        assert handler.status == 200
        payload = handler.payload
        assert payload["source_text"] == "原文内容"
        assert payload["translated_text"] == ""
        assert any("translation failed" in note[1] for note in payload["notes"])
        assert payload["saved_to_history"] is False

    def test_an_unsupported_direction_is_refused_with_a_clear_message(self, token, isolated_db,
                                                                      monkeypatch):
        from engine_backends import standalone, engine_registry
        monkeypatch.setattr(standalone, "standalone_direction_support",
                            lambda *a: (False, "Not supported."))

        class _FakeEngine:
            name = "fake_mt"

            def translate_batch(self, chunks, context):
                return list(chunks)

        monkeypatch.setattr(engine_registry, "get_engine", lambda *a, **kw: _FakeEngine())
        page_server.set_translation_config(engine="fake_mt", api_key="local")
        handler = self._post_text(token, text="hello there", source_language="en",
                                  target_language="zh")
        assert handler.status == 422


class TestStartingTheServer:
    def test_it_starts_once_per_process(self, monkeypatch):
        started = []
        monkeypatch.setattr(page_server, "_server_started", False)
        monkeypatch.setattr(page_server, "serve",
                            lambda port, generation=None: started.append(port))
        assert page_server.ensure_server_started(port=18756) is True
        assert page_server.ensure_server_started(port=18756) is False
        assert started == [18756]

    def test_it_binds_loopback_only(self, monkeypatch):
        """The bind address is the first line of defence; the per-request
        peer check is the second."""
        bound = {}

        class FakeServer:
            def __init__(self, address, handler):
                bound["address"] = address
            def serve_forever(self):
                pass

        monkeypatch.setattr(page_server, "ThreadingHTTPServer", FakeServer)
        monkeypatch.setattr(page_server, "_server", None)   # serve() registers its server
        page_server.serve(18757)
        assert bound["address"][0] == "127.0.0.1"

    def test_a_second_bind_on_a_taken_port_fails_on_windows_too(self, monkeypatch):
        """Two installs must not share the bridge port: the server must not ask for
        address reuse on Windows, where that would allow the second bind."""
        captured = {}

        class FakeServer:
            allow_reuse_address = True

            def __init__(self, address, handler):
                captured["reuse"] = type(self).allow_reuse_address

            def serve_forever(self):
                pass

        monkeypatch.setattr(page_server, "ThreadingHTTPServer", FakeServer)
        monkeypatch.setattr(page_server, "_server", None)
        monkeypatch.setattr(page_server.sys, "platform", "win32")
        page_server.serve(18759)
        assert captured["reuse"] is False

    def test_a_port_conflict_is_reported_not_claimed_as_running(self, monkeypatch):
        monkeypatch.setattr(page_server, "_server_started", False)

        def boom(port, generation=None):
            raise OSError("address already in use")
        monkeypatch.setattr(page_server, "serve", boom)
        page_server.ensure_server_started(port=18758)
        for _ in range(100):
            if not page_server.server_running():
                break
            threading.Event().wait(0.01)
        assert page_server.server_running() is False


def _free_port():
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_until(predicate, seconds=5.0):
    deadline = threading.Event()
    for _ in range(int(seconds / 0.01)):
        if predicate():
            return True
        deadline.wait(0.01)
    return predicate()


class TestStoppingTheServer:
    """Turning the bridge off stops it in this process, so these drive a
    real loopback server on a free port."""

    @pytest.fixture(autouse=True)
    def _fresh_server(self, monkeypatch):
        monkeypatch.setattr(page_server, "_server", None)
        monkeypatch.setattr(page_server, "_server_started", False)
        yield
        page_server.stop_server()

    def _start(self):
        port = _free_port()
        assert page_server.ensure_server_started(port=port) is True
        assert _wait_until(lambda: page_server._server is not None)
        return port

    def _health(self, conn, token):
        conn.request("GET", "/health", headers={page_server.TOKEN_HEADER: token})
        r = conn.getresponse()
        return r.status, r.read().decode("utf-8")

    def test_stop_closes_the_port_and_a_start_reopens_it(self, token):
        import http.client
        port = self._start()
        assert self._health(http.client.HTTPConnection("127.0.0.1", port, timeout=5), token)[0] == 200
        assert page_server.stop_server() is True
        assert page_server.server_running() is False
        with pytest.raises(ConnectionRefusedError):
            self._health(http.client.HTTPConnection("127.0.0.1", port, timeout=5), token)
        assert page_server.ensure_server_started(port=port) is True
        assert _wait_until(lambda: page_server._server is not None)
        assert self._health(http.client.HTTPConnection("127.0.0.1", port, timeout=5), token)[0] == 200

    def test_a_kept_alive_connection_is_refused_after_stop(self, token):
        """The extension's fetch may reuse a connection accepted before the
        stop; that connection must not go on serving."""
        import http.client
        port = self._start()
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        assert self._health(conn, token)[0] == 200
        page_server.stop_server()
        status, body = self._health(conn, token)
        assert status == 503
        assert token not in body and "dramas" not in body
        assert "Settings > Browser extension" in body

    def test_stop_does_not_wait_for_an_in_flight_request(self, token, monkeypatch):
        import http.client
        import time
        entered, release = threading.Event(), threading.Event()

        def slow_engine(config):
            entered.set()
            release.wait(10)
            return None
        monkeypatch.setattr(page_server, "_build_engine", slow_engine)
        port = self._start()
        result = {}

        def in_flight():
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
            result["status"] = self._health(conn, token)[0]
        worker = threading.Thread(target=in_flight)
        worker.start()
        assert entered.wait(5)
        began = time.monotonic()
        assert page_server.stop_server() is True
        assert time.monotonic() - began < 3
        release.set()
        worker.join(10)
        assert result.get("status") == 200

    def test_a_stop_while_the_server_is_still_binding_wins(self, monkeypatch):
        """A start's thread may not have bound yet when the bridge is turned
        off; it must close what it binds rather than serve."""
        binding, release = threading.Event(), threading.Event()
        made = []

        class SlowServer:
            def __init__(self, address, handler):
                self.calls = []
                made.append(self)
                binding.set()
                release.wait(5)

            def serve_forever(self):
                self.calls.append("serve")

            def server_close(self):
                self.calls.append("close")
        monkeypatch.setattr(page_server, "ThreadingHTTPServer", SlowServer)
        page_server.ensure_server_started(port=_free_port())
        assert binding.wait(5)
        assert page_server.stop_server() is False
        release.set()
        assert _wait_until(lambda: made and made[0].calls)
        assert made[0].calls == ["close"]
        assert page_server._server is None and page_server.server_running() is False


class TestTheConfigBridge:
    def test_settings_push_reaches_the_server_thread(self):
        page_server.set_translation_config(engine="deepseek", api_key="k",
                                           tesseract_cmd="/usr/bin/tesseract")
        config = page_server.get_translation_config()
        assert config["engine"] == "deepseek"
        assert config["tesseract_cmd"] == "/usr/bin/tesseract"

    def test_an_unknown_setting_is_ignored_rather_than_raising(self):
        page_server.set_translation_config(not_a_real_setting=1)
        assert "not_a_real_setting" not in page_server.get_translation_config()

    def test_no_engine_without_a_key(self):
        page_server.set_translation_config(engine="claude", api_key="")
        assert page_server._build_engine(page_server.get_translation_config()) is None

    def test_an_engine_name_this_build_does_not_know_reads_as_none(self, isolated_db):
        """/health answers "is an engine configured?" the same way, so a
        stale or misspelled name must not fail the health check."""
        page_server.set_translation_config(engine="not_a_real_engine", api_key="k")
        assert page_server._build_engine(page_server.get_translation_config()) is None
        assert _get(page_server.load_or_create_token()).status == 200


def _distinct_page(i):
    return {"data": _b64(_png_bytes(800, 1200, (240 - i * 3, 200 + i, 120 + i * 2))),
            "content_type": "image/png", "key": f"p{i}",
            "url": f"https://site.invalid/p{i}.png"}


class TestAWholeChapterIsAccountedFor:
    def test_health_reports_the_apps_port_for_the_open_link(self, token, monkeypatch):
        monkeypatch.setattr(page_server, "_app_port", None)
        assert "app_port" not in _get(token).payload
        page_server.set_app_port(8711)
        assert _get(token).payload["app_port"] == 8711

    def test_health_advertises_the_per_request_cap_so_the_extension_batches_to_it(self, token):
        handler = _get(token)
        assert handler.payload["max_images_per_request"] == page_server.MAX_IMAGES_PER_REQUEST

    def test_every_page_of_a_full_request_is_stored_in_order(self, token, fake_pipeline,
                                                            isolated_db):
        import db
        drama_id = db.create_drama(title_en="Chapter", media_type="comic")
        n = page_server.MAX_IMAGES_PER_REQUEST
        handler = _post(token, {"images": [_distinct_page(i) for i in range(n)],
                                "drama_id": drama_id, "store": True,
                                "source_url": "https://site.invalid/c/1"}, path="/pages")
        assert handler.status == 200
        body = handler.payload
        assert (body["received"], body["stored"], body["failed"]) == (n, n, [])
        assert len(db.list_pages(drama_id)) == n

    def test_one_page_failing_does_not_lose_the_others_and_is_named(self, token, fake_pipeline,
                                                                   isolated_db, monkeypatch):
        from scanlate import scanlate
        real = scanlate.detect_and_ocr_page
        seen = {"n": 0}

        def flaky(path, lang, **kw):
            seen["n"] += 1
            if seen["n"] == 2:
                raise RuntimeError("model fell over with key sk-secret1234567890abcd")
            return real(path, lang, **kw)

        monkeypatch.setattr(scanlate, "detect_and_ocr_page", flaky)
        handler = _post(token, {"images": [_distinct_page(i) for i in range(4)], "store": False,
                                "source_url": "https://site.invalid/c/1"}, path="/pages")
        assert handler.status == 200
        body = handler.payload
        assert [p["key"] for p in body["pages"]] == ["p0", "p2", "p3"]
        assert [f["key"] for f in body["failed"]] == ["p1"]
        assert "sk-secret1234567890abcd" not in json.dumps(body)
        assert body["received"] == 4

    def test_a_blank_page_is_reported_not_stored(self, token, fake_pipeline, isolated_db):
        import db
        drama_id = db.create_drama(title_en="Chapter", media_type="comic")
        blank = {"data": _b64(_png_bytes(800, 1200, (245, 240, 225), blank=True)),
                 "content_type": "image/png", "key": "blank",
                 "url": "https://site.invalid/blank.png"}
        handler = _post(token, {"images": [_distinct_page(0), blank, _distinct_page(2)],
                                "drama_id": drama_id, "store": True, "filter_pages": False},
                        path="/pages")
        body = handler.payload
        assert [f["key"] for f in body["failed"]] == ["blank"]
        assert "blank" in body["failed"][0]["error"]
        assert body["stored"] == 2
        assert len(db.list_pages(drama_id)) == 2

    def test_a_single_blank_send_is_refused_not_stored(self, token, fake_pipeline, isolated_db):
        import db
        drama_id = db.create_drama(title_en="Chapter", media_type="comic")
        blank = {"data": _b64(_png_bytes(800, 1200, (245, 240, 225), blank=True)),
                 "content_type": "image/png", "key": "blank"}
        handler = _post(token, {"images": [blank], "drama_id": drama_id, "store": True})
        assert handler.status == 200
        assert handler.payload["failed"][0]["key"] == "blank"
        assert db.list_pages(drama_id) == []

    def _flat_send(self, token, flat, store):
        import db
        drama_id = db.create_drama(title_en="Chapter", media_type="comic")
        pages = [{"data": _b64(_png_bytes(800, 1200 + i, colour, blank=True)),
                  "content_type": "image/png", "key": f"f{i}"} for i, colour in enumerate(flat)]
        return _post(token, {"images": [_distinct_page(0), *pages, _distinct_page(2)],
                             "drama_id": drama_id, "store": store, "filter_pages": False},
                     path="/pages").payload

    def test_one_plain_black_page_among_drawn_ones_is_kept_in_a_quick_read(self, token, fake_pipeline,
                                                                            isolated_db):
        body = self._flat_send(token, [(0, 0, 0)], False)
        assert body["failed"] == []
        assert [p["key"] for p in body["pages"]] == ["p0", "f0", "p2"]

    def test_a_saved_send_still_refuses_a_plain_black_page(self, token, fake_pipeline, isolated_db):
        body = self._flat_send(token, [(0, 0, 0)], True)
        assert [f["key"] for f in body["failed"]] == ["f0"]
        assert body["stored"] == 2

    def test_a_dark_mode_canvas_is_still_undrawn(self, token, fake_pipeline, isolated_db):
        body = self._flat_send(token, [(0x11, 0x11, 0x11)], False)
        assert [f["key"] for f in body["failed"]] == ["f0"]

    def test_several_white_pages_in_one_batch_are_still_undrawn(self, token, fake_pipeline, isolated_db):
        body = self._flat_send(token, [(255, 255, 255)] * 2, False)
        assert sorted(f["key"] for f in body["failed"]) == ["f0", "f1"]
        assert [p["key"] for p in body["pages"]] == ["p0", "p2"]

    def test_stored_is_zero_when_not_saving(self, token, fake_pipeline, isolated_db):
        handler = _post(token, {"images": [_distinct_page(0)], "store": False})
        assert handler.payload["stored"] == 0
        assert handler.payload["received"] == 1


class TestAPageFailureNeverLeaksOrLeavesDebris:
    def test_a_windows_path_in_an_error_is_not_in_the_response(self, token, fake_pipeline,
                                                              isolated_db, monkeypatch):
        from scanlate import scanlate
        leak = r"C:\Users\alice\AppData\Baihe\library\pages\page_0001.png"

        def boom(path, lang, **kw):
            raise ValueError(f"Could not read image: {leak}")

        monkeypatch.setattr(scanlate, "detect_and_ocr_page", boom)
        handler = _post(token, {"images": [_distinct_page(0), _distinct_page(1)], "store": False},
                        path="/pages")
        wire = json.dumps(handler.payload)
        assert "alice" not in wire and "AppData" not in wire
        assert [f["key"] for f in handler.payload["failed"]] == ["p0", "p1"]
        assert all(f["error"] for f in handler.payload["failed"])

    def test_an_oserror_path_is_not_in_the_response(self, token, fake_pipeline, isolated_db,
                                                   monkeypatch):
        from scanlate import scanlate
        def boom(path, lang, **kw):
            raise OSError(28, "No space left on device", r"C:\Users\alice\lib\x.png")

        monkeypatch.setattr(scanlate, "detect_and_ocr_page", boom)
        handler = _post(token, {"images": [_distinct_page(0)], "store": False})
        assert "alice" not in json.dumps(handler.payload)

    def test_a_failed_stored_page_is_rolled_back_so_a_retry_does_not_duplicate(
            self, token, fake_pipeline, isolated_db, monkeypatch):
        import db
        from scanlate import scanlate
        drama_id = db.create_drama(title_en="Chapter", media_type="comic")
        real = scanlate.detect_and_ocr_page
        state = {"fail": True}

        def flaky(path, lang, **kw):
            if state["fail"]:
                raise RuntimeError("model fell over")
            return real(path, lang, **kw)

        monkeypatch.setattr(scanlate, "detect_and_ocr_page", flaky)
        body = {"images": [_distinct_page(0)], "drama_id": drama_id, "store": True}
        first = _post(token, body).payload
        assert first["stored"] == 0 and len(first["failed"]) == 1
        assert db.list_pages(drama_id) == []
        state["fail"] = False
        _post(token, body)
        assert len(db.list_pages(drama_id)) == 1

    def test_a_headroom_error_stops_the_request_once(self, token, fake_pipeline, isolated_db,
                                                    monkeypatch):
        import db
        from scanlate import scanlate
        from memory_headroom import HeadroomError
        drama_id = db.create_drama(title_en="Chapter", media_type="comic")
        calls = {"n": 0}

        def no_memory(path, lang, **kw):
            calls["n"] += 1
            raise HeadroomError("Not loading the OCR model: Keep free graphics memory")

        monkeypatch.setattr(scanlate, "detect_and_ocr_page", no_memory)
        handler = _post(token, {"images": [_distinct_page(i) for i in range(5)],
                                "drama_id": drama_id, "store": True,
                                "filter_pages": False}, path="/pages")
        body = handler.payload
        assert calls["n"] == 1
        assert len(body["failed"]) == 1 and body["stopped"]
        assert body["stored"] == 0
        assert db.list_pages(drama_id) == []

    def test_recapturing_the_same_page_reuses_it_instead_of_duplicating(
            self, token, fake_pipeline, isolated_db):
        import db
        drama_id = db.create_drama(title_en="Chapter", media_type="comic")
        body = {"images": [_distinct_page(0), _distinct_page(1)], "drama_id": drama_id,
                "store": True, "filter_pages": False}
        _post(token, body, path="/pages")
        second = _post(token, body, path="/pages").payload
        assert len(db.list_pages(drama_id)) == 2
        assert second["stored"] == 2

    def test_a_huge_canvas_is_not_decoded_for_the_blank_check(self):
        Image = pytest.importorskip("PIL.Image")
        # Over the blank check's own cap but under Pillow's decompression
        # bomb error threshold (twice MAX_IMAGE_PIXELS), so only that cap keeps this flat (hence blank) canvas
        # from being called blank.
        side = 11000
        assert side * side > page_capture_checks.BLANK_CHECK_MAX_PIXELS
        assert side * side < 2 * Image.MAX_IMAGE_PIXELS
        img = Image.new("1", (side, side))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        assert page_capture_checks.flat_colour(buf.getvalue()) is None
        assert page_capture_checks.flat_colour(_png_bytes(blank=True)) == (240, 240, 240)

    def test_which_flat_pages_count_as_undrawn(self):
        def page(key, colour, blank=True):
            return {"key": key, "content": _png_bytes(200, 300, colour, blank=blank)}

        def undrawn(images, keep_plain=True):
            flat = page_capture_checks.FlatPages(images, keep_plain=keep_plain)
            return {image["key"] for image in images if flat.undrawn(image)}
        drawn = page("d", (240, 240, 240), blank=False)
        black, white = page("b", (0, 0, 0)), page("w", (255, 255, 255))
        # One of each plain tone beside a drawn page: both are printed pages.
        assert undrawn([drawn, black, white]) == set()
        assert undrawn([drawn, black, white], keep_plain=False) == {"b", "w"}
        # A flat page in some other colour, dark-mode grey included, is a reader's empty canvas.
        assert undrawn([drawn, page("c", (245, 240, 225)), page("g", (17, 17, 17))]) == {"c", "g"}
        # Alone, nothing tells an intermission page from an unpainted one.
        assert undrawn([black]) == {"b"}
        assert undrawn([drawn, black, page("b2", (2, 2, 2))]) == {"b", "b2"}


class TestRecapturingKeepsSavedWork:
    def _first_capture(self, token, isolated_db, monkeypatch):
        import db
        drama_id = db.create_drama(title_en="Chapter", media_type="comic")
        monkeypatch.setattr(page_server, "_build_engine", lambda config: object())
        body = {"images": [_distinct_page(0)], "drama_id": drama_id, "store": True}
        _post(token, body)
        page = db.list_pages(drama_id)[0]
        bubbles = db.load_bubbles(page["id"])
        bubbles[0]["translated_text"] = "my correction"
        db.save_bubbles(page["id"], bubbles)
        return drama_id, page, body

    @pytest.mark.parametrize("engine", ["works", "fails", "unset"])
    def test_a_corrected_translation_survives_a_recapture(
            self, token, fake_pipeline, isolated_db, monkeypatch, engine):
        import db
        from scanlate import scanlate_translate
        drama_id, page, body = self._first_capture(token, isolated_db, monkeypatch)
        if engine == "unset":
            monkeypatch.setattr(page_server, "_build_engine", lambda config: None)
        elif engine == "fails":
            def boom(*a, **kw):
                raise RuntimeError("engine down")
            monkeypatch.setattr(scanlate_translate, "translate_page_bubbles", boom)
        reads = len(fake_pipeline["detect"])
        second = _post(token, body).payload
        assert len(fake_pipeline["detect"]) == reads
        assert [b["translated_text"] for b in db.load_bubbles(page["id"])] == ["my correction"]
        assert len(db.list_pages(drama_id)) == 1
        assert second["failed"] == [] and second["stored"] == 1
        assert second["already_stored"] == 1
        assert second["pages"][0]["regions"][0]["translated_text"] == "my correction"

    def _page_with_one_gap(self, token, isolated_db, monkeypatch):
        import db
        drama_id, page, body = self._first_capture(token, isolated_db, monkeypatch)
        bubbles = db.load_bubbles(page["id"])
        gap = {k: v for k, v in bubbles[0].items() if k != "id"}
        gap.update(translated_text="", source_text="空")
        db.save_bubbles(page["id"], bubbles + [gap])
        return page, body

    def test_a_recapture_translates_only_the_bubbles_still_empty(
            self, token, fake_pipeline, isolated_db, monkeypatch):
        import db
        page, body = self._page_with_one_gap(token, isolated_db, monkeypatch)
        reads = len(fake_pipeline["detect"])
        second = _post(token, body).payload
        assert len(fake_pipeline["detect"]) == reads
        assert [b["translated_text"] for b in db.load_bubbles(page["id"])] == [
            "my correction", "the translation"]
        assert second["pages"][0]["notes"] == []

    def test_a_recapture_without_an_engine_points_to_scanlate(
            self, token, fake_pipeline, isolated_db, monkeypatch):
        import db
        page, body = self._page_with_one_gap(token, isolated_db, monkeypatch)
        monkeypatch.setattr(page_server, "_build_engine", lambda config: None)
        second = _post(token, body).payload
        assert [b["translated_text"] for b in db.load_bubbles(page["id"])] == ["my correction", ""]
        assert second["pages"][0]["notes"] == [
            ["warning", "already in the library; translate it in Scanlate"]]

    def test_a_failing_engine_on_a_recapture_leaves_every_bubble_as_it_was(
            self, token, fake_pipeline, isolated_db, monkeypatch):
        import db
        from scanlate import scanlate_translate
        page, body = self._page_with_one_gap(token, isolated_db, monkeypatch)

        def boom(*a, **kw):
            raise RuntimeError("engine down")
        monkeypatch.setattr(scanlate_translate, "translate_page_bubbles", boom)
        second = _post(token, body).payload
        assert [b["translated_text"] for b in db.load_bubbles(page["id"])] == ["my correction", ""]
        assert second["pages"][0]["notes"][0][0] == "warning"

    def test_a_partial_answer_on_a_recapture_keeps_the_lines_it_did_translate(
            self, token, fake_pipeline, isolated_db, monkeypatch):
        import db
        from scanlate import scanlate_translate
        page, body = self._page_with_one_gap(token, isolated_db, monkeypatch)
        bubbles = db.load_bubbles(page["id"])
        second_gap = {k: v for k, v in bubbles[1].items() if k != "id"}
        second_gap.update(source_text="又")
        db.save_bubbles(page["id"], bubbles + [second_gap])

        def answers_one(bubbles, engine, drama_meta, **kwargs):
            bubbles[0]["translated_text"] = "the translation"
            raise RuntimeError("1 of 2 regions weren't translated")
        monkeypatch.setattr(scanlate_translate, "translate_page_bubbles", answers_one)
        again = _post(token, body).payload["pages"][0]
        assert [b["translated_text"] for b in db.load_bubbles(page["id"])] == [
            "my correction", "the translation", ""]
        assert again["untranslated_lines"] == 1
        assert "translation failed" in again["notes"][0][1]

    def test_a_translation_typed_during_the_llm_call_is_not_overwritten(
            self, token, fake_pipeline, isolated_db, monkeypatch):
        import db
        from scanlate import scanlate_translate
        page, body = self._page_with_one_gap(token, isolated_db, monkeypatch)
        gap_id = db.load_bubbles(page["id"])[1]["id"]
        rev = db.get_page(page["id"])["rev"]

        def translate_while_someone_types(bubbles, engine, drama_meta, **kwargs):
            db.update_bubble_fields(gap_id, {"translated_text": "typed meanwhile"})
            for b in bubbles:
                b["translated_text"] = "the translation"
            return "ctx"
        monkeypatch.setattr(scanlate_translate, "translate_page_bubbles", translate_while_someone_types)
        second = _post(token, body).payload
        assert [b["translated_text"] for b in db.load_bubbles(page["id"])] == [
            "my correction", "typed meanwhile"]
        assert db.get_page(page["id"])["rev"] == rev + 1
        assert second["failed"] == []
        assert "changed meanwhile" in second["pages"][0]["notes"][0][1]

    def test_filling_a_gap_bumps_the_page_rev(
            self, token, fake_pipeline, isolated_db, monkeypatch):
        import db
        page, body = self._page_with_one_gap(token, isolated_db, monkeypatch)
        rev = db.get_page(page["id"])["rev"]
        _post(token, body)
        assert db.get_page(page["id"])["rev"] == rev + 1

    def test_an_empty_reused_page_written_to_meanwhile_is_left_alone(
            self, token, fake_pipeline, isolated_db, monkeypatch):
        import db
        from scanlate import scanlate_translate
        drama_id, page, body = self._first_capture(token, isolated_db, monkeypatch)
        db.save_bubbles(page["id"], [])

        def translate_while_a_job_saves(bubbles, engine, drama_meta, **kwargs):
            # The read is stored before translating, so a job's write lands on it.
            saved = db.load_bubbles(page["id"])
            db.update_bubble_fields(saved[0]["id"], {"translated_text": "job's"},
                                    expected={"translated_text": saved[0]["translated_text"],
                                              "source_text": saved[0]["source_text"]},
                                    page_id=page["id"])
            for b in bubbles:
                b["translated_text"] = "mine"
            return "ctx"
        monkeypatch.setattr(scanlate_translate, "translate_page_bubbles", translate_while_a_job_saves)
        second = _post(token, body).payload
        assert [b["translated_text"] for b in db.load_bubbles(page["id"])] == ["job's"]
        assert second["failed"] == []
        assert "changed meanwhile" in second["pages"][0]["notes"][-1][1]

    def test_a_shared_page_keeps_its_bubbles_and_other_chapters_context(
            self, token, fake_pipeline, isolated_db, monkeypatch):
        import db
        drama_id, page, body = self._first_capture(token, isolated_db, monkeypatch)
        context = dict(page_turns._contexts)
        chapter_two = {"images": [_distinct_page(0), _distinct_page(1)], "drama_id": drama_id,
                       "store": True, "filter_pages": False}
        result = _post(token, chapter_two, path="/pages").payload
        assert len(db.list_pages(drama_id)) == 2
        assert result["stored"] == 2 and result["already_stored"] == 1
        assert [b["translated_text"] for b in db.load_bubbles(page["id"])] == ["my correction"]
        assert fake_pipeline["translate"][-1]["kwargs"]["previous_context"] == context.get(
            str(drama_id), "")

    def test_a_saved_page_without_bubbles_is_read_again(
            self, token, fake_pipeline, isolated_db, monkeypatch):
        import db
        drama_id, page, body = self._first_capture(token, isolated_db, monkeypatch)
        db.save_bubbles(page["id"], [])
        reads = len(fake_pipeline["detect"])
        _post(token, body)
        assert len(fake_pipeline["detect"]) == reads + 1
        assert len(db.load_bubbles(page["id"])) == 1

    def test_the_stored_page_is_the_one_this_request_added(self, isolated_db, monkeypatch):
        import db
        from sources import pipeline
        drama_id = db.create_drama(title_en="Chapter", media_type="comic")
        real = pipeline.add_page_images
        foreign = {}

        def racing(did, images, ids_out=None, chapter=None):
            added = real(did, images, ids_out=ids_out, chapter=chapter)
            # Another writer's page lands before this caller looks.
            foreign["id"] = db.create_page(did, 99, "pages/page_0099.png", 1, 1)
            return added

        monkeypatch.setattr(pipeline, "add_page_images", racing)
        page = page_server._store_page(drama_id, _png_bytes(), ".png")
        assert page["id"] != foreign["id"]
        pipeline._discard_pages(drama_id, [page["id"]])
        assert [p["id"] for p in db.list_pages(drama_id)] == [foreign["id"]]


class TestConcurrentCapturesOfOneTitle:
    """Translation runs outside PIPELINE_LOCK, so a stored page is visible
    to other requests while its LLM call is still running."""

    WAIT = 5.0

    def _drama(self, monkeypatch):
        import db
        monkeypatch.setattr(page_server, "_build_engine", lambda config: object())
        return db.create_drama(title_en="Chapter", media_type="comic")

    def _blocking_translate(self, monkeypatch):
        from scanlate import scanlate_translate
        state = {"calls": [], "entered": threading.Event(), "release": threading.Event()}

        def translate(bubbles, engine, drama_meta, **kwargs):
            n = len(state["calls"]) + 1
            state["calls"].append(kwargs.get("previous_context"))
            if n == 1:
                state["entered"].set()
                assert state["release"].wait(self.WAIT)
            for b in bubbles:
                b["translated_text"] = "the translation"
            return f"context after call {n}"
        monkeypatch.setattr(scanlate_translate, "translate_page_bubbles", translate)
        return state

    def _in_thread(self, token, body):
        out = {}
        worker = threading.Thread(target=lambda: out.update(handler=_post(token, body)))
        worker.start()
        return worker, out

    def test_a_recapture_during_the_llm_call_makes_no_second_call(
            self, token, fake_pipeline, isolated_db, monkeypatch):
        import db
        drama_id = self._drama(monkeypatch)
        state = self._blocking_translate(monkeypatch)
        saw_busy = threading.Event()
        real_claim = page_turns.claim_page

        def claim(page_id):
            theirs, mine = real_claim(page_id)
            if theirs is not None:
                saw_busy.set()
            return theirs, mine
        monkeypatch.setattr(page_turns, "claim_page", claim)
        body = {"images": [_distinct_page(0)], "drama_id": drama_id, "store": True}
        first, first_out = self._in_thread(token, body)
        assert state["entered"].wait(self.WAIT)
        second, second_out = self._in_thread(token, body)
        assert saw_busy.wait(self.WAIT)
        state["release"].set()
        first.join(self.WAIT)
        second.join(self.WAIT)
        assert not first.is_alive() and not second.is_alive()
        assert len(state["calls"]) == 1
        again = second_out["handler"].payload
        assert again["failed"] == [] and again["already_stored"] == 1
        assert again["pages"][0]["regions"][0]["translated_text"] == "the translation"
        assert again["pages"][0]["untranslated_lines"] == 0
        assert first_out["handler"].payload["failed"] == []
        assert len(db.list_pages(drama_id)) == 1

    def test_a_recapture_that_outwaits_the_bound_says_so_without_translating(
            self, token, fake_pipeline, isolated_db, monkeypatch):
        drama_id = self._drama(monkeypatch)
        state = self._blocking_translate(monkeypatch)
        monkeypatch.setattr(page_turns, "INFLIGHT_WAIT_SECONDS", 0.05)
        body = {"images": [_distinct_page(0)], "drama_id": drama_id, "store": True}
        first, _ = self._in_thread(token, body)
        assert state["entered"].wait(self.WAIT)
        again = _post(token, body).payload
        state["release"].set()
        first.join(self.WAIT)
        assert not first.is_alive()
        assert len(state["calls"]) == 1
        assert again["failed"] == [] and again["already_stored"] == 1
        assert "still being translated" in again["pages"][0]["notes"][0][1]
        assert again["pages"][0]["untranslated_lines"] == 1

    def test_two_pages_of_one_title_keep_the_context_chain_in_order(
            self, token, fake_pipeline, isolated_db, monkeypatch):
        drama_id = self._drama(monkeypatch)
        state = self._blocking_translate(monkeypatch)
        contended = threading.Event()

        class SpyLock:
            def __init__(self):
                self._lock = threading.Lock()

            def acquire(self, timeout=-1):
                if not self._lock.acquire(blocking=False):
                    contended.set()
                    return self._lock.acquire(timeout=timeout)
                return True

            def release(self):
                self._lock.release()

            def locked(self):
                return self._lock.locked()
        monkeypatch.setitem(page_turns._chain_locks, str(drama_id), SpyLock())
        first, _ = self._in_thread(token, {"images": [_distinct_page(0)],
                                           "drama_id": drama_id, "store": True})
        assert state["entered"].wait(self.WAIT)
        second, _ = self._in_thread(token, {"images": [_distinct_page(1)],
                                            "drama_id": drama_id, "store": True})
        assert contended.wait(self.WAIT)
        state["release"].set()
        first.join(self.WAIT)
        second.join(self.WAIT)
        assert not first.is_alive() and not second.is_alive()
        assert state["calls"] == ["", "context after call 1"]
        assert page_turns._contexts[str(drama_id)] == "context after call 2"

    def test_a_late_failure_keeps_a_page_another_request_returned(
            self, token, fake_pipeline, isolated_db, monkeypatch):
        import sqlite3

        import db
        drama_id = self._drama(monkeypatch)
        state = self._blocking_translate(monkeypatch)
        monkeypatch.setattr(page_turns, "INFLIGHT_WAIT_SECONDS", 0.05)
        real_save = page_capture_checks.save_translations_of_read

        def locked_db(*a, **kw):
            raise sqlite3.OperationalError("database is locked")
        monkeypatch.setattr(page_capture_checks, "save_translations_of_read", locked_db)
        body = {"images": [_distinct_page(0)], "drama_id": drama_id, "store": True}
        first, first_out = self._in_thread(token, body)
        assert state["entered"].wait(self.WAIT)
        seen = _post(token, body).payload["pages"][0]["page_id"]
        state["release"].set()
        first.join(self.WAIT)
        assert not first.is_alive()
        assert len(first_out["handler"].payload["failed"]) == 1
        assert [p["id"] for p in db.list_pages(drama_id)] == [seen]

        monkeypatch.setattr(page_capture_checks, "save_translations_of_read", real_save)
        retry = _post(token, body).payload
        assert retry["already_stored"] == 1
        assert [b["translated_text"] for b in db.load_bubbles(seen)] == ["the translation"]
        assert [p["id"] for p in db.list_pages(drama_id)] == [seen]

    def test_a_failed_load_after_the_wait_still_frees_the_page(
            self, token, fake_pipeline, isolated_db, monkeypatch):
        import sqlite3

        import db
        drama_id = self._drama(monkeypatch)
        state = self._blocking_translate(monkeypatch)
        monkeypatch.setattr(page_turns, "INFLIGHT_WAIT_SECONDS", 0.5)
        saw_busy = threading.Event()
        armed = set()
        real_claim = page_turns.claim_page
        real_load = db.load_bubbles

        def claim(page_id):
            theirs, mine = real_claim(page_id)
            if theirs is not None:
                armed.add(threading.get_ident())
                saw_busy.set()
            return theirs, mine

        def load(page_id):
            # A busy claim's thread next loads only after its wait.
            ident = threading.get_ident()
            if ident in armed:
                armed.discard(ident)
                raise sqlite3.OperationalError("database is locked")
            return real_load(page_id)
        monkeypatch.setattr(page_turns, "claim_page", claim)
        monkeypatch.setattr(db, "load_bubbles", load)
        body = {"images": [_distinct_page(0)], "drama_id": drama_id, "store": True}
        first, _ = self._in_thread(token, body)
        assert state["entered"].wait(self.WAIT)
        second, second_out = self._in_thread(token, body)
        assert saw_busy.wait(self.WAIT)
        state["release"].set()
        first.join(self.WAIT)
        second.join(self.WAIT)
        assert not first.is_alive() and not second.is_alive()
        assert len(second_out["handler"].payload["failed"]) == 1
        page_id = db.list_pages(drama_id)[0]["id"]
        assert page_id not in page_turns._inflight

        monkeypatch.setattr(page_turns, "claim_page", real_claim)
        bubbles = real_load(page_id)
        bubbles[0]["translated_text"] = ""
        db.save_bubbles(page_id, bubbles)
        third = _post(token, body).payload
        assert len(state["calls"]) == 2
        assert third["pages"][0]["notes"] == []
        assert [b["translated_text"] for b in real_load(page_id)] == ["the translation"]

    def _page_read_empty(self, token, monkeypatch):
        import db
        drama_id = self._drama(monkeypatch)
        body = {"images": [_distinct_page(0)], "drama_id": drama_id, "store": True}
        _post(token, body)
        page_id = db.list_pages(drama_id)[0]["id"]
        db.save_bubbles(page_id, [])
        return page_id, body

    def test_an_empty_page_held_by_another_capture_is_not_read_twice(
            self, token, fake_pipeline, isolated_db, monkeypatch):
        page_id, body = self._page_read_empty(token, monkeypatch)
        monkeypatch.setattr(page_turns, "INFLIGHT_WAIT_SECONDS", 0.05)
        reads, calls = len(fake_pipeline["detect"]), len(fake_pipeline["translate"])
        busy, mine = page_turns.claim_page(page_id)
        assert busy is None
        try:
            again = _post(token, body).payload
        finally:
            page_turns.release_page(page_id, mine)
        assert len(fake_pipeline["detect"]) == reads
        assert len(fake_pipeline["translate"]) == calls
        assert again["failed"] == [] and again["already_stored"] == 1
        assert "still being translated" in again["pages"][0]["notes"][0][1]

    def test_an_empty_page_answers_with_the_other_captures_read(
            self, token, fake_pipeline, isolated_db, monkeypatch):
        import db
        page_id, body = self._page_read_empty(token, monkeypatch)
        reads, calls = len(fake_pipeline["detect"]), len(fake_pipeline["translate"])
        saw_busy = threading.Event()
        real_claim = page_turns.claim_page

        def claim(pid):
            theirs, mine = real_claim(pid)
            if theirs is not None:
                saw_busy.set()
            return theirs, mine
        _, held = real_claim(page_id)
        monkeypatch.setattr(page_turns, "claim_page", claim)
        worker, out = self._in_thread(token, body)
        assert saw_busy.wait(self.WAIT)
        db.save_bubbles(page_id, [{"x": 1, "y": 2, "w": 3, "h": 4, "source_text": "原文",
                                   "translated_text": "theirs", "kind": "bubble",
                                   "font_category": "regular", "reading_order": 0}])
        page_turns.release_page(page_id, held)
        worker.join(self.WAIT)
        assert not worker.is_alive()
        again = out["handler"].payload
        assert len(fake_pipeline["detect"]) == reads
        assert len(fake_pipeline["translate"]) == calls
        assert again["pages"][0]["regions"][0]["translated_text"] == "theirs"
        assert page_id not in page_turns._inflight

    def test_a_held_chain_translates_without_context_after_the_bound(
            self, token, fake_pipeline, isolated_db, monkeypatch):
        drama_id = self._drama(monkeypatch)
        monkeypatch.setattr(page_turns, "CHAIN_WAIT_SECONDS", 0.05)
        key = page_turns._chain_key(drama_id, "")
        held = threading.Lock()
        held.acquire()
        page_turns._chain_locks[key] = held
        page_turns._contexts[key] = "context of the page being translated"
        try:
            result = _post(token, {"images": [_distinct_page(0)], "drama_id": drama_id,
                                   "store": True}).payload
        finally:
            held.release()
        assert result["failed"] == []
        assert result["pages"][0]["regions"][0]["translated_text"] == "the translation"
        assert fake_pipeline["translate"][-1]["kwargs"]["previous_context"] == ""
        assert page_turns._contexts[key] == "context of the page being translated"

    def test_titles_kept_in_memory_are_capped_and_keyed_by_a_hash(self, monkeypatch):
        from scanlate import scanlate_translate
        monkeypatch.setattr(scanlate_translate, "translate_page_bubbles",
                            lambda *a, **kw: "context")

        def capture(url):
            page_turns.translate_in_chain(None, url, [], object(), None, None, None)
        capture("https://site.invalid/held")
        held_key = page_turns._chain_key(None, "https://site.invalid/held")
        assert page_turns._chain_locks[held_key].acquire(timeout=0)
        capture("https://site.invalid/idle")
        idle_key = page_turns._chain_key(None, "https://site.invalid/idle")
        try:
            for i in range(page_turns.MAX_CHAINS + 40):
                capture(f"https://site.invalid/title/{i}")
            assert len(page_turns._chain_locks) <= page_turns.MAX_CHAINS
            assert len(page_turns._contexts) <= page_turns.MAX_CHAINS
            assert held_key in page_turns._chain_locks
            assert idle_key not in page_turns._chain_locks
            assert idle_key not in page_turns._contexts
            assert not any("site.invalid" in k for k in page_turns._chain_locks)
            assert not any("site.invalid" in k for k in page_turns._contexts)
        finally:
            page_turns._chain_locks[held_key].release()

    def test_captures_with_no_title_and_no_url_never_share_context(
            self, token, fake_pipeline, isolated_db, monkeypatch):
        monkeypatch.setattr(page_server, "_build_engine", lambda config: object())
        for i in range(2):
            result = _post(token, {"images": [_distinct_page(i)], "store": False}).payload
            assert result["failed"] == []
        assert [c["kwargs"]["previous_context"] for c in fake_pipeline["translate"]] == ["", ""]
        assert dict(page_turns._contexts) == {}
        assert dict(page_turns._chain_locks) == {}

    def test_context_follows_the_page_finished_last_not_page_order(
            self, token, fake_pipeline, isolated_db, monkeypatch):
        from scanlate import scanlate_translate
        drama_id = self._drama(monkeypatch)
        n = {"calls": 0}

        def translate(bubbles, engine, drama_meta, **kwargs):
            n["calls"] += 1
            fake_pipeline["translate"].append({"kwargs": kwargs})
            for bubble in bubbles:
                bubble["translated_text"] = "answered"
            return f"context after call {n['calls']}"
        monkeypatch.setattr(scanlate_translate, "translate_page_bubbles", translate)
        for i in (1, 0):
            _post(token, {"images": [_distinct_page(i)], "drama_id": drama_id, "store": True})
        # Page 0 was captured after page 1, so it reads page 1's context.
        assert [c["kwargs"]["previous_context"] for c in fake_pipeline["translate"]] == [
            "", "context after call 1"]


def test_captured_pages_from_two_hosts_are_not_judged_third_party():
    """The extension labels a canvas page with the page's own address and a
    downloaded one with its CDN's, so within one batch real pages can come
    from two hosts. Only the size, duplicate and shape rules apply here."""
    images = [{"url": f"https://cdn{1 if i < 3 else 2}.example/p{i}.png",
               "content": _png_bytes(colour=(240 - i, 240, 240)), "content_type": "image/png"}
              for i in range(5)]
    kept, rejected = page_capture_checks.select_page_images(
        images, "https://reader.example/chapter/1")
    assert len(kept) == 5 and rejected == []


def _batch_with_one_odd_picture(width, height, photographed=True):
    pages = [{"url": "", "content": _png_bytes(1000, 1350, colour=(240 - i, 240, 240)), "content_type": "image/png"}
             for i in range(4)]
    odd = {"url": "", "content": _png_bytes(width, height, colour=(200, 220, 240)), "content_type": "image/png"}
    if photographed:
        odd["photographed"] = True
    return pages + [odd]


def test_a_photographed_square_page_next_to_tall_ones_is_kept():
    kept, rejected = page_capture_checks.select_page_images(
        _batch_with_one_odd_picture(1152, 1152), "https://reader.example/chapter/1")
    assert len(kept) == 5 and rejected == []
    assert kept[-1].get("photographed") is True


def test_a_square_picture_the_phone_did_not_photograph_is_still_not_a_page():
    kept, rejected = page_capture_checks.select_page_images(
        _batch_with_one_odd_picture(1152, 1152, photographed=False), "https://reader.example/chapter/1")
    assert len(kept) == 4 and "shape doesn't match" in rejected[0][1]


def test_a_rescued_square_page_keeps_its_place_between_the_others():
    batch = _batch_with_one_odd_picture(1152, 1152)
    batch.insert(2, batch.pop())
    kept, _ = page_capture_checks.select_page_images(batch, "https://reader.example/chapter/1")
    assert kept[2].get("photographed") is True and len(kept) == 5


@pytest.mark.parametrize("size", [(360, 360), (1271, 490)], ids=["thumbnail", "keyboard-help-canvas"])
def test_photographed_thumbnails_and_the_landscape_help_canvas_stay_out(size):
    kept, rejected = page_capture_checks.select_page_images(
        _batch_with_one_odd_picture(*size), "https://reader.example/chapter/1")
    assert len(kept) == 4 and len(rejected) == 1


@pytest.mark.parametrize("setting", [True, False])
def test_the_overlay_typeset_follows_the_colour_matching_setting(isolated_db, monkeypatch, setting):
    import db
    from scanlate import scanlate_render
    db.set_app_setting("pref.scanlate_match_text_color", setting)
    seen = {}

    def fake_process_page(image_path, bubbles, out_path, **kwargs):
        seen.update(kwargs)
        return out_path, []

    monkeypatch.setattr(scanlate_render, "process_page", fake_process_page)
    monkeypatch.setattr(page_capture_checks, "jpeg_data_url", lambda path, max_width=None: "data:image/jpeg;base64,")
    bubbles = [{"translated_text": "Hi", "skip": 0}]
    assert page_server._overlay_typeset("page.png", bubbles, [], False)
    assert seen["match_color"] is setting


def test_quick_read_pages_of_a_title_share_their_names_and_saved_sends_do_not(monkeypatch):
    from scanlate import scanlate_translate
    seen = []

    def translate(bubbles, engine, drama, chapter_names=None, **kw):
        seen.append(None if chapter_names is None else dict(chapter_names))
        if chapter_names is not None:
            chapter_names.setdefault("阿洛", "RLuo" if len(seen) == 1 else "Aluo")
        return "context"
    monkeypatch.setattr(scanlate_translate, "translate_page_bubbles", translate)
    url = "https://site.invalid/chapter/1"
    for _ in range(2):
        page_turns.translate_in_chain(None, url, [], object(), None, None, None, wait_for_turn=False)
    page_turns.translate_in_chain(None, url, [], object(), None, None, None)
    assert seen == [{}, {"阿洛": "RLuo"}, None]
    assert page_turns._chapter_names[page_turns._chain_key(None, url)] == {"阿洛": "RLuo"}


class TestVideoAndLiveOnLoopback:
    """The PC's own extension sends Subtitle this video and Start Live captions here, as a member's
    does to the device-token routes."""

    def test_video_starts_quick_video_as_the_pc_owner(self, token, monkeypatch):
        from services import quick_video_service
        seen = {}

        def fake_start(principal, url, profile_id, watch_once, **kw):
            seen.update(principal=principal, url=url, **kw)
            return {"drama_id": 12, "watch_once": False}
        monkeypatch.setattr(quick_video_service, "start", fake_start)
        r = _post(token, {"url": "https://video.example.com/watch?v=abc"}, path="/video")
        assert r.status == 200 and r.payload == {"drama_id": 12}
        assert seen["url"] == "https://video.example.com/watch?v=abc"
        assert seen["principal"]["is_local_owner"] is True and seen["at_pc"] is False

    def test_live_starts_with_no_saved_logins(self, token, monkeypatch):
        import functools
        from services import live_service, model_readiness_service
        seen = {}

        def fake_start(url, **kw):
            seen.update(url=url, **kw)
            return {"session_id": "live_" + "a" * 32}
        monkeypatch.setattr(live_service, "start_session", functools.wraps(live_service.start_session)(fake_start))
        monkeypatch.setattr(model_readiness_service, "require_ready", lambda *a, **k: None)
        monkeypatch.setattr(live_service, "gpu_available", lambda: False)
        r = _post(token, {"url": "https://www.twitch.tv/somebody", "source_language": "ja"}, path="/live")
        assert r.status == 200 and r.payload == {"session_id": "live_" + "a" * 32, "joined": False}
        assert seen["source_language"] == "ja" and seen["use_saved_cookies"] is False
        assert seen["engine"] == live_service.default_engine()

    def test_a_refusal_is_the_plain_message(self, token, monkeypatch):
        from lib.errors import InvalidInputError
        from services import quick_video_service

        def refuse(*a, **k):
            raise InvalidInputError("Pick a translation profile first.")
        monkeypatch.setattr(quick_video_service, "start", refuse)
        r = _post(token, {"url": "https://video.example.com/watch?v=abc"}, path="/video")
        assert r.status == 422 and r.payload == {"error": "Pick a translation profile first."}

    @pytest.mark.parametrize("path", ["/video", "/live"])
    def test_a_missing_link_is_a_400(self, token, path):
        assert _post(token, {}, path=path).status == 400


def test_a_page_read_without_the_ml_detector_downloaded_says_so(monkeypatch):
    from scanlate import scanlate_detect
    monkeypatch.setattr(scanlate_detect, "bubble_ml_weights_cached", lambda: False)
    assert page_server._detect_notes([], False, "auto") == [["warning", scanlate_detect.ML_MISSING_NOTE]]
    assert page_server._detect_notes([], False, "cv") == []
    monkeypatch.setattr(scanlate_detect, "bubble_ml_weights_cached", lambda: True)
    assert page_server._detect_notes([], False, "auto") == []


@pytest.mark.parametrize("pick, language, backend", [
    ("auto", "ja", "auto"), ("live", "ja", "auto"), ("koharu_highres", "ja", "koharu"),
    ("koharu_highres", "ko", "auto"), ("koharu_highres", "", "auto"),
])
def test_quick_read_reads_with_the_detector_picked_in_settings(token, fake_pipeline, monkeypatch, pick, language, backend):
    from tests.saved_settings import patch_setting
    patch_setting(monkeypatch, "scanlate_detector", pick)
    handler = _post(token, {"images": [{"data": _b64(_png_bytes()), "content_type": "image/png"}],
                            "store": False, "source_language": language})
    assert handler.status == 200
    assert fake_pipeline["detect"][0]["kwargs"]["detect_backend"] == backend


def test_a_koharu_page_that_fell_back_warns_like_a_live_page(monkeypatch):
    from scanlate import scanlate_detect, scanlate_koharu
    monkeypatch.setattr(scanlate_detect, "bubble_ml_weights_cached", lambda: False)
    fell_back = [("warning", scanlate_koharu.MISSING_NOTE)]
    assert page_server._detect_notes(fell_back, False, "koharu")[-1] == ["warning", scanlate_detect.ML_MISSING_NOTE]
    stats = [("info", scanlate_koharu.STATS_PREFIX + " 0.90s")]
    assert page_server._detect_notes(stats, False, "koharu") == [["info", stats[0][1]]]
    assert page_server._detect_notes(stats, True, "koharu") == []


def test_a_page_read_names_its_detector_and_reader_even_when_nothing_fell_back():
    from scanlate import scanlate_koharu
    assert page_server._read_with([], "koharu", "hayai") == "Read with detector koharu, reader hayai."
    assert page_server._read_with(None, "auto", None) == "Read with detector auto, reader default."
    fell_back = [("warning", scanlate_koharu.FALLBACK_SENTENCE)]
    assert page_server._read_with(fell_back, "koharu", "hayai") == "Read with detector ml, reader hayai."


def test_a_stored_page_keeps_the_read_with_line_in_its_run_notes(monkeypatch):
    import db
    from services import extension_bridge_service as bridge
    saved = {}
    monkeypatch.setattr(db, "update_page", lambda pid, **kw: saved.update(kw))
    bridge._record_run_notes({"stored": True, "page_id": 7, "notes": [], "regions": [{"x": 1}],
                              "read_with": "Read with detector koharu, reader hayai.", "seconds": {}})
    assert "Read with detector koharu, reader hayai." in saved["run_notes"]
