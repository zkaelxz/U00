"""Automatic Scanlate path: config and page detail, page import with its limits, the one-job-per-
drama detect/OCR/translate/render run, re-render and ZIP/PDF export.

Mocked: detection/OCR is a fake, translation is the fake engine or a stub
engine with a patched call_llm_json. Rendering and slicing run for real on
tiny synthetic images (OpenCV + Pillow, no models, no network)."""

import importlib.util
import io
import json
import re
import os
import threading
import time
import zipfile

import numpy as np
import pytest
from tests.saved_settings import patch_setting

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
PIL = pytest.importorskip("PIL")

# Only the tests that render or slice pages need OpenCV, which CI does not
# install; the id-matching tests must keep running there.
needs_cv2 = pytest.mark.skipif(importlib.util.find_spec("cv2") is None,
                               reason="OpenCV is not installed")

from fastapi.testclient import TestClient
from PIL import Image

import background_jobs
from jobs import job_table
import db
from image_ocr import ocr
from scanlate import scanlate
from scanlate import scanlate_render
from scanlate import scanlate_translate
from engine_backends import shared
from engine_backends import llm_tasks as engine_llm_tasks
from api import auth as api_auth
from api.api_config import ApiSettings
from api.server import create_app
from services import auth_service
from comic import page_import_limits as limits
from services import scanlate_pages_service as pages_svc
from services import scanlate_run_service as run_svc
from lib.errors import ConflictError, InvalidInputError
from tests.job_helpers import wait_for_job

LOCAL = {"X-Baihe-Local": "1"}
_REAL_REQUIRE_BACKEND = ocr.require_backend


@pytest.fixture
def client(isolated_db, monkeypatch):
    # Dependency refusals have their own tests (test_scanlate_ocr_deps.py);
    # here the OCR backend is a fake that can always run.
    monkeypatch.setattr(ocr, "require_backend", lambda backend, cmd=None: None)
    return TestClient(create_app(ApiSettings()), raise_server_exceptions=False)


def _png(w=60, h=40, color=(255, 255, 255), mode="RGB", fmt="PNG", **save):
    buf = io.BytesIO()
    Image.new(mode, (w, h), color).save(buf, fmt, **save)
    return buf.getvalue()


def _drama(**kw):
    return db.create_drama(title_en="Comic", source_language="zh", **kw)


def _page(did, idx=0, w=120, h=80):
    folder = os.path.join(db.drama_dir(did), "pages")
    os.makedirs(folder, exist_ok=True)
    name = f"page_{idx:04d}.png"
    with open(os.path.join(folder, name), "wb") as f:
        f.write(_png(w, h))
    return db.create_page(did, idx, f"pages/{name}", w, h)


def _put_job(job_id, status="running"):
    with job_table._lock:
        job_table._jobs[job_id] = {
            "status": status, "progress": 0.0, "message": "", "result": None,
            "error": None, "started_at": time.time(), "finished_at": None}


def _no_leak(resp):
    text = resp.text
    assert db.LIBRARY_DIR not in text and "pages/page_" not in text, text


def _region(x=0, text="你好", kind="bubble", **kw):
    b = {"x": x, "y": 10, "w": 40, "h": 30, "source_text": text, "translated_text": "",
         "kind": kind, "font_size": 12, "skip": False, "include_sfx": False,
         "language": "zh", "orientation": "horizontal", "panel_id": None,
         "kind_confidence": 0.5, "confidence": None, "font_category": "regular"}
    b.update(kw)
    return b


@pytest.fixture
def fake_detect(monkeypatch):
    """detect_and_ocr_page returns two speech regions and one SFX region."""
    calls = []

    def detect(image_path, lang, page_id=None, **kw):
        calls.append({"page_id": page_id, **kw})
        return [_region(5, "你好"), _region(50, "再见"), _region(80, "砰", kind="sfx")], []
    monkeypatch.setattr(scanlate, "detect_and_ocr_page", detect)
    return calls


@needs_cv2
def test_a_chinese_title_typed_manga_is_read_right_to_left_and_a_manhua_is_not(client, fake_detect):
    for media_type, expected in (("manga", True), ("manhua", False)):
        fake_detect.clear()
        did = _drama(media_type=media_type)
        _page(did)
        assert _run(client, did, engine="fake").status_code == 200
        assert wait_for_job(f"scanlate_{did}", timeout=20)["status"] == "done"
        assert [c["right_to_left"] for c in fake_detect] == [expected]


# --- S1 ---------------------------------------------------------------------

def test_config_has_key_booleans_only(client, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-secretvalue1234567890")
    did = _drama()
    _page(did)
    r = client.get(f"/api/scanlate/dramas/{did}/config")
    assert r.status_code == 200
    body = r.json()
    assert "sk-ant" not in r.text
    names = {e["name"]: e for e in body["engines"]}
    assert names["fake"]["key_configured"] is True
    assert set(names["claude"]) == {"name", "label", "free", "key_configured"}
    assert body["page_count"] == 1 and body["job_id"] == f"scanlate_{did}"
    assert body["upload_limits"]["max_image_mb"] == 30
    assert body["upload_limits"]["max_image_megapixels"] == 100
    assert body["upload_limits"]["max_files"] == 300
    assert body["default_engine"]
    _no_leak(r)


def test_config_names_the_auto_backend_and_whether_it_is_installed(client, monkeypatch):
    """A zh page under "auto" reports rapidocr only when it is installed, and falls back to
    tesseract when neither RapidOCR nor PaddleOCR is, so a PC without RapidOCR isn't sent to it."""
    did = _drama()
    present = {"rapidocr"}
    monkeypatch.setattr(pages_svc.importlib.util, "find_spec",
                        lambda name: object() if name in present else None)
    body = client.get(f"/api/scanlate/dramas/{did}/config").json()
    # rapidocr is installed without its dependencies, so those count too.
    assert body["ocr_backend"] == "tesseract"
    present.update({"onnxruntime", "shapely", "pyclipper", "omegaconf", "colorlog", "six", "tqdm", "yaml"})
    body = client.get(f"/api/scanlate/dramas/{did}/config").json()
    assert body["ocr_backend"] == "rapidocr" and body["ocr_backend_installed"] is True
    # Captions on the art need a line reader and the LaMa model, which a bare test box lacks.
    assert body["art_captions_available"] is False


def test_page_detail_keyed_by_id_and_scoped(client):
    did, other = _drama(), _drama()
    pid = _page(did)
    db.save_bubbles(pid, [_region(1, translated_text="Hi"), _region(2, kind="sfx")])
    db.update_page(pid, run_notes=json.dumps([{"level": "warning", "message": "m"}]))
    r = client.get(f"/api/scanlate/dramas/{did}/pages/{pid}")
    assert r.status_code == 200
    body = r.json()
    ids = [b["id"] for b in db.load_bubbles(pid)]
    assert [g["id"] for g in body["regions"]] == ids
    assert body["regions"][1]["kind"] == "sfx"      # the editor view keeps SFX
    assert body["rev"] == 0 and body["run_notes"] == [{"level": "warning", "message": "m"}]
    _no_leak(r)
    assert client.get(f"/api/scanlate/dramas/{other}/pages/{pid}").status_code == 404
    r404 = client.get(f"/api/scanlate/dramas/{did}/pages/99999")
    assert r404.status_code == 404, r404.text
    notes = client.get(f"/api/scanlate/dramas/{did}/run-notes").json()
    assert notes["pages"] == [{"page_id": pid, "ordinal": 1,
                               "notes": [{"level": "warning", "message": "m"}]}]


def test_clean_note_drops_url_queries():
    note = pages_svc.clean_note("Could not download for url: "
                                "https://cdn.example.com/a/config.json?token=abc123&x=1 (403)")
    assert "https://cdn.example.com/a/config.json" in note
    assert "token" not in note and "abc123" not in note
    assert "(403)" in note


def test_clean_note_strips_keys_and_paths():
    note = pages_svc.clean_note(
        "boom sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123 at /home/alex/library/dramas/1/x.png "
        r"and C:\Users\Alex\lib\p.png; see https://huggingface.co/x")
    assert "abcdefghijklmnop" not in note and "/home/alex" not in note and "Users" not in note
    assert "<path>" in note and "https://huggingface.co/x" in note


# --- S2 ---------------------------------------------------------------------

def _upload(client, did, files, slice_strips=None, headers=LOCAL):
    data = {} if slice_strips is None else {"slice_strips": "true" if slice_strips else "false"}
    return client.post(f"/api/scanlate/dramas/{did}/pages", headers=headers,
                       files=[("files", f) for f in files], data=data)


def test_upload_images_reencoded_and_named_by_idx(client):
    did = _drama()
    exif = Image.Exif()
    exif[0x0112] = 6                                    # rotate 90 on display
    buf = io.BytesIO()
    Image.new("RGB", (40, 20), "white").save(buf, "JPEG", exif=exif.tobytes())
    r = _upload(client, did, [("../../evil name.png", _png(30, 20), "image/png"),
                              ("photo.JPG", buf.getvalue(), "image/jpeg"),
                              ("w.webp", _png(10, 10, fmt="WEBP"), "image/webp")])
    assert r.status_code == 200, r.text
    assert r.json()["added"] == 3
    pages = db.list_pages(did)
    assert [p["filename"] for p in pages] == ["pages/page_0000.png", "pages/page_0001.png",
                                              "pages/page_0002.png"]      # rotated JPEG -> PNG
    assert (pages[1]["width"], pages[1]["height"]) == (20, 40)     # EXIF applied
    with Image.open(os.path.join(db.drama_dir(did), pages[1]["filename"])) as im:
        assert im.size == (20, 40) and not im.getexif().get(0x0112)
    assert not any("evil" in n for n in os.listdir(os.path.join(db.drama_dir(did), "pages")))
    _no_leak(r)


def test_an_upload_that_runs_out_of_disk_adds_nothing_so_it_can_be_sent_again(client, monkeypatch):
    from sources import pipeline
    did = _drama()
    files = [(f"{n}.png", _png(30, 20), "image/png") for n in range(3)]
    real = pipeline._write_next_page

    def full_at_the_third(drama_id, pages_dir, idx, *args):
        if idx == 2:
            raise OSError(28, "No space left on device")
        return real(drama_id, pages_dir, idx, *args)
    with monkeypatch.context() as m:
        m.setattr(pipeline, "_write_next_page", full_at_the_third)
        assert _upload(client, did, files).status_code >= 500
    assert db.list_pages(did) == [] and os.listdir(os.path.join(db.drama_dir(did), "pages")) == []
    assert _upload(client, did, files).status_code == 200
    assert [p["idx"] for p in db.list_pages(did)] == [0, 1, 2]


def test_upload_rejects_bad_types_and_adds_nothing(client):
    did = _drama()
    for files in ([("a.gif", b"GIF89a....", "image/gif")],
                  [("a.png", b"%PDF-1.4 not an image", "image/png")],
                  [("a.png", b"\x89PNG\r\n\x1a\n garbage", "image/png")],
                  [("ok.png", _png(), "image/png"), ("bad.bmp", b"BM..", "image/bmp")],
                  [("empty.png", b"", "image/png")]):
        r = _upload(client, did, files)
        assert r.status_code == 422, (files[0][0], r.text)
    assert db.list_pages(did) == []


def test_pixel_cap_checked_before_decode(client, monkeypatch):
    did = _drama()
    monkeypatch.setattr(limits, "MAX_IMAGE_PIXELS", 1000)
    monkeypatch.setattr(limits, "_prepare",
                        lambda *a: (_ for _ in ()).throw(AssertionError("decoded")))
    r = _upload(client, did, [("big.png", _png(50, 50), "image/png")])
    assert r.status_code == 422 and "megapixel" in r.json()["error"]["message"]


def test_pages_are_written_through_the_pipeline_writer(isolated_db, monkeypatch):
    from sources import pipeline
    did = _drama()
    calls = []
    real = pipeline.add_page_images

    def spy(drama_id, images, ids_out=None):
        calls.append(drama_id)
        return real(drama_id, images, ids_out=ids_out)
    monkeypatch.setattr(pipeline, "add_page_images", spy)
    out = pages_svc.add_page_images(did, [("a.png", io.BytesIO(_png())),
                                          ("b.png", io.BytesIO(_png()))])
    assert calls == [did]
    assert out["page_ids"] == [p["id"] for p in db.list_pages(did)]
    assert pages_svc.upload_limits()["max_files"] == limits.MAX_FILES_PER_IMPORT


def test_size_count_and_total_caps(client, monkeypatch):
    did = _drama()
    monkeypatch.setattr(limits, "MAX_IMAGE_BYTES", 50)
    assert _upload(client, did, [("a.png", _png(200, 200, (1, 2, 3)), "image/png")]).status_code == 422
    monkeypatch.setattr(limits, "MAX_IMAGE_BYTES", 30 * 1024 * 1024)
    monkeypatch.setattr(limits, "MAX_FILES_PER_IMPORT", 2)
    three = [(f"{i}.png", _png(), "image/png") for i in range(3)]
    assert _upload(client, did, three).status_code == 422
    monkeypatch.setattr(limits, "MAX_FILES_PER_IMPORT", 300)
    monkeypatch.setattr(limits, "MAX_IMPORT_BYTES", 10)
    r = _upload(client, did, [("a.png", _png(), "image/png")])
    assert r.status_code in (413, 422)
    assert db.list_pages(did) == []


@needs_cv2
def test_tall_strip_sliced_by_default_and_optional(client):
    did = _drama()
    strip = _png(200, 2400)
    r = _upload(client, did, [("strip.png", strip, "image/png")])
    assert r.status_code == 200 and r.json()["strips_sliced"] == 1
    assert r.json()["added"] >= 2
    n = len(db.list_pages(did))
    r = _upload(client, did, [("strip.png", strip, "image/png")], slice_strips=False)
    assert r.json()["added"] == 1 and len(db.list_pages(did)) == n + 1


@needs_cv2
def test_a_strip_over_the_slice_cap_is_rejected_not_left_whole(monkeypatch):
    from scanlate import scanlate_panels
    monkeypatch.setattr(scanlate_panels, "_MAX_WEBTOON_SLICES", 2)
    with pytest.raises(limits.ImageRejected, match="slice limit"):
        limits.prepare_page(_png(200, 6000))


def test_a_memory_error_while_slicing_is_not_swallowed(monkeypatch):
    def boom(*a, **k):
        raise MemoryError
    monkeypatch.setattr(scanlate, "slice_webtoon_to_files", boom)
    with pytest.raises(limits.ImageRejected, match="memory"):
        limits.prepare_page(_png(200, 2400))


def test_pdf_import(client, monkeypatch):
    pytest.importorskip("pypdf")
    did = _drama()
    buf = io.BytesIO()
    a, b = Image.new("RGB", (60, 80), "white"), Image.new("RGB", (60, 80), "gray")
    a.save(buf, "PDF", save_all=True, append_images=[b])
    r = _upload(client, did, [("book.pdf", buf.getvalue(), "application/pdf")])
    assert r.status_code == 200, r.text
    assert r.json()["added"] == 2
    monkeypatch.setattr(limits, "MAX_PDF_PAGES", 1)
    assert _upload(client, did, [("book.pdf", buf.getvalue(),
                                  "application/pdf")]).status_code == 422
    monkeypatch.setattr(limits, "MAX_PDF_PAGES", 500)
    monkeypatch.setattr(limits, "MAX_IMAGE_PIXELS", 100)       # embedded image too big
    assert _upload(client, did, [("book.pdf", buf.getvalue(),
                                  "application/pdf")]).status_code == 422
    assert len(db.list_pages(did)) == 2


def test_idx_is_max_plus_one_and_concurrent_adds_are_safe(isolated_db):
    did = _drama()
    _page(did, idx=4)
    pages_svc.add_page_images(did, [("a.png", io.BytesIO(_png()))])
    assert [p["idx"] for p in db.list_pages(did)] == [4, 5]
    results, errors = [], []

    def add():
        try:
            results.append(pages_svc.add_page_images(did, [("a.png", io.BytesIO(_png()))]))
        except ConflictError as e:
            errors.append(e)
    threads = [threading.Thread(target=add) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    idxs = [p["idx"] for p in db.list_pages(did)]
    assert len(idxs) == len(set(idxs)) == 2 + len(results)


def test_upload_409_while_job_runs_and_job_409_while_uploading(client):
    did = _drama()
    _put_job(f"scanlate_{did}")
    assert _upload(client, did, [("a.png", _png(), "image/png")]).status_code == 409
    with job_table._lock:
        job_table._jobs.clear()
    with pages_svc.upload_claim(did):
        with pytest.raises(ConflictError):
            pages_svc.start_drama_job(did, lambda *a: None, description="x")


def test_upload_is_pc_only(isolated_db):
    did = _drama()
    remote = TestClient(create_app(ApiSettings(auth_mode="on")),
                        base_url="https://baihe.example.com", raise_server_exceptions=False)
    r = remote.post(f"/api/scanlate/dramas/{did}/pages",
                    files={"files": ("a.png", _png(), "image/png")})
    assert r.status_code in (401, 403)
    # off mode: a multipart POST needs the local header (no-cors simple request)
    c = TestClient(create_app(ApiSettings()), raise_server_exceptions=False)
    assert c.post(f"/api/scanlate/dramas/{did}/pages",
                  files={"files": ("a.png", _png(), "image/png")}).status_code == 403


def test_add_page_images_is_the_shared_entry_point(isolated_db):
    did = _drama()
    with pytest.raises(InvalidInputError):
        pages_svc.add_page_images(did, [])
    out = pages_svc.add_page_images(did, [("x.webp", io.BytesIO(_png(fmt="WEBP")))],
                                    slice_strips=False)
    assert out["added"] == 1 and db.list_pages(did)[0]["filename"].endswith(".png")


# --- S5: id-keyed translation -------------------------------------------------

class _LLM:
    name = "claude"
    model = "claude-test"
    supports_reference = True


@pytest.mark.parametrize("answer", [
    '{"translations": ["A", "B"], "context_summary": "x"}',          # positional
    '{"translations": {"0": "A"}, "context_summary": "x"}',           # short
    '{"translations": {"0": "A", "1": "B", "7": "C"}}',               # extra id
    '{"translations": {"0": "A", "1": null}}',                        # not a string
    "not json at all",
    None,
])
def test_untrusted_answers_apply_nothing(monkeypatch, answer):
    monkeypatch.setattr(engine_llm_tasks, "call_llm_json", lambda *a, **k: answer)
    got, ctx = scanlate_translate.translate_regions_by_id({"0": "你好", "1": "再见"}, _LLM(), {},
                                                previous_context="before")
    assert got is None and ctx == "before"


def test_reordered_answer_is_matched_by_id(monkeypatch):
    seen = {}

    def fake(engine, prompt, **kw):
        seen["prompt"] = prompt
        return '```json\n{"translations": {"1": "Bye", "0": "Hello"}, "context_summary": "ctx2"}\n```'
    monkeypatch.setattr(engine_llm_tasks, "call_llm_json", fake)
    got, ctx = scanlate_translate.translate_regions_by_id({"0": "你好", "1": "再见"}, _LLM(), {},
                                                previous_context="ctx1")
    assert got == {"0": "Hello", "1": "Bye"} and ctx == "ctx2"
    assert "ctx1" in seen["prompt"] and '"id": "0"' in seen["prompt"]


# --- S5: the job ----------------------------------------------------------------

def _run(client, did, **body):
    return client.post(f"/api/scanlate/dramas/{did}/run", json=body)


def test_run_refused_when_paddle_vl_manga_needs_newer_transformers(client, fake_detect, monkeypatch):
    monkeypatch.setattr(ocr, "require_backend", _REAL_REQUIRE_BACKEND)
    monkeypatch.setattr(ocr.importlib.util, "find_spec", lambda name: object())
    did = _drama()
    _page(did, 0)
    monkeypatch.setattr(run_svc.settings_service, "resolve_ocr_backend",
                        lambda lang: "paddle_vl_manga")
    monkeypatch.setattr(ocr, "paddle_vl_manga_problem", lambda: "update transformers")
    r = _run(client, did, engine="fake")
    assert r.status_code == 503, r.text
    assert "update transformers" in r.text
    assert fake_detect == []


@needs_cv2
def test_art_captions_are_off_unless_asked_for(client, fake_detect):
    did = _drama()
    _page(did)
    assert _run(client, did, engine="fake").status_code == 200
    assert wait_for_job(f"scanlate_{did}", timeout=20)["status"] == "done"
    assert fake_detect[0]["art_captions"] is False


@needs_cv2
def test_art_captions_run_translates_the_detected_caption_text(client, monkeypatch):
    seen = []

    def detect(image_path, lang, page_id=None, **kw):
        seen.append(kw["art_captions"])
        return [_region(5, "你好"), _region(50, "世界破裂", kind="caption")], []
    monkeypatch.setattr(scanlate, "detect_and_ocr_page", detect)
    did = _drama()
    pid = _page(did)
    assert _run(client, did, engine="fake", art_captions=True).status_code == 200
    assert wait_for_job(f"scanlate_{did}", timeout=20)["status"] == "done"
    assert seen == [True]
    kinds = {b["kind"]: b for b in db.load_bubbles(pid)}
    assert kinds["caption"]["translated_text"].strip()


@needs_cv2
def test_art_captions_run_is_refused_without_paddle(client, fake_detect, monkeypatch):
    def require(backend, cmd=None):
        if backend == "paddle":
            from lib.errors import DependencyUnavailableError
            raise DependencyUnavailableError("PaddleOCR is not installed.")
    monkeypatch.setattr(ocr, "require_backend", require)
    monkeypatch.setattr(ocr, "rapidocr_model_path", lambda spec: "/missing/rapidocr.onnx")
    monkeypatch.setattr(run_svc.settings_service, "resolve_ocr_backend", lambda lang: "tesseract")
    did = _drama()
    _page(did)
    assert _run(client, did, engine="fake").status_code == 200
    wait_for_job(f"scanlate_{did}", timeout=20)
    r = _run(client, did, engine="fake", mode="all", confirm=True, art_captions=True)
    assert r.status_code == 503 and "PaddleOCR" in r.text


def _no_paddle(monkeypatch, backend):
    def require(name, cmd=None):
        if name == "paddle":
            from lib.errors import DependencyUnavailableError
            raise DependencyUnavailableError("PaddleOCR is not installed.")
    monkeypatch.setattr(ocr, "require_backend", require)
    monkeypatch.setattr(run_svc.settings_service, "resolve_ocr_backend", lambda lang: backend)
    monkeypatch.setattr(pages_svc, "ocr_backend_installed",
                        lambda name, cmd=None: name == "rapidocr")


@needs_cv2
def test_art_captions_run_reads_with_rapidocr_when_paddle_is_missing(client, fake_detect, monkeypatch):
    _no_paddle(monkeypatch, "rapidocr")
    did = _drama()
    _page(did)
    assert _run(client, did, engine="fake", art_captions=True).status_code == 200
    assert wait_for_job(f"scanlate_{did}", timeout=20)["status"] == "done"
    assert fake_detect[0]["art_captions"] is True


@needs_cv2
def test_art_captions_run_for_korean_without_paddle_is_still_refused(client, fake_detect, monkeypatch):
    # caption_line_backend("ko", "tesseract") is None whatever model files are on disk.
    _no_paddle(monkeypatch, "tesseract")
    did = _drama()
    db.update_drama(did, source_language="ko")
    _page(did)
    r = _run(client, did, engine="fake", art_captions=True)
    assert r.status_code == 503 and "PaddleOCR" in r.text


def test_art_captions_available_with_rapidocr_and_lama_but_no_paddle(client, monkeypatch):
    _no_paddle(monkeypatch, "rapidocr")
    did = _drama()
    monkeypatch.setattr(pages_svc, "_weights_cached", lambda: (False, True))
    body = client.get(f"/api/scanlate/dramas/{did}/config").json()
    assert body["art_captions_available"] is True
    monkeypatch.setattr(pages_svc, "_weights_cached", lambda: (False, False))
    body = client.get(f"/api/scanlate/dramas/{did}/config").json()
    assert body["art_captions_available"] is False


@needs_cv2
def test_a_redo_that_loses_the_captions_keeps_the_translated_page(client, monkeypatch):
    did = _drama()
    pid = _page(did)
    db.save_bubbles(pid, [_region(5, "你好", translated_text="Hello"),
                          _region(50, "砰", kind="caption", translated_text="Bang")])
    monkeypatch.setattr(scanlate, "detect_and_ocr_page",
                        lambda *a, **k: ([_region(5, "你好")], []))   # the caption detector failed
    r = _run(client, did, engine="fake", mode="page", page_id=pid, art_captions=True)
    assert r.status_code == 200, r.text
    assert wait_for_job(f"scanlate_{did}", timeout=20)["status"] == "done"
    kept = db.load_bubbles(pid)
    assert [(b["kind"], b["translated_text"]) for b in kept] == [("bubble", "Hello"),
                                                                 ("caption", "Bang")]


@needs_cv2
def test_translate_all_skips_pages_with_regions(client, fake_detect, monkeypatch):
    patch_setting(monkeypatch, "scanlate_sfx_gloss", False)
    did = _drama()
    p1, p2 = _page(did, 0), _page(did, 1)
    db.save_bubbles(p1, [_region(1, translated_text="kept")])
    r = _run(client, did, engine="fake")
    assert r.status_code == 200, r.text
    assert r.json()["job_id"] == f"scanlate_{did}"
    st = wait_for_job(f"scanlate_{did}", timeout=20)
    assert st["status"] == "done", st
    assert [c["page_id"] for c in fake_detect] == [p2]
    assert db.load_bubbles(p1)[0]["translated_text"] == "kept"
    regions = db.load_bubbles(p2)
    assert [b["source_text"] for b in regions] == ["你好", "再见", "砰"]
    assert regions[0]["translated_text"] and regions[1]["translated_text"]
    assert regions[2]["translated_text"] == ""          # SFX not sent
    for p in (p1, p2):                                  # both typeset (p1's was missing)
        page = db.get_page(p)
        assert page["rendered_filename"] == f"pages/typeset_id{p}.png"
        assert os.path.isfile(os.path.join(db.drama_dir(did), page["rendered_filename"]))
    notes = json.loads(db.get_page(p2)["run_notes"])
    assert any("Detector" in n["message"] or "ML balloon detector" in n["message"] for n in notes)
    assert any(re.fullmatch(r"Time: detect and OCR wait [\d.]+s, AI call [\d.]+s, typeset [\d.]+s\.",
                            n["message"]) for n in notes)
    # the reader can now serve the typeset image
    img = client.get(f"/api/scanlate/dramas/{did}/pages/{p2}/image?variant=rendered")
    assert img.status_code == 200 and img.headers["content-type"] == "image/png"


@needs_cv2
def test_uses_saved_ocr_backend_and_tesseract(client, fake_detect, monkeypatch):
    from services import settings_service
    monkeypatch.setattr(settings_service, "resolve_ocr_backend", lambda lang: "paddle")
    patch_setting(monkeypatch, "tesseract_cmd", "C:/saved/tesseract.exe")
    did = _drama()
    _page(did)
    _run(client, did, engine="fake", detect_backend="cv")
    wait_for_job(f"scanlate_{did}", timeout=20)
    assert fake_detect[0]["ocr_backend"] == "paddle"
    assert fake_detect[0]["tesseract_cmd"] == "C:/saved/tesseract.exe"
    assert fake_detect[0]["detect_backend"] == "cv"


@needs_cv2
def test_redo_page_replaces_and_redo_all_needs_confirm(client, fake_detect):
    did = _drama()
    p1, p2 = _page(did, 0), _page(did, 1)
    db.save_bubbles(p1, [_region(1, translated_text="old")])
    db.save_bubbles(p2, [_region(1, translated_text="old2")])
    r = _run(client, did, mode="all", engine="fake")
    assert r.status_code == 409
    assert _run(client, did, mode="page", engine="fake").status_code == 422
    r = _run(client, did, mode="page", page_id=p1, engine="fake")
    assert r.status_code == 200
    wait_for_job(f"scanlate_{did}", timeout=20)
    assert len(db.load_bubbles(p1)) == 3
    assert db.load_bubbles(p2)[0]["translated_text"] == "old2"
    r = _run(client, did, mode="all", confirm=True, engine="fake")
    assert r.status_code == 200
    wait_for_job(f"scanlate_{did}", timeout=20)
    assert len(db.load_bubbles(p2)) == 3


@needs_cv2
def test_page_edited_mid_run_is_not_wiped(client, monkeypatch):
    did = _drama()
    pid = _page(did)
    db.save_bubbles(pid, [_region(1, translated_text="before")])
    bid = db.load_bubbles(pid)[0]["id"]

    def detect(image_path, lang, page_id=None, **kw):
        # the user fixes a translation while the job is detecting
        assert db.update_bubble_fields(bid, {"translated_text": "my edit"})
        return [_region(5)], []
    monkeypatch.setattr(scanlate, "detect_and_ocr_page", detect)
    _run(client, did, mode="page", page_id=pid, engine="fake")
    st = wait_for_job(f"scanlate_{did}", timeout=20)
    assert "edited meanwhile" in st["message"]
    rows = db.load_bubbles(pid)
    assert [(b["id"], b["translated_text"]) for b in rows] == [(bid, "my edit")]
    assert "edited while the job ran" in db.get_page(pid)["run_notes"]


@needs_cv2
def test_context_from_predecessor_and_usage_logged(client, fake_detect, monkeypatch):
    patch_setting(monkeypatch, "scanlate_sfx_gloss", False)
    did = _drama()
    p1, p2 = _page(did, 0), _page(did, 1)
    db.save_bubbles(p1, [_region(1, translated_text="x")])
    db.update_page(p1, context_summary="THE-PREVIOUS-PAGE")
    prompts = []

    def fake(engine, prompt, usage_cb=None, **kw):
        prompts.append(prompt)
        usage_cb(100, 20)
        return json.dumps({"translations": {"0": "Hello", "1": "Bye"},
                           "context_summary": "AFTER-P2"})
    monkeypatch.setattr(engine_llm_tasks, "call_llm_json", fake)
    monkeypatch.setattr(run_svc, "_build_engine", lambda name: _LLM())
    r = _run(client, did, mode="page", page_id=p2, engine="claude")
    assert r.status_code == 200, r.text
    assert wait_for_job(f"scanlate_{did}", timeout=20)["status"] == "done"
    assert "THE-PREVIOUS-PAGE" in prompts[0]
    assert "砰" not in prompts[0]                      # SFX left out
    assert [b["translated_text"] for b in db.load_bubbles(p2)] == ["Hello", "Bye", ""]
    assert db.get_page(p2)["context_summary"] == "AFTER-P2"
    with db.get_conn() as conn:
        rows = conn.execute("SELECT operation, input_tokens FROM usage_log WHERE drama_id = ?",
                            (did,)).fetchall()
    assert [tuple(r) for r in rows] == [("scanlate_translate", 100)]


@needs_cv2
def test_prompt_carries_previous_page_last_lines(client, fake_detect, monkeypatch):
    did = _drama()
    p1, p2 = _page(did, 0), _page(did, 1)
    db.save_bubbles(p1, [_region(1, text="첫째", translated_text="Because of the art room"),
                         _region(50, text="둘째", translated_text="if I was going to die")])
    prompts = []

    def fake(engine, prompt, usage_cb=None, **kw):
        prompts.append(prompt)
        usage_cb(1, 1)
        return json.dumps({"translations": {"0": "Hello", "1": "Bye"}, "context_summary": "S"})
    monkeypatch.setattr(engine_llm_tasks, "call_llm_json", fake)
    monkeypatch.setattr(run_svc, "_build_engine", lambda name: _LLM())
    assert _run(client, did, mode="page", page_id=p2, engine="claude").status_code == 200
    assert wait_for_job(f"scanlate_{did}", timeout=20)["status"] == "done"
    assert "둘째 => if I was going to die" in prompts[0]
    assert run_svc._predecessor_tail(did, p1) == ""


def test_context_skips_a_hidden_page(client, isolated_db):
    did = _drama()
    p1, p2, p3 = _page(did, 0), _page(did, 1), _page(did, 2)
    db.update_page(p1, context_summary="FROM-VISIBLE-PAGE")
    db.update_page(p2, context_summary="FROM-HIDDEN-PAGE")
    from comic import comic_chapters
    comic_chapters.set_hidden(did, [db.get_page(p2)["filename"]], True)
    assert run_svc._predecessor_context(did, p3) == "FROM-VISIBLE-PAGE"
    assert run_svc._predecessor_context(did, p2) == "FROM-VISIBLE-PAGE"


@needs_cv2
def test_failed_redo_keeps_the_translated_regions(client, fake_detect, monkeypatch):
    did = _drama()
    pid = _page(did)
    db.save_bubbles(pid, [_region(1, text="旧", translated_text="good one"),
                          _region(50, text="旧2", translated_text="good two")])
    before = [b["id"] for b in db.load_bubbles(pid)]
    monkeypatch.setattr(engine_llm_tasks, "call_llm_json", lambda *a, **k: "not json")
    monkeypatch.setattr(run_svc, "_build_engine", lambda name: _LLM())
    _run(client, did, mode="page", page_id=pid, engine="claude")
    st = wait_for_job(f"scanlate_{did}", timeout=20)
    assert "kept unchanged" in st["message"]
    rows = db.load_bubbles(pid)
    assert [b["id"] for b in rows] == before
    assert [b["translated_text"] for b in rows] == ["good one", "good two"]
    assert "kept unchanged" in db.get_page(pid)["run_notes"]


@needs_cv2
def test_redo_that_detects_nothing_keeps_the_regions(client, monkeypatch):
    did = _drama()
    pid = _page(did)
    db.save_bubbles(pid, [_region(1, translated_text="good")])
    monkeypatch.setattr(scanlate, "detect_and_ocr_page", lambda *a, **k: ([], []))
    _run(client, did, mode="page", page_id=pid, engine="fake")
    wait_for_job(f"scanlate_{did}", timeout=20)
    assert [b["translated_text"] for b in db.load_bubbles(pid)] == ["good"]


@needs_cv2
def test_redo_with_partial_ocr_failure_keeps_the_page(client, monkeypatch):
    did = _drama()
    pid = _page(did)
    db.save_bubbles(pid, [_region(1, translated_text="good one"),
                          _region(50, translated_text="good two")])
    before = [b["id"] for b in db.load_bubbles(pid)]

    def detect(image_path, lang, page_id=None, **kw):
        # one region read, one lost to an OCR error
        return [_region(5, "你好"), _region(50, "")], [
            ("error", "OCR failed on 1 of 2 regions. Check that the OCR backend is installed.")]
    monkeypatch.setattr(scanlate, "detect_and_ocr_page", detect)
    _run(client, did, mode="page", page_id=pid, engine="fake")
    st = wait_for_job(f"scanlate_{did}", timeout=20)
    assert "kept unchanged" in st["message"]
    rows = db.load_bubbles(pid)
    assert [b["id"] for b in rows] == before
    assert [b["translated_text"] for b in rows] == ["good one", "good two"]
    assert "OCR" in db.get_page(pid)["run_notes"]


@needs_cv2
def test_redo_where_nothing_gets_translated_keeps_the_page(client, monkeypatch):
    patch_setting(monkeypatch, "scanlate_sfx_gloss", False)
    did = _drama()
    pid = _page(did)
    db.save_bubbles(pid, [_region(1, translated_text="good")])
    # only an SFX region has text, so nothing is sent for translation
    monkeypatch.setattr(scanlate, "detect_and_ocr_page",
                        lambda *a, **k: ([_region(5, "砰", kind="sfx")], []))
    _run(client, did, mode="page", page_id=pid, engine="fake")
    st = wait_for_job(f"scanlate_{did}", timeout=20)
    assert "kept unchanged" in st["message"]
    assert [b["translated_text"] for b in db.load_bubbles(pid)] == ["good"]


@needs_cv2
@pytest.mark.parametrize("read, kept", [
    ([_region(1, "夏日祭", kind="sign", skip=True)], [""]),
    ([_region(1, "夏日祭", kind="sign", skip=True, y=900)], ["Summer Fair"]),
], ids=["the title is read as one to leave", "the box left as drawn is another one"])
def test_redo_of_a_page_whose_only_text_is_now_left_as_drawn(client, monkeypatch, read, kept):
    did = _drama()
    pid = _page(did)
    db.save_bubbles(pid, [_region(1, "夏日祭", translated_text="Summer Fair")])
    monkeypatch.setattr(scanlate, "detect_and_ocr_page", lambda *a, **k: (read, []))
    _run(client, did, mode="page", page_id=pid, engine="fake")
    wait_for_job(f"scanlate_{did}", timeout=20)
    assert [b["translated_text"] for b in db.load_bubbles(pid)] == kept
    if kept == [""]:
        assert not db.get_page(pid)["rendered_filename"]


@needs_cv2
def test_redo_keeps_the_page_when_one_chunk_of_a_dense_page_is_rejected(client, monkeypatch):
    did = _drama()
    pid = _page(did)
    old = [_region(i, text=f"旧{i}", translated_text=f"good {i}") for i in range(45)]
    db.save_bubbles(pid, old)
    before = [(b["id"], b["translated_text"]) for b in db.load_bubbles(pid)]
    new = [_region(i, text=f"新{i}") for i in range(45)]
    monkeypatch.setattr(scanlate, "detect_and_ocr_page", lambda *a, **k: (new, []))
    replies = iter([
        json.dumps({"translations": {str(i): f"new {i}" for i in range(40)},
                    "context_summary": "s"}),
        "not json"])                                    # the second chunk (5 regions)
    monkeypatch.setattr(engine_llm_tasks, "call_llm_json", lambda *a, **k: next(replies))
    monkeypatch.setattr(run_svc, "_build_engine", lambda name: _LLM())
    _run(client, did, mode="page", page_id=pid, engine="claude")
    st = wait_for_job(f"scanlate_{did}", timeout=20)
    assert "kept unchanged" in st["message"]
    assert [(b["id"], b["translated_text"]) for b in db.load_bubbles(pid)] == before
    assert "weren't translated" in db.get_page(pid)["run_notes"]


@needs_cv2
def test_a_partly_translated_first_run_still_saves_what_was_translated(client, monkeypatch):
    did = _drama()
    pid = _page(did)
    new = [_region(i, text=f"新{i}") for i in range(45)]
    monkeypatch.setattr(scanlate, "detect_and_ocr_page", lambda *a, **k: (new, []))
    replies = iter([json.dumps({"translations": {str(i): f"new {i}" for i in range(40)},
                                "context_summary": "s"}), "not json"])
    monkeypatch.setattr(engine_llm_tasks, "call_llm_json", lambda *a, **k: next(replies))
    monkeypatch.setattr(run_svc, "_build_engine", lambda name: _LLM())
    _run(client, did, mode="page", page_id=pid, engine="claude")
    wait_for_job(f"scanlate_{did}", timeout=20)
    done = [b for b in db.load_bubbles(pid) if b["translated_text"]]
    assert len(done) == 40 and "weren't translated" in db.get_page(pid)["run_notes"]


@needs_cv2
def test_redo_with_ocr_error_keeps_hand_corrected_source_text(client, monkeypatch):
    did = _drama()
    pid = _page(did)
    db.save_bubbles(pid, [_region(1, text="手改", translated_text=""),
                          _region(50, text="另一个", translated_text="")])
    before = [(b["id"], b["source_text"]) for b in db.load_bubbles(pid)]
    paid = []
    monkeypatch.setattr(engine_llm_tasks, "call_llm_json",
                        lambda *a, **k: paid.append(1) or "{}")
    monkeypatch.setattr(scanlate, "detect_and_ocr_page", lambda *a, **k: (
        [_region(5, "你好"), _region(50, "")], [("error", "OCR failed on 1 of 2 regions.")]))
    _run(client, did, mode="page", page_id=pid, engine="fake")
    st = wait_for_job(f"scanlate_{did}", timeout=20)
    assert "kept unchanged" in st["message"]
    assert [(b["id"], b["source_text"]) for b in db.load_bubbles(pid)] == before
    assert paid == []


@needs_cv2
def test_a_redo_that_will_be_thrown_away_is_not_translated_or_billed(client, monkeypatch):
    did = _drama()
    pid = _page(did)
    db.save_bubbles(pid, [_region(1, translated_text="good")])
    paid = []
    monkeypatch.setattr(engine_llm_tasks, "call_llm_json",
                        lambda *a, **k: paid.append(1) or "{}")
    monkeypatch.setattr(run_svc, "_build_engine", lambda name: _LLM())
    monkeypatch.setattr(scanlate, "detect_and_ocr_page", lambda *a, **k: (
        [_region(5, "你好"), _region(50, "")], [("error", "OCR failed on 1 of 2 regions.")]))
    _run(client, did, mode="page", page_id=pid, engine="claude")
    wait_for_job(f"scanlate_{did}", timeout=20)
    assert paid == []
    assert [b["translated_text"] for b in db.load_bubbles(pid)] == ["good"]


def test_answers_are_applied_by_key_not_position(monkeypatch):
    import services.scanlate_run_service as rs
    monkeypatch.setattr(engine_llm_tasks, "call_llm_json", lambda *a, **k: json.dumps(
        {"translations": {"2": "C", "0": "A"}, "context_summary": "s"}))
    regions = [_region(1, text="甲"), _region(2, text="乙", skip=True), _region(3, text="丙")]
    ok, ctx = rs._translate(regions, _LLM(), "claude", {"source_language": "ja"}, None, "", 1, [])
    assert ok and ctx == "s"
    assert [b["translated_text"] for b in regions] == ["A", "", "C"]


def test_source_language_and_usage_reach_machine_translation(isolated_db):
    class MT:
        name = "fake_mt"
        model = "fake_mt"
        supports_reference = False
        last_usage = {}

        def __init__(self):
            self.contexts = []

        def translate_batch(self, lines, context):
            self.contexts.append(context)
            self.last_usage = {"input_tokens": len(lines[0])}
            return ["T" + lines[0]]
    spent, engine = [], MT()
    result, _ = scanlate_translate.translate_regions_by_id(
        {"0": "こんにちは", "1": "さよなら"}, engine, {"source_language": "ja"},
        usage_cb=lambda i, o: spent.append(i))
    assert result == {"0": "Tこんにちは", "1": "Tさよなら"}
    assert [c["source_language"] for c in engine.contexts] == ["ja", "ja"]
    assert spent == [5, 4]


def test_llm_prompt_names_the_source_language(monkeypatch):
    prompts = []

    def fake(engine, prompt, **kw):
        prompts.append(prompt)
        return json.dumps({"translations": {"0": "A"}})
    monkeypatch.setattr(engine_llm_tasks, "call_llm_json", fake)
    scanlate_translate.translate_regions_by_id({"0": "あ"}, _LLM(), {"source_language": "ja"})
    assert "Japanese" in prompts[0]


@needs_cv2
def test_unmatched_answer_keeps_ocr_and_notes_it(client, fake_detect, monkeypatch):
    did = _drama()
    pid = _page(did)
    monkeypatch.setattr(engine_llm_tasks, "call_llm_json",
                        lambda *a, **k: '{"translations": ["Hello", "Bye"]}')
    monkeypatch.setattr(run_svc, "_build_engine", lambda name: _LLM())
    _run(client, did, engine="claude")
    wait_for_job(f"scanlate_{did}", timeout=20)
    rows = db.load_bubbles(pid)
    assert [b["source_text"] for b in rows][:2] == ["你好", "再见"]
    assert all(b["translated_text"] == "" for b in rows)
    assert "could not be matched" in db.get_page(pid)["run_notes"]
    assert db.get_page(pid)["rendered_filename"] is None      # nothing to typeset


@needs_cv2
def test_secret_and_path_in_error_are_redacted(client, monkeypatch):
    did = _drama()
    pid = _page(did)

    def detect(*a, **k):
        raise RuntimeError("401 for key sk-ant-api03-SECRETSECRETSECRET1234 reading "
                           "/home/alex/baihe/library/dramas/1/pages/page_0000.png")
    monkeypatch.setattr(scanlate, "detect_and_ocr_page", detect)
    _run(client, did, engine="fake")
    st = wait_for_job(f"scanlate_{did}", timeout=20)
    # Its only page failed, so the run itself fails, with the reason redacted.
    assert st["status"] == "error" and "<path>" in st["error"]
    assert not any(t in st["error"] + st["message"] for t in ("SECRETSECRET", "/home/alex"))
    notes = db.get_page(pid)["run_notes"]
    assert "SECRETSECRET" not in notes and "/home/alex" not in notes and "<path>" in notes
    r = client.get(f"/api/scanlate/dramas/{did}/pages/{pid}")
    assert "SECRETSECRET" not in r.text and "/home/alex" not in r.text


@needs_cv2
def test_cancel_between_pages(client, monkeypatch):
    did = _drama()
    p1, p2 = _page(did, 0), _page(did, 1)
    seen = []
    # The chapter pre-read would detect both pages before "Page 1 of 2" is
    # reported, so the cancel below could never come from inside page 1.
    patch_setting(monkeypatch, "scanlate_chapter_brief", False)
    # Page 1 is detected ahead on a worker thread: the cancel must come once
    # the run has started on page 1, as a person's cancel does, not before
    # the run's first between-pages check.
    on_page_1 = threading.Event()
    real_progress = background_jobs.update_progress

    def progress(job_id, value, message=""):
        real_progress(job_id, value, message)
        if message == "Page 1 of 2":
            on_page_1.set()
    monkeypatch.setattr(run_svc.background_jobs, "update_progress", progress)

    def detect(image_path, lang, page_id=None, **kw):
        seen.append(page_id)
        assert on_page_1.wait(10)
        background_jobs.request_cancel(f"scanlate_{did}")
        return [_region(5)], []
    monkeypatch.setattr(scanlate, "detect_and_ocr_page", detect)
    _run(client, did, engine="fake")
    assert wait_for_job(f"scanlate_{did}", timeout=20)["status"] == "cancelled"
    assert seen == [p1] and len(db.load_bubbles(p1)) == 1 and db.load_bubbles(p2) == []


def _cancel_while_lock_held(jid, call):
    """Runs `call` in a thread while the pipeline lock is held elsewhere, then
    cancels the job; returns what the thread raised and how long it took."""
    _put_job(jid)
    raised, lock = [], pages_svc.pipeline_lock()

    def worker():
        try:
            call()
        except BaseException as exc:
            raised.append(exc)
    with lock:
        t = threading.Thread(target=worker)
        t.start()
        time.sleep(0.3)
        assert t.is_alive()
        background_jobs.request_cancel(jid)
        started = time.monotonic()
        t.join(3)
        assert not t.is_alive()
    return raised, time.monotonic() - started


def test_cancel_ends_the_wait_for_the_pipeline_lock_in_a_run(isolated_db, monkeypatch):
    did = _drama()
    pid = _page(did)
    monkeypatch.setattr(scanlate, "detect_and_ocr_page",
                        lambda *a, **k: pytest.fail("detect ran without the lock"))
    drama = db.get_drama(did)
    raised, took = _cancel_while_lock_held(
        f"scanlate_{did}", lambda: run_svc._process_page(
            did, drama, pid, "all", None, "fake",
            {"detect_backend": "auto", "ocr_backend": None}, None, f"scanlate_{did}"))
    assert [type(e) for e in raised] == [background_jobs.JobCancelled] and took < 1


def test_cancel_ends_the_wait_for_the_pipeline_lock_in_a_render(isolated_db):
    from services import scanlate_render_service as render_svc
    did = _drama()
    pid = _page(did)
    db.save_bubbles(pid, [_region(5, translated_text="hi")])
    jid = f"scanlate_{did}"
    raised, took = _cancel_while_lock_held(
        jid, lambda: render_svc.render_page(did, pid, cancel_check=lambda: render_svc.check_cancel(jid)))
    assert [type(e) for e in raised] == [background_jobs.JobCancelled] and took < 1


def test_cancel_while_waiting_to_render_ends_the_job_cancelled_with_no_page_note(isolated_db):
    from services import scanlate_render_service as render_svc
    did = _drama()
    pid = _page(did)
    db.save_bubbles(pid, [_region(5, translated_text="hi")])
    jid = f"scanlate_{did}"
    raised, took = _cancel_while_lock_held(jid, lambda: render_svc._render_job(jid, did, [pid]))
    assert [type(e) for e in raised] == [background_jobs.JobCancelled] and took < 1
    assert not (db.get_page(pid).get("run_notes") or "").strip("[] ")


def test_a_cancel_raised_by_the_render_after_a_translate_is_not_a_page_note(isolated_db, monkeypatch):
    did = _drama()
    pid = _page(did)
    jid = f"scanlate_{did}"
    _put_job(jid)

    def cancelled(*a, **k):
        raise background_jobs.JobCancelled(jid)
    monkeypatch.setattr(scanlate, "detect_and_ocr_page",
                        lambda *a, **k: ([_region(5, translated_text="hi")], []))
    monkeypatch.setattr(run_svc, "_translate", lambda *a, **k: (True, "ctx"))
    monkeypatch.setattr(run_svc.render_svc, "render_page", cancelled)
    with pytest.raises(background_jobs.JobCancelled):
        run_svc._process_page(did, db.get_drama(did), pid, "all", None, "fake",
                              {"detect_backend": "auto", "ocr_backend": None}, (None, ""), jid)
    assert "Render failed" not in (db.get_page(pid).get("run_notes") or "")


@needs_cv2
def test_run_refusals(client, monkeypatch):
    from services import translate_service
    did = _drama()
    assert _run(client, did, engine="fake").status_code == 400      # no pages
    _page(did)
    assert _run(client, did, engine="nope").status_code == 422
    assert _run(client, did, engine="fake", detect_backend="gpu").status_code == 422
    monkeypatch.setattr(translate_service, "resolve_api_key", lambda name: None)
    assert _run(client, did, engine="claude").status_code == 503
    monkeypatch.undo()
    monkeypatch.setattr(ocr, "require_backend", lambda backend, cmd=None: None)
    db.save_bubbles(db.list_pages(did)[0]["id"], [_region(1, translated_text="x")])
    _put_job(f"scanlate_{did}")
    assert _run(client, did, engine="fake").status_code == 409
    assert client.post(f"/api/scanlate/dramas/{did}/render", json={}).status_code == 409
    assert client.post(f"/api/scanlate/dramas/{did}/export", json={}).status_code == 409
    assert _run(client, 9999, engine="fake").status_code == 404


def test_scanlate_job_blocks_drama_delete(isolated_db):
    from services import drama_service
    did = _drama()
    _put_job(f"scanlate_{did}")
    assert drama_service.job_running_for_drama(did)


def test_engine_gate_for_household_user(isolated_db, monkeypatch):
    from services import model_readiness_service
    # On disk, so the remote run is refused only by the rule under test.
    monkeypatch.setattr(model_readiness_service, "ocr_ready", lambda *a: True)
    app = create_app(ApiSettings(auth_mode="on"))
    c = TestClient(app, base_url="https://baihe.example.com", raise_server_exceptions=False)
    u = auth_service.add_user("kid@example.com")
    s = auth_service.create_session(u["id"], "pytest", "203.0.113.9")
    h = {"Cookie": f"{api_auth.COOKIE_NAME}={s['session_token']}",
         api_auth.CSRF_HEADER: s["csrf_token"]}
    did = _drama()
    url = f"/api/scanlate/dramas/{did}/run"
    assert c.post(url, json={"engine": "claude"}, headers=h).status_code == 403
    # no pages yet, so a free engine gets past the permission check to a 400
    assert c.post(url, json={"engine": "fake"}, headers=h).status_code == 400


# --- S6 / S8 ------------------------------------------------------------------------

@needs_cv2
def test_render_uses_db_regions_and_leaves_blank_untouched(client):
    did = _drama()
    pid = _page(did, w=200, h=120)
    db.save_bubbles(pid, [_region(x=10, translated_text="Hello", y=10, w=80, h=40),
                          _region(x=110, translated_text="", y=10, w=60, h=40),
                          _region(x=10, translated_text="BANG", kind="sfx", y=70)])
    r = client.post(f"/api/scanlate/dramas/{did}/render", json={"page_id": pid})
    assert r.status_code == 200
    assert wait_for_job(f"scanlate_{did}", timeout=20)["status"] == "done"
    page = db.get_page(pid)
    out = os.path.join(db.drama_dir(did), page["rendered_filename"])
    with Image.open(out) as im:
        px = im.convert("RGB")
        # the blank region and the SFX region are untouched (still plain white)
        assert px.getpixel((140, 30)) == (255, 255, 255)
        assert px.getpixel((50, 90)) == (255, 255, 255)
    assert "no translation" in page["run_notes"]
    leftovers = [n for n in os.listdir(os.path.dirname(out)) if n.startswith(".typeset_")]
    assert leftovers == []


@needs_cv2
def test_concurrent_renders_do_not_collide(tmp_path):
    src = tmp_path / "p.png"
    src.write_bytes(_png(120, 80))
    out = str(tmp_path / "out.png")
    errors = []

    def go():
        try:
            scanlate_render.process_page(str(src), [_region(5, translated_text="Hi")], out)
        except Exception as e:  # pragma: no cover - the failure being guarded against
            errors.append(e)
    threads = [threading.Thread(target=go) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert sorted(os.listdir(tmp_path)) == ["out.png", "p.png"]


@needs_cv2
def test_export_zip_and_pdf(client):
    did = _drama()
    p1, p2 = _page(did, 0), _page(did, 1)
    db.save_bubbles(p1, [_region(5, translated_text="Hello")])
    r = client.post(f"/api/scanlate/dramas/{did}/export", json={"formats": ["zip", "pdf"]})
    assert r.status_code == 200, r.text
    st = wait_for_job(f"scanlate_{did}", timeout=20)
    assert st["status"] == "done" and "1 page(s) have no translated text" in st["message"]
    z = client.get(f"/api/artifacts/dramas/{did}/scanlate_zip")
    assert z.status_code == 200
    names = zipfile.ZipFile(io.BytesIO(z.content)).namelist()
    assert names == ["page_0001.png", "page_0002.png"]
    pdf = client.get(f"/api/artifacts/dramas/{did}/scanlate_pdf")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    assert db.get_page(p1)["rendered_filename"]          # rendered on the way
    assert client.post(f"/api/scanlate/dramas/{did}/export",
                       json={"formats": ["docx"]}).status_code == 422


@pytest.fixture
def drawn(monkeypatch):
    """Stands in for the page drawing: the picture is as wide as its English is long (1 with none), and
    the English of each page drawn is listed."""
    texts = []

    def process_page(src, bubbles, out, **kw):
        texts.append(" ".join(b["translated_text"] for b in bubbles))
        with open(out, "wb") as f:
            f.write(_png(w=len(texts[-1]) or 1, h=4))
        return out, []
    monkeypatch.setattr(scanlate_render, "process_page", process_page)
    return texts


def _exported_widths(client, did):
    assert client.post(f"/api/scanlate/dramas/{did}/export", json={"formats": ["zip"]}).status_code == 200
    job = wait_for_job(f"scanlate_{did}", timeout=20)
    assert job["status"] == "done", job
    widths = []
    with zipfile.ZipFile(io.BytesIO(client.get(f"/api/artifacts/dramas/{did}/scanlate_zip").content)) as zf:
        for name in zf.namelist():
            with Image.open(io.BytesIO(zf.read(name))) as im:
                widths.append(im.size[0])
    return widths, job["message"]


def _retype(pid, text):
    box = db.load_bubbles(pid)[0]
    assert db.edit_region(pid, box["id"], {"translated_text": text}, db.get_page(pid)["rev"])[0] == "saved"


def test_an_export_draws_a_page_again_after_a_saved_edit(client, drawn):
    did = _drama()
    p1, p2 = _page(did, 0), _page(did, 1)
    db.save_bubbles(p1, [_region(5, translated_text="First")])
    db.save_bubbles(p2, [_region(5, translated_text="Another page")])
    assert _exported_widths(client, did)[0] == [5, 12]
    _retype(p1, "Second try")
    assert _exported_widths(client, did)[0] == [10, 12]
    assert _exported_widths(client, did)[0] == [10, 12]
    assert drawn == ["First", "Another page", "Second try"]       # only the edited page, once


def test_an_export_draws_a_page_edited_while_an_earlier_one_was_drawn(client, drawn, monkeypatch):
    did = _drama()
    p1, p2 = _page(did, 0), _page(did, 1)
    db.save_bubbles(p1, [_region(5, translated_text="One")])
    db.save_bubbles(p2, [_region(5, translated_text="Two")])
    assert _exported_widths(client, did)[0] == [3, 3]
    _retype(p1, "One again")
    real = scanlate_render.process_page

    def edit_the_next_page(src, bubbles, out, **kw):
        if bubbles[0]["translated_text"] == "One again":
            _retype(p2, "Two edited")
        return real(src, bubbles, out, **kw)
    monkeypatch.setattr(scanlate_render, "process_page", edit_the_next_page)
    assert _exported_widths(client, did)[0] == [9, 10]


def test_an_export_draws_a_page_whose_first_box_is_saved_meanwhile(client, drawn, monkeypatch):
    did = _drama()
    p1, p2 = _page(did, 0), _page(did, 1)
    db.save_bubbles(p1, [_region(5, translated_text="One")])
    real = scanlate_render.process_page

    def add_a_box_to_the_next_page(src, bubbles, out, **kw):
        if bubbles[0]["translated_text"] == "One":
            assert db.create_region(p2, _region(5, translated_text="Typed"), 0)[0] == "saved"
        return real(src, bubbles, out, **kw)
    monkeypatch.setattr(scanlate_render, "process_page", add_a_box_to_the_next_page)
    widths, message = _exported_widths(client, did)
    assert widths == [3, 5] and message == "Exported 2 page(s)."


@pytest.mark.parametrize("edited, archive", [(0, [3, 3]), (1, [3, 3]), (2, [3, 3])])
def test_an_export_says_when_a_page_was_edited_too_late_for_it(client, drawn, monkeypatch, edited, archive):
    """While the second page is drawn: the first is done, the second is being drawn from the text it had."""
    did = _drama()
    pages = [_page(did, 0), _page(did, 1)]
    db.save_bubbles(pages[0], [_region(5, translated_text="One")])
    db.save_bubbles(pages[1], [_region(5, translated_text="Two")])
    real, typed = scanlate_render.process_page, []

    def edit_while_the_second_is_drawn(src, bubbles, out, **kw):
        if bubbles[0]["translated_text"] == "Two":
            typed.extend(_retype(pid, "Typed late") for pid in pages[:edited])
        return real(src, bubbles, out, **kw)
    monkeypatch.setattr(scanlate_render, "process_page", edit_while_the_second_is_drawn)
    widths, message = _exported_widths(client, did)
    assert widths == archive and len(typed) == edited
    assert (f"{edited} page(s) were edited" in message) is bool(edited)
    assert _exported_widths(client, did) == ([10] * edited + [3] * (2 - edited), "Exported 2 page(s).")


def test_an_export_of_a_page_whose_last_box_was_deleted_is_the_original_and_not_called_edited(client, drawn):
    did = _drama()
    pid = _page(did)
    db.save_bubbles(pid, [_region(5, translated_text="First")])
    assert _exported_widths(client, did)[0] == [5]
    assert db.delete_region(pid, db.load_bubbles(pid)[0]["id"], db.get_page(pid)["rev"])[0] == "deleted"
    assert _exported_widths(client, did) == (
        [120], "Exported 1 page(s) (1 page(s) have no translated text and are the original).")


@pytest.mark.parametrize("boxes", [[], [_region(5)]])
def test_an_export_draws_a_page_that_only_has_brushed_strokes_once(client, drawn, boxes):
    did = _drama()
    pid = _page(did)
    db.save_bubbles(pid, boxes)
    db.add_erase_marks(pid, [{"r": 4, "p": [[20, 20]]}], 0, 300)
    assert _exported_widths(client, did) == ([1], "Exported 1 page(s).")
    assert _exported_widths(client, did)[0] == [1] and len(drawn) == 1


def test_a_cancelled_export_stops_at_the_page_it_was_drawing(client, drawn, monkeypatch):
    """It doesn't go on with the page's older picture, as it does when the drawing fails."""
    import background_jobs
    from services import scanlate_render_service as render_svc
    did = _drama()
    pid = _page(did)
    db.save_bubbles(pid, [_region(5, translated_text="First")])
    assert _exported_widths(client, did)[0] == [5]
    _retype(pid, "Second try")

    def cancelled(*a, **kw):
        raise background_jobs.JobCancelled("scanlate")
    monkeypatch.setattr(render_svc, "render_page", cancelled)
    client.post(f"/api/scanlate/dramas/{did}/export", json={"formats": ["zip"]})
    assert wait_for_job(f"scanlate_{did}", timeout=20)["status"] == "cancelled"
    assert not db.get_page(pid)["run_notes"]


def test_an_export_draws_a_picture_from_before_edits_were_tracked_once(client, drawn):
    did = _drama()
    pid = _page(did)
    db.save_bubbles(pid, [_region(5, translated_text="Edited since")])
    with open(os.path.join(db.drama_dir(did), "pages", "typeset_old.png"), "wb") as f:
        f.write(_png(w=3, h=4))
    db.update_page(pid, rendered_filename="pages/typeset_old.png")
    assert _exported_widths(client, did)[0] == [12]
    assert _exported_widths(client, did)[0] == [12] and drawn == ["Edited since"]


def test_a_page_that_cannot_be_drawn_again_is_exported_as_it_was_and_said_so(client, drawn, monkeypatch):
    did = _drama()
    p1, p2 = _page(did, 0), _page(did, 1)
    db.save_bubbles(p1, [_region(5, translated_text="First")])
    assert _exported_widths(client, did)[0] == [5, 120]
    _retype(p1, "Second try")

    def broken(*a, **kw):
        raise RuntimeError("no memory left")
    monkeypatch.setattr(scanlate_render, "process_page", broken)
    widths, message = _exported_widths(client, did)
    assert widths == [5, 120]
    assert "1 page(s) could not be typeset again" in message
    assert "no memory left" in db.get_page(p1)["run_notes"]


def test_an_edited_page_whose_text_goes_while_it_is_drawn_is_exported_as_the_original(client, drawn, monkeypatch):
    from services import scanlate_render_service as render_svc
    did = _drama()
    pid = _page(did)
    db.save_bubbles(pid, [_region(5, translated_text="First")])
    assert _exported_widths(client, did)[0] == [5]
    _retype(pid, "Second try")
    real = render_svc.render_page

    def cleared_first(drama_id, page_id, *a, **kw):
        _retype(page_id, "")
        return real(drama_id, page_id, *a, **kw)
    monkeypatch.setattr(render_svc, "render_page", cleared_first)
    assert _exported_widths(client, did)[0] == [120]


def test_export_cbz_has_ordered_pages_and_comic_info(client):
    series_id = db.create_series("My Series")
    did = _drama(series_id=series_id, episode_number=12)
    _page(did, 0), _page(did, 1)
    r = client.post(f"/api/scanlate/dramas/{did}/export", json={"formats": ["cbz"]})
    assert r.status_code == 200, r.text
    assert wait_for_job(f"scanlate_{did}", timeout=20)["status"] == "done"
    c = client.get(f"/api/artifacts/dramas/{did}/scanlate_cbz")
    assert c.status_code == 200
    assert ".cbz" in c.headers["content-disposition"]
    zf = zipfile.ZipFile(io.BytesIO(c.content))
    assert zf.namelist() == ["0001.png", "0002.png", "ComicInfo.xml"]
    info = zf.read("ComicInfo.xml").decode()
    assert "<Series>My Series</Series>" in info and "<Number>12</Number>" in info
    assert "<Title>Comic</Title>" in info and "<LanguageISO>en</LanguageISO>" in info


def test_export_one_bad_page_does_not_stop_the_rest(client):
    did = _drama()
    p1, p2 = _page(did, 0), _page(did, 1)
    os.remove(os.path.join(db.drama_dir(did), "pages", "page_0000.png"))
    client.post(f"/api/scanlate/dramas/{did}/export", json={"formats": ["zip"]})
    st = wait_for_job(f"scanlate_{did}", timeout=20)
    assert st["status"] == "done" and "1 failed" in st["message"]
    assert "Export skipped" in db.get_page(p1)["run_notes"]
    z = client.get(f"/api/artifacts/dramas/{did}/scanlate_zip")
    assert zipfile.ZipFile(io.BytesIO(z.content)).namelist() == ["page_0002.png"]


def test_export_temp_files_stay_out_of_the_artifact_folder(client, monkeypatch):
    from services import artifact_service, scanlate_render_service as render_svc
    did = _drama()
    _page(did, 0)
    seen = []
    real = render_svc._tmp_beside

    def spy(dest):
        tmp = real(dest)
        seen.append((os.path.dirname(tmp), os.path.dirname(dest)))
        return tmp
    monkeypatch.setattr(render_svc, "_tmp_beside", spy)
    client.post(f"/api/scanlate/dramas/{did}/export", json={"formats": ["zip", "pdf"]})
    assert wait_for_job(f"scanlate_{did}", timeout=20)["status"] == "done"
    assert seen and all(tmp_dir != art_dir for tmp_dir, art_dir in seen)
    # and an unfinished file is never served as the artifact
    folder = os.path.dirname(artifact_service.output_path(did, "scanlate_zip", "x.zip"))
    part = os.path.join(folder, ".export_new.part")
    with open(part, "wb") as f:
        f.write(b"half")
    os.utime(part, (time.time() + 100, time.time() + 100))
    assert artifact_service.get_artifact(did, "scanlate_zip")["name"] != ".export_new.part"


def test_pdf_export_is_capped_and_zip_is_not(client, monkeypatch):
    from services import scanlate_render_service as render_svc
    monkeypatch.setattr(render_svc, "MAX_PDF_EXPORT_PAGES", 1)
    did = _drama()
    _page(did, 0)
    _page(did, 1)
    assert client.post(f"/api/scanlate/dramas/{did}/export",
                       json={"formats": ["pdf"]}).status_code == 422
    assert client.post(f"/api/scanlate/dramas/{did}/export",
                       json={"formats": ["zip"]}).status_code == 200
    wait_for_job(f"scanlate_{did}", timeout=20)


@needs_cv2
def test_render_appends_to_the_run_notes(client):
    did = _drama()
    pid = _page(did)
    db.save_bubbles(pid, [_region(5, translated_text="Hi"), _region(60, translated_text="")])
    db.update_page(pid, run_notes=pages_svc.notes_to_json([("info", "Detector: OpenCV.")]))
    for _ in range(2):                                  # the second render adds no duplicate
        client.post(f"/api/scanlate/dramas/{did}/render", json={"page_id": pid})
        wait_for_job(f"scanlate_{did}", timeout=20)
    notes = json.loads(db.get_page(pid)["run_notes"])
    assert notes[0]["message"] == "Detector: OpenCV."
    assert sum("no translation" in n["message"] for n in notes) == 1


def test_clean_note_handles_spaces_in_paths():
    note = pages_svc.clean_note(r"failed at C:\Users\Alex Example\Baihe\p.png; url https://x.io/a")
    assert "Example" not in note and "Users" not in note and "https://x.io/a" in note
    assert "Alex Example" not in pages_svc.clean_note("bad /home/Alex Example/lib/p.png")


@pytest.mark.parametrize("path", [r"C:\Users\Alex Example\Baihe\p.png", r"\\NAS-EXAMPLE\Alex Example\Baihe\p.png"])
def test_clean_note_removes_a_windows_path_as_an_error_prints_it(path):
    """str() of an OSError doubles every backslash of the file it names."""
    error = PermissionError(13, "Access is denied", path, None, path)
    note = pages_svc.clean_note(f"Typesetting failed: {error}; try again")
    assert note == "Typesetting failed: [Errno 13] Access is denied: '<path>' -> '<path>'; try again"


def test_prepared_page_over_50mb_is_refused(client, monkeypatch):
    from services import comic_view_service
    did = _drama()
    monkeypatch.setattr(comic_view_service, "MAX_IMAGE_BYTES", 100)
    r = _upload(client, did, [("a.png", _png(200, 200, (1, 2, 3)), "image/png")])
    assert r.status_code == 422 and "too large once prepared" in r.json()["error"]["message"]
    assert db.list_pages(did) == []


def test_pdf_inflation_ceiling_is_applied_when_pypdf_has_one(monkeypatch):
    filters = pytest.importorskip("pypdf.filters")
    monkeypatch.setattr(filters, "ZLIB_MAX_OUTPUT_LENGTH", 10 * pages_svc._PDF_INFLATE_CAP,
                        raising=False)
    pages_svc._limit_pdf_inflation()
    assert filters.ZLIB_MAX_OUTPUT_LENGTH == pages_svc._PDF_INFLATE_CAP


def test_failed_error_note_write_is_logged(isolated_db, monkeypatch):
    import applog
    import background_jobs
    seen = []

    class Log:
        def warning(self, msg, *args):
            seen.append(msg % args)
    monkeypatch.setattr(applog, "get_logger", lambda: Log())
    monkeypatch.setattr(run_svc.render_svc, "check_cancel", lambda jid: None)
    monkeypatch.setattr(background_jobs, "update_progress", lambda *a, **k: None)
    monkeypatch.setattr(run_svc.settings_service, "resolve_ocr_backend", lambda lang: "auto")
    monkeypatch.setattr(run_svc.settings_service, "resolve_key", lambda k: None)
    patch_setting(monkeypatch, "tesseract_cmd", None)

    def page_fails(*a, **k):
        raise RuntimeError("page broke")

    def note_fails(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(run_svc, "_process_page", page_fails)
    monkeypatch.setattr(run_svc.db, "update_page", note_fails)
    monkeypatch.setattr(run_svc.db, "get_drama", lambda did: {})
    with pytest.raises(RuntimeError):
        run_svc._run_job("j", 1, "all", [7], "claude", object(), "auto")
    assert len(seen) == 1 and "page 7" in seen[0] and "disk full" in seen[0]


def _job_harness(monkeypatch):
    import background_jobs
    monkeypatch.setattr(run_svc.render_svc, "check_cancel", lambda jid: None)
    monkeypatch.setattr(background_jobs, "update_progress", lambda *a, **k: None)
    monkeypatch.setattr(run_svc.settings_service, "resolve_ocr_backend", lambda lang: "auto")
    monkeypatch.setattr(run_svc.settings_service, "resolve_key", lambda k: None)
    patch_setting(monkeypatch, "tesseract_cmd", None)
    monkeypatch.setattr(run_svc.db, "get_drama", lambda did: {})


def test_a_timed_out_call_stops_the_run_instead_of_failing_every_page(isolated_db, monkeypatch):
    """The abandoned request keeps the job's worker slot, so every later page
    would be refused with "still finishing" and written up as a failure."""
    from engine_backends import llm_tasks
    _job_harness(monkeypatch)
    processed, notes, scopes = [], [], []

    def page(drama_id, drama, pid, *a, **k):
        processed.append(pid)
        raise llm_tasks.LLMTaskTimeout("The AI engine did not answer within 330 seconds.")
    monkeypatch.setattr(run_svc, "_process_page", page)
    monkeypatch.setattr(run_svc.db, "update_page", lambda pid, **f: notes.append((pid, f)))
    real_scope = llm_tasks.bounded_llm_calls

    def spy(job_id, cancel_check, **kw):
        scopes.append(kw)
        return real_scope(job_id, cancel_check, **kw)
    monkeypatch.setattr(run_svc.llm_tasks, "bounded_llm_calls", spy)
    engine = type("E", (), {"name": "deepseek", "model": "m"})()
    with pytest.raises(llm_tasks.LLMTaskTimeout, match="did not answer"):
        run_svc._run_job("j", 1, "all", [7, 8, 9], "deepseek", engine, "auto")
    assert processed == [7]  # pages 8 and 9 were never attempted
    assert len(notes) == 1 and notes[0][0] == 7 and "did not answer" in notes[0][1]["run_notes"]
    # Each page is one request, and with thinking on DeepSeek may take the whole
    # client timeout to answer it.
    assert scopes[0]["deadline"] >= shared.SDK_REQUEST_TIMEOUT


def test_translate_helper_does_not_turn_a_timeout_into_a_warning(monkeypatch):
    from engine_backends import llm_tasks

    def hangs(*a, **k):
        raise llm_tasks.LLMTaskTimeout("did not answer")
    monkeypatch.setattr(scanlate_translate, "translate_regions_by_id", hangs)
    notes = []
    with pytest.raises(llm_tasks.LLMTaskTimeout):
        run_svc._translate([_region(5)], _LLM(), "claude", {}, None,
                           None, 1, notes)
    assert notes == []


def test_stored_page_error_note_is_redacted(isolated_db, monkeypatch):
    import background_jobs
    stored = []
    monkeypatch.setattr(run_svc.render_svc, "check_cancel", lambda jid: None)
    monkeypatch.setattr(background_jobs, "update_progress", lambda *a, **k: None)
    monkeypatch.setattr(run_svc.settings_service, "resolve_ocr_backend", lambda lang: "auto")
    monkeypatch.setattr(run_svc.settings_service, "resolve_key", lambda k: None)
    patch_setting(monkeypatch, "tesseract_cmd", None)

    def page_fails(*a, **k):
        raise RuntimeError("bad key sk-ant-abcdefghijklmnopqrstuvwxyz0123")
    monkeypatch.setattr(run_svc, "_process_page", page_fails)
    monkeypatch.setattr(run_svc.db, "update_page", lambda pid, **f: stored.append(f["run_notes"]))
    monkeypatch.setattr(run_svc.db, "get_drama", lambda did: {})
    with pytest.raises(RuntimeError):
        run_svc._run_job("j", 1, "all", [7], "claude", object(), "auto")
    assert len(stored) == 1 and "This page failed" in stored[0]
    assert "sk-ant-abcdefghijklmnopqrstuvwxyz0123" not in stored[0]


@needs_cv2
def test_a_headroom_refusal_in_detect_stops_the_job_with_its_message(client, monkeypatch):
    from memory_headroom import HeadroomError
    did = _drama()
    p1, p2 = _page(did, 0), _page(did, 1)
    seen = []

    def detect(image_path, lang, page_id=None, **kw):
        seen.append(page_id)
        raise HeadroomError("Not loading the OCR model: Keep free graphics memory.")
    monkeypatch.setattr(scanlate, "detect_and_ocr_page", detect)
    _run(client, did, mode="all", confirm=True, engine="fake")
    st = wait_for_job(f"scanlate_{did}", timeout=20)
    assert st["status"] == "error" and "Keep free graphics memory" in st["error"]
    assert seen == [p1]
    assert db.get_page(p2)["run_notes"] in (None, "", "[]")


@needs_cv2
def test_a_headroom_refusal_in_translate_stops_the_job_once(client, fake_detect, monkeypatch):
    from memory_headroom import HeadroomError
    did = _drama()
    _page(did, 0), _page(did, 1)
    attempts = []

    def refuse(*a, **kw):
        attempts.append(1)
        raise HeadroomError("Not loading the model: Keep free graphics memory.")
    monkeypatch.setattr(scanlate_translate, "translate_regions_by_id", refuse)
    _run(client, did, mode="all", confirm=True, engine="fake")
    st = wait_for_job(f"scanlate_{did}", timeout=20)
    assert st["status"] == "error" and "Keep free graphics memory" in st["error"]
    assert len(attempts) == 1


def test_a_headroom_refusal_in_ocr_is_not_turned_into_blank_text(monkeypatch):
    from memory_headroom import HeadroomError

    class Region:
        def to_bubble(self):
            return {"language": "zh"}
    monkeypatch.setattr(scanlate, "detect_bubbles", lambda *a, **k: [(0, 0, 10, 10)])
    monkeypatch.setattr(scanlate, "analyze_page_regions", lambda *a, **k: [Region()])

    def refuse(*a, **k):
        raise HeadroomError("Not loading the OCR model: Keep free graphics memory.")
    monkeypatch.setattr(scanlate, "ocr_box_region", refuse)
    with pytest.raises(HeadroomError):
        scanlate.detect_and_ocr_page("page.png", "zh")


def test_translation_asks_the_engine_not_to_think(isolated_db, monkeypatch):
    """One request per page: DeepSeek's hidden reasoning is most of a page's time."""
    from engine_backends import llm_tasks
    _job_harness(monkeypatch)
    scopes = []
    monkeypatch.setattr(run_svc, "_process_page", lambda *a, **k: "done")
    real_scope = llm_tasks.bounded_llm_calls

    def spy(job_id, cancel_check, **kw):
        scopes.append(kw)
        return real_scope(job_id, cancel_check, **kw)
    monkeypatch.setattr(run_svc.llm_tasks, "bounded_llm_calls", spy)
    engine = type("E", (), {"name": "deepseek", "model": "m"})()
    run_svc._run_job("j", 1, "all", [7], "deepseek", engine, "auto")
    assert scopes[0]["no_thinking"] is True


@needs_cv2
def test_next_page_is_detected_while_this_one_is_translated(client, monkeypatch):
    did = _drama()
    p1, p2 = _page(did, 0), _page(did, 1)
    detected, order = [], []

    def detect(image_path, lang, page_id=None, **kw):
        detected.append(page_id)
        order.append(("detect", page_id))
        return [_region(5, "你好")], []

    def translate(keyed, engine, drama, **kw):
        order.append(("translate", len(detected)))
        # Page 2's detection is already running (or done) while page 1 is still translating.
        deadline = time.monotonic() + 5
        while p2 not in detected and time.monotonic() < deadline:
            time.sleep(0.01)
        assert p2 in detected
        return {k: "hi" for k in keyed}, "ctx"
    monkeypatch.setattr(scanlate, "detect_and_ocr_page", detect)
    monkeypatch.setattr(scanlate_translate, "translate_regions_by_id", translate)
    _run(client, did, mode="all", confirm=True, engine="fake")
    assert wait_for_job(f"scanlate_{did}", timeout=20)["status"] == "done"
    assert detected == [p1, p2]
    assert [b["translated_text"] for b in db.load_bubbles(p2)] == ["hi"]


@needs_cv2
def test_a_page_failing_ocr_does_not_fail_the_next_one(client, monkeypatch):
    did = _drama()
    p1, p2 = _page(did, 0), _page(did, 1)

    def detect(image_path, lang, page_id=None, **kw):
        return [_region(5, "")] if page_id == p1 else [_region(5, "你好")], []
    monkeypatch.setattr(scanlate, "detect_and_ocr_page", detect)
    monkeypatch.setattr(scanlate_translate, "translate_regions_by_id",
                        lambda keyed, *a, **k: ({k: "hi" for k in keyed}, "ctx"))
    _run(client, did, mode="all", confirm=True, engine="fake")
    st = wait_for_job(f"scanlate_{did}", timeout=20)
    assert "1 failed" in st["message"] and "1 translated" in st["message"]


def test_export_without_typeset_text_writes_the_original_pages(client, monkeypatch):
    did = _drama()
    p1, p2 = _page(did, 0), _page(did, 1)
    db.save_bubbles(p1, [_region(5, translated_text="Hello")])
    monkeypatch.setattr(run_svc.render_svc, "render_page",
                        lambda *a, **k: pytest.fail("rendered for an original-pages export"))
    r = client.post(f"/api/scanlate/dramas/{did}/export", json={"formats": ["zip"], "typeset": False})
    assert r.status_code == 200, r.text
    st = wait_for_job(f"scanlate_{did}", timeout=20)
    assert st["status"] == "done" and "original" in st["message"] and "typeset" not in st["message"]
    z = client.get(f"/api/artifacts/dramas/{did}/scanlate_zip")
    orig = open(os.path.join(db.drama_dir(did), "pages", "page_0000.png"), "rb").read()
    assert zipfile.ZipFile(io.BytesIO(z.content)).read("page_0001.png") == orig


def test_export_message_names_the_pages_left_untranslated(client):
    did = _drama()
    _page(did, 0)
    client.post(f"/api/scanlate/dramas/{did}/export", json={"formats": ["zip"]})
    st = wait_for_job(f"scanlate_{did}", timeout=20)
    assert "1 page(s) have no translated text and are the original" in st["message"]


@needs_cv2
def test_job_summary_leads_with_the_failures(client, monkeypatch):
    did = _drama()
    pid = _page(did)
    monkeypatch.setattr(scanlate, "detect_and_ocr_page", lambda *a, **k: ([], []))
    _run(client, did, mode="page", page_id=pid, engine="fake")
    st = wait_for_job(f"scanlate_{did}", timeout=20)
    assert st["message"].startswith("Pages: 1 with no translation")
    assert "0 translated" in st["message"]


@needs_cv2
def test_page_with_no_bubbles_is_a_short_warning(tmp_path):
    import cv2
    import numpy as np
    blank = tmp_path / "blank.png"
    cv2.imwrite(str(blank), np.zeros((200, 200, 3), dtype=np.uint8))
    bubbles, notes = scanlate.detect_and_ocr_page(str(blank), "zh", detect_backend="cv")
    assert bubbles == []
    levels = [n[0] for n in notes]
    assert "warning" in levels and "error" not in levels
    assert len(notes[-1][-1]) < 300


def test_read_ahead_detection_keeps_the_runs_offline_switch(isolated_db, monkeypatch):
    """A run started away from the PC must never download a model, and the
    read-ahead runs on another thread."""
    from lib import model_offline
    did = _drama()
    p1, p2 = _page(did, 0), _page(did, 1)
    seen = []

    def detect(image_path, lang, page_id=None, **kw):
        seen.append((page_id, model_offline.active()))
        return [], []
    monkeypatch.setattr(scanlate, "detect_and_ocr_page", detect)
    jid = f"scanlate_{did}"
    _put_job(jid)
    engine = type("E", (), {"name": "deepseek", "model": "m"})()
    token = model_offline.set_offline(True)
    try:
        run_svc._run_job(jid, did, "all", [p1, p2], "deepseek", engine, "cv")
    finally:
        model_offline.reset(token)
    assert seen == [(p1, True), (p2, True)]


@needs_cv2
def test_a_missing_lama_model_is_noted_once_per_page(tmp_path, monkeypatch):
    src = tmp_path / "p.png"
    src.write_bytes(_png(200, 80))
    bubbles = [_region(x, translated_text="Hi") for x in (0, 60, 120)]
    monkeypatch.setattr(scanlate_render, "inpaint_region", lambda *a, **k: None)

    def run(cached):
        monkeypatch.setattr(scanlate_render, "lama_ml_weights_cached", lambda: cached)
        notes = []
        scanlate_render.process_page(str(src), [dict(b) for b in bubbles],
                                     str(tmp_path / f"out_{cached}.png"), notes=notes)
        return notes

    missing = ("error", "inpaint_unavailable", scanlate_render.LAMA_MISSING_NOTE)
    assert run(False).count(missing) == 1
    assert [n for n in run(True) if len(n) > 1 and n[1] == "inpaint_unavailable"] == []


def test_blank_regions_note_names_regions_by_position_among_all_bubbles():
    from services import scanlate_render_service as render_svc
    bubbles = [_region(i) for i in range(5)]
    note = render_svc._blank_regions_note
    assert note([bubbles[2]], bubbles) == "Region 3 had no translation and was left as the original."
    assert note([bubbles[1], bubbles[3], bubbles[4]], bubbles) == (
        "Regions 2, 4 and 5 had no translation and were left as the original.")
    assert note([bubbles[0], bubbles[1]], bubbles) == (
        "Regions 1 and 2 had no translation and were left as the original.")


def _read_ahead(monkeypatch, engine="claude"):
    """Runs start_run with the job launch stubbed; returns the pages the job would cover."""
    monkeypatch.setattr(run_svc, "_require_opencv", lambda: None)
    monkeypatch.setattr(run_svc, "_require_ocr_backend", lambda did: None)
    monkeypatch.setattr(run_svc, "_build_engine", lambda name: _LLM())
    started = {}
    monkeypatch.setattr(pages_svc, "start_drama_job",
                        lambda did, fn, jid, *args, description: started.update(targets=args[2]) or {"job_id": jid})
    return started


def test_read_ahead_covers_the_readers_page_and_the_few_visible_pages_after_it(client, monkeypatch):
    from services import translate_run_service
    monkeypatch.setattr(translate_run_service, "month_cap_usd", lambda: 5.0)
    started = _read_ahead(monkeypatch)
    did = _drama()
    ids = [_page(did, i) for i in range(6)]
    from comic import comic_chapters
    comic_chapters.set_hidden(did, [db.get_page(ids[2])["filename"]], True)
    run_svc.start_run(did, read_ahead_from=ids[1], engine="claude")
    assert started["targets"] == [ids[1], ids[3], ids[4], ids[5]]


def test_read_ahead_on_a_paid_engine_needs_a_monthly_cap(client, monkeypatch):
    from services import translate_run_service
    from lib.errors import UnsupportedOperationError
    monkeypatch.setattr(translate_run_service, "month_cap_usd", lambda: 0.0)
    started = _read_ahead(monkeypatch)
    did = _drama()
    ids = [_page(did, i) for i in range(3)]
    with pytest.raises(UnsupportedOperationError):
        run_svc.start_run(did, read_ahead_from=ids[0], engine="claude")
    assert not started


def test_read_ahead_on_ollama_needs_a_cap_swapped_in_or_not(client, monkeypatch):
    """Ollama runs hosted tags and is billed per token, so a read-ahead on it is held to the
    cap whether or not it stands in for a member's paid default."""
    from engine_backends import engine_registry
    from services import translate_run_service
    from lib.errors import UnsupportedOperationError
    monkeypatch.setattr(translate_run_service, "month_cap_usd", lambda: 0.0)
    monkeypatch.setattr(engine_registry, "effective_default_model", lambda name: "gemma4:31b-cloud")
    started = _read_ahead(monkeypatch)
    did = _drama()
    ids = [_page(did, i) for i in range(3)]
    with pytest.raises(UnsupportedOperationError):
        run_svc.start_run(did, read_ahead_from=ids[0], engine="ollama", engine_swapped=True)
    assert not started
    with pytest.raises(UnsupportedOperationError):
        run_svc.start_run(did, read_ahead_from=ids[0], engine="ollama")
    assert not started


def test_read_ahead_leaves_out_pages_that_have_nothing_to_do(client, monkeypatch):
    """A page whose read text is all skipped never gets a typeset image, so a
    run for it would only hold the job id. A page read but not translated
    still has its translation to do."""
    from services import translate_run_service
    monkeypatch.setattr(translate_run_service, "month_cap_usd", lambda: 5.0)
    started = _read_ahead(monkeypatch)
    did = _drama()
    unread, skipped, untranslated, ready = (_page(did, i) for i in range(4))
    db.save_bubbles(skipped, [{"x": 1, "y": 1, "w": 9, "h": 9, "source_text": "噪", "skip": True}])
    db.save_bubbles(untranslated, [{"x": 1, "y": 1, "w": 9, "h": 9, "source_text": "你好"}])
    db.save_bubbles(ready, [{"x": 1, "y": 1, "w": 9, "h": 9, "source_text": "你好",
                             "translated_text": "Hello"}])
    run_svc.start_run(did, read_ahead_from=unread, engine="claude")
    assert started["targets"] == [unread, untranslated, ready]


def test_read_ahead_with_nothing_to_do_starts_no_job(client, monkeypatch):
    from services import translate_run_service
    from lib.errors import UnsupportedOperationError
    monkeypatch.setattr(translate_run_service, "month_cap_usd", lambda: 5.0)
    started = _read_ahead(monkeypatch)
    did = _drama()
    ids = [_page(did, i) for i in range(2)]
    for pid in ids:
        db.save_bubbles(pid, [{"x": 1, "y": 1, "w": 9, "h": 9, "source_text": "噪", "skip": True}])
    with pytest.raises(UnsupportedOperationError) as e:
        run_svc.start_run(did, read_ahead_from=ids[0], engine="claude")
    assert e.value.details == {"reason": "NOTHING_TO_READ_AHEAD"}
    assert not started


def test_read_ahead_only_runs_missing_mode(client, monkeypatch):
    _read_ahead(monkeypatch)
    did = _drama()
    ids = [_page(did, i) for i in range(2)]
    with pytest.raises(InvalidInputError):
        run_svc.start_run(did, mode="all", confirm=True, read_ahead_from=ids[0], engine="claude")


def test_waiting_for_the_pipeline_lock_is_said_in_the_job_message(isolated_db, monkeypatch):
    did = _drama()
    pid = _page(did)
    jid = f"scanlate_{did}"
    messages = []
    monkeypatch.setattr(run_svc.background_jobs, "update_progress",
                        lambda job_id, frac, message="": messages.append((frac, message)))
    monkeypatch.setattr(scanlate, "detect_and_ocr_page", lambda *a, **k: ([], []))
    drama = db.get_drama(did)
    lock = run_svc.pages_svc.pipeline_lock()
    with lock:
        t = threading.Thread(target=lambda: run_svc._detect_stage(
            did, drama, pid, "all", {"detect_backend": "auto", "ocr_backend": None}, jid))
        t.start()
        time.sleep(0.5)
        assert [m for _, m in messages] == [run_svc._WAITING_NOTE]
    t.join(5)
    assert not t.is_alive()


def test_redo_of_chosen_pages_runs_them_in_reading_order_without_hidden_ones(client, monkeypatch):
    started = _read_ahead(monkeypatch)
    did = _drama()
    ids = [_page(did, i) for i in range(5)]
    from comic import comic_chapters
    comic_chapters.set_hidden(did, [db.get_page(ids[3])["filename"]], True)
    run_svc.start_run(did, mode="pages", page_ids=[ids[4], ids[3], ids[1]], confirm=True,
                      engine="claude", keep_text=True)
    assert started["targets"] == [ids[1], ids[4]]


def test_typeset_only_redo_covers_the_chosen_pages_that_have_regions(client, monkeypatch):
    from services import scanlate_render_service as render_svc
    from lib.errors import InvalidInputError, UnsupportedOperationError
    jobs = {}
    monkeypatch.setattr(pages_svc, "start_drama_job",
                        lambda did, fn, jid, *args, description: jobs.update(ids=args[1]) or {"job_id": jid})
    did = _drama()
    ids = [_page(did, i) for i in range(4)]
    for pid in (ids[0], ids[2]):
        db.save_bubbles(pid, [{"x": 1, "y": 1, "w": 5, "h": 5, "source_text": "a",
                               "translated_text": "b", "kind": "bubble"}])
    render_svc.start_render(did, page_ids=[ids[3], ids[2], ids[0]])
    assert jobs["ids"] == [ids[0], ids[2]]
    with pytest.raises(UnsupportedOperationError):
        render_svc.start_render(did, page_ids=[ids[1]])
    with pytest.raises(InvalidInputError):
        render_svc.start_render(did, page_id=ids[0], page_ids=[ids[0]])
    with pytest.raises(InvalidInputError):
        render_svc.start_render(did, page_ids=[999999])


# --- layout preview -----------------------------------------------------------

LAYOUT_URL = "/api/scanlate/dramas/{}/pages/{}/layout-preview"


def _lettered_page(path):
    """A blank page with a round, a narrow and a tilted balloon plus a box of lettering on the art, as regions."""
    cv2 = pytest.importorskip("cv2")
    page = np.full((900, 700, 3), 255, np.uint8)
    page[600:] = 150
    cv2.ellipse(page, (180, 160), (150, 110), 0, 0, 360, (0, 0, 0), 3)
    cv2.ellipse(page, (560, 200), (45, 150), 0, 0, 360, (0, 0, 0), 3)
    cv2.ellipse(page, (300, 450), (190, 100), 0, 0, 360, (0, 0, 0), 3)
    for i in range(5):
        x, y = 300 + 44 * (i - 2), 450 - 12 * (i - 2)
        page[y - 13:y + 13, x - 13:x + 13] = 20
    cv2.imwrite(str(path), page)
    boxes = [("bubble", 60, 80, 240, 160), ("bubble", 525, 80, 70, 240), ("bubble", 170, 370, 260, 160),
             ("caption", 80, 680, 500, 90)]
    return [{"id": 11 + i, "x": x, "y": y, "w": w, "h": h, "kind": kind, "font_size": 26, "font_category": "bold",
             "source_text": "你听说了吗", "translated_text": "Did you hear what they said yesterday?", "kind_confidence": 0.9}
            for i, (kind, x, y, w, h) in enumerate(boxes)]


def _turned(line, angle):
    cv2 = pytest.importorskip("cv2")
    middle = (line["x"] + line["w"] / 2, line["y"] + line["h"] / 2)
    return cv2.boxPoints((middle, (line["w"] + 6, line["h"] + 6), angle)).astype(np.int32)


@needs_cv2
def test_the_preview_is_where_the_real_page_is_lettered(tmp_path, monkeypatch):
    cv2 = pytest.importorskip("cv2")
    from scanlate import scanlate_render
    src, plain, reported = tmp_path / "p.png", tmp_path / "plain.png", tmp_path / "reported.png"
    regions = _lettered_page(src)
    before = sorted(os.listdir(tmp_path))
    preview = scanlate_render.layout_preview(str(src), regions)
    assert sorted(os.listdir(tmp_path)) == before
    assert (preview["width"], preview["height"]) == (700, 900)

    scanlate_render.process_page(str(src), regions, str(plain))
    drawn, real = [], scanlate_render._letter_page
    monkeypatch.setattr(scanlate_render, "_letter_page", lambda *a, **k: real(*a, placed=drawn, **k))
    scanlate_render.process_page(str(src), regions, str(reported))
    assert plain.read_bytes() == reported.read_bytes()
    assert preview["regions"] == drawn
    assert {r["id"] for r in drawn} == {11, 12, 13, 14}
    assert {r["id"]: r["angle"] for r in drawn}[13] == pytest.approx(-15, abs=2)

    ink = (cv2.imread(str(src)).astype(int) - cv2.imread(str(plain))).max(axis=2) > 100
    ink[375:525, 180:420] = cv2.imread(str(plain))[375:525, 180:420].max(axis=2) < 100   # its old text was erased
    covered = np.zeros(ink.shape, np.uint8)
    for region in drawn:
        for line in region["lines"]:
            one = np.zeros(ink.shape, np.uint8)
            cv2.fillPoly(one, [_turned(line, region["angle"])], 1)
            assert ink[one > 0].mean() > 0.1, line
            covered |= one
    assert ink[covered == 0].sum() < 0.01 * ink.sum()


@needs_cv2
def test_the_preview_route_answers_with_lines_and_no_path(client):
    did, pid = _lettered_drama()
    r = client.get(LAYOUT_URL.format(did, pid))
    assert r.status_code == 200, r.text
    body, ids = r.json(), [b["id"] for b in db.load_bubbles(pid)]
    assert set(body) == {"page_id", "width", "height", "regions"} and body["page_id"] == pid
    assert {x["id"]: x["tiny"] for x in body["regions"]} == {ids[0]: False, ids[1]: True}
    assert " ".join(ln["text"] for ln in body["regions"][0]["lines"]) == "Hello"
    assert "png" not in r.text and "pages" not in r.text
    assert not db.get_page(pid).get("rendered_filename")


@needs_cv2
def test_a_box_that_draws_nothing_does_not_stop_the_preview(client):
    did, pid = _lettered_drama()
    db.update_bubble_fields(db.load_bubbles(pid)[1]["id"], {"translated_text": "・・・"}, page_id=pid)
    r = client.get(LAYOUT_URL.format(did, pid))
    assert r.status_code == 200, r.text
    assert len(r.json()["regions"][0]["lines"]) == 1


@needs_cv2
def test_too_many_previews_or_too_large_a_page_is_refused(client, monkeypatch):
    from services import scanlate_render_service as render_svc
    did, pid = _lettered_drama()
    with monkeypatch.context() as m:
        m.setattr(render_svc, "_PREVIEW_SLOTS", threading.BoundedSemaphore(1))
        with render_svc._PREVIEW_SLOTS:
            assert client.get(LAYOUT_URL.format(did, pid)).status_code == 429
        assert client.get(LAYOUT_URL.format(did, pid)).status_code == 200
    monkeypatch.setattr(render_svc, "_PREVIEW_MAX_PIXELS", 1000)
    assert client.get(LAYOUT_URL.format(did, pid)).status_code == 400


@needs_cv2
def test_the_preview_checks_who_owns_the_page(client):
    _did, pid = _lettered_drama()
    other = db.create_drama(title_en="Other", source_language="zh")
    assert client.get(LAYOUT_URL.format(other, pid)).status_code == 404


def _lettered_drama():
    did = db.create_drama(title_en="Comic", source_language="zh")
    folder = os.path.join(db.drama_dir(did), "pages")
    os.makedirs(folder, exist_ok=True)
    Image.new("RGB", (200, 120), (255, 255, 255)).save(os.path.join(folder, "page_0000.png"))
    pid = db.create_page(did, 0, "pages/page_0000.png", 200, 120)
    db.save_bubbles(pid, [
        {"x": x, "y": 10, "w": w, "h": h, "source_text": "你好", "translated_text": text, "kind": "bubble",
         "font_size": 14, "skip": False, "font_category": "regular"}
        for x, w, h, text in ((10, 90, 50, "Hello"), (120, 40, 30, "Far too many words for a box this small"))])
    return did, pid


def test_many_tiny_texts_make_one_note():
    notes = []
    regions = [_region(i, reading_order=i) for i in range(4)]
    scanlate_render._note_tiny_text(notes, regions, [6, 30, 8, 7])
    assert [m for _level, m in notes] == ["Region 1, Region 3, Region 4 text fits only at 6 to 8px — may be illegible. "
                                          "Review manually."]


def test_a_render_note_names_the_box_by_the_page_views_number_and_says_nothing_of_opencv(isolated_db, monkeypatch):
    """Saved boxes keep no reading order: the tiny-text warning read "Region ?", and every render note but the
    missing-weights one was prefixed "Text cleanup fell back to OpenCV:" whatever it said."""
    from services import scanlate_render_service as render_svc
    did = _drama()
    pid = _page(did)
    db.save_bubbles(pid, [_region(5, translated_text="hi"), _region(60, translated_text="there")])

    def fake_process_page(src, bubbles, out, notes=None, **kwargs):
        scanlate_render._note_tiny_text(notes, bubbles[1:], [6])
        notes.append(("info", "erase_stats", "Erased 2 boxes."))
        notes.append(("warning", "inpaint_fallback", "The model is not available."))
        return out, []
    monkeypatch.setattr(scanlate_render, "process_page", fake_process_page)
    notes = []
    render_svc.render_page(did, pid, notes=notes)
    messages = [m for _level, m in notes]
    assert messages[0].startswith("Region 2 text fits only at 6px")
    assert messages[1] == "Erased 2 boxes."
    assert messages[2] == "Text cleanup fell back to OpenCV: The model is not available."
