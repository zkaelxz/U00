"""Usage of a picture request reaches the log once, whether it succeeds, fails or is abandoned."""
import pytest

from engine_backends import vision
from engine_backends.shared import LLMTaskTimeout
from scanlate import scanlate_translate
from services import page_reread_service as reread


def _patch(monkeypatch, behaviour):
    def ask(engine, prompt, image, mime, max_tokens=0, on_done=None, references=()):
        return behaviour(on_done)
    monkeypatch.setattr(vision, "ask_about_image", ask)


def test_success_logs_the_real_tokens_once(monkeypatch):
    def ok(on_done):
        on_done({"input_tokens": 7, "output_tokens": 3})
        return "text", {"input_tokens": 7, "output_tokens": 3}
    _patch(monkeypatch, ok)
    seen = []
    vision.ask_about_image_logged(object(), "p", b"x", "image/png", lambda i, o: seen.append((i, o)))
    assert seen == [(7, 3)]


def test_failure_logs_the_worst_case_once(monkeypatch):
    def boom(on_done):
        on_done({})
        raise ConnectionError("dropped")
    _patch(monkeypatch, boom)
    seen = []
    with pytest.raises(ConnectionError):
        vision.ask_about_image_logged(object(), "prompt", b"x", "image/png",
                                      lambda i, o: seen.append((i, o)), max_tokens=500)
    assert len(seen) == 1
    assert seen[0][0] >= vision.FAILED_READ_IMAGE_TOKENS and seen[0][1] == 500


def test_an_abandoned_request_is_not_logged_twice(monkeypatch):
    late = []

    def abandoned(on_done):
        late.append(on_done)
        raise LLMTaskTimeout("deadline")
    _patch(monkeypatch, abandoned)
    seen = []
    with pytest.raises(LLMTaskTimeout):
        vision.ask_about_image_logged(object(), "p", b"x", "image/png", lambda i, o: seen.append((i, o)))
    late[0]({"input_tokens": 9, "output_tokens": 1})
    assert len(seen) == 1


def test_a_failed_page_picture_call_is_logged(monkeypatch):
    def boom(on_done):
        on_done({})
        raise RuntimeError("down")
    _patch(monkeypatch, boom)
    seen = []
    regions = [{"id": "0", "text": "a", "box": {"x": 0, "y": 0, "w": 1, "h": 1}}]
    with pytest.raises(RuntimeError):
        scanlate_translate.translate_regions_with_image(
            regions, b"x", "image/png", object(), {"source_language": "ko"},
            usage_cb=lambda i, o: seen.append((i, o)))
    assert len(seen) == 1 and seen[0][1] > 0


def test_a_failed_reread_is_logged(monkeypatch):
    def boom(on_done):
        on_done({})
        raise RuntimeError("down")
    _patch(monkeypatch, boom)
    seen = []
    bubble = {"source_text": "魔玉", "x": 0, "y": 0, "w": 10, "h": 10}
    out = reread._read_one(bubble, _png(), "ja", [{"engine": object(),
                                                  "usage_cb": lambda i, o: seen.append((i, o))}])
    assert out == "" and len(seen) == 1


def _png():
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (20, 20), "white").save(buf, "PNG")
    return buf.getvalue()


def test_a_failed_text_only_page_call_is_logged():
    class Engine:
        supports_reference = False
        last_usage = {"input_tokens": 5, "output_tokens": 5}

        def translate_batch(self, lines, context):
            self.last_usage = {"input_tokens": 11, "output_tokens": 2}
            raise RuntimeError("500 after tokens")

    seen = []
    with pytest.raises(RuntimeError):
        scanlate_translate.translate_regions_by_id({"0": "a"}, Engine(), {}, usage_cb=lambda i, o: seen.append((i, o)))
    assert seen == [(11, 2)]


def test_an_engine_that_takes_no_pictures_logs_nothing():
    class Engine:
        name = "deepseek"

    seen = []
    with pytest.raises(RuntimeError):
        vision.ask_about_image_logged(Engine(), "p", b"x", "image/png", lambda i, o: seen.append((i, o)))
    assert seen == []


def test_a_rejected_request_logs_nothing(monkeypatch):
    class Rejected(Exception):
        status_code = 401

    def boom(on_done):
        on_done({})
        raise Rejected("bad key")
    _patch(monkeypatch, boom)
    seen = []
    with pytest.raises(Rejected):
        vision.ask_about_image_logged(object(), "p", b"x", "image/png", lambda i, o: seen.append((i, o)))
    assert seen == []
