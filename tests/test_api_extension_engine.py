"""The browser extension's translation engine under the API alone (inventory
G16): saved as an app setting, hooked into page_server at startup and on
change, key resolved from .env on the PC and never returned. page_server and
the scheduler are faked: no thread, no port."""
import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

import env_reader
import db
from services import page_server
from engine_backends import engine_registry, pricing
from api import auth as api_auth
from api import background
from api.api_config import ApiSettings
from api.server import create_app
from services import auth_service, extension_service, settings_service
from sources import store as src_store

SECRET = "sk-ant-TESTSECRET1234567890abcdef"
REMOTE = "https://baihe.example.com"


@pytest.fixture
def env(isolated_db, tmp_path, monkeypatch):
    """An empty .env for this test, no key env vars, faked bridge/scheduler."""
    from services import chapter_check_service
    path = tmp_path / ".env"
    monkeypatch.setattr(env_reader, "default_env_path", lambda: str(path))
    for names in settings_service.ENV_NAMES.values():
        for n in names:
            monkeypatch.delenv(n, raising=False)
    state = {"on": False, "starts": 0}

    def serve(port=page_server.DEFAULT_PORT):
        state["starts"] += 1
        state["on"] = True
        return True

    monkeypatch.setattr(page_server, "ensure_server_started", serve)
    monkeypatch.setattr(page_server, "server_running", lambda: state["on"])
    monkeypatch.setattr(chapter_check_service, "ensure_scheduler_started", lambda: None)
    monkeypatch.setattr(background, "_started", None)
    return path


def _write_key(path, value=SECRET):
    path.write_text(f"BAIHE_CLAUDE_KEY={value}\n", encoding="utf-8")


def _client(**kw):
    return TestClient(create_app(ApiSettings(**kw)), raise_server_exceptions=False)


def test_unsaved_engine_follows_scanlates_default(env):
    from services import scanlate_pages_service
    r = _client().get("/api/extension/engine")
    assert r.status_code == 200
    body = r.json()
    assert body["engine"] == scanlate_pages_service.default_engine()
    entry = next(e for e in body["engines"] if e["name"] == body["engine"])
    assert body["model"] is None and body["ready"] is entry["key_configured"]
    assert {e["name"] for e in body["engines"]} == set(engine_registry.ENGINES)
    assert all(set(e) == {"name", "label", "free", "models", "model_labels", "cloud_models",
                                "key_configured", "package_installed"}
               for e in body["engines"])


def test_the_default_engine_is_what_page_server_translates_with(env):
    from services import scanlate_pages_service
    env.write_text("BAIHE_OPENAI_KEY=sk-test-openai-key-1234567890\n", encoding="utf-8")
    expected = scanlate_pages_service.default_engine()
    extension_service.push_translation_config()
    assert page_server.get_translation_config()["engine"] == expected


def test_choosing_no_engine_stays_ocr_only_even_with_a_key(env):
    env.write_text("BAIHE_OPENAI_KEY=sk-test-openai-key-1234567890\n", encoding="utf-8")
    body = _client().post("/api/extension/engine", json={"engine": None}).json()
    assert body["engine"] is None and body["ready"] is False
    assert page_server.get_translation_config()["engine"] is None


def test_save_persists_and_pushes_key_server_side(env):
    _write_key(env)
    c = _client()
    model = list(pricing.CLAUDE_MODELS)[0]
    r = c.post("/api/extension/engine", json={"engine": "claude", "model": model})
    assert r.status_code == 200
    assert SECRET not in r.text
    assert r.json()["engine"] == "claude" and r.json()["model"] == model
    assert r.json()["ready"] is True
    assert db.get_app_setting(extension_service.ENGINE_SETTING) == {"engine": "claude",
                                                                     "model": model}
    config = page_server.get_translation_config()
    assert config["engine"] == "claude" and config["model"] == model
    assert config["api_key"] == SECRET
    # A fresh read (e.g. after a restart) comes back from the database.
    r = c.get("/api/extension/engine")
    assert r.json()["engine"] == "claude" and SECRET not in r.text


def test_key_saved_later_is_used_without_another_push(env):
    c = _client()
    r = c.post("/api/extension/engine", json={"engine": "claude"})
    assert r.json()["ready"] is False
    assert page_server._build_engine(page_server.get_translation_config()) is None
    _write_key(env)
    assert page_server.get_translation_config()["api_key"] == SECRET
    assert c.get("/api/extension/engine").json()["ready"] is True


def test_clearing_the_engine(env):
    _write_key(env)
    c = _client()
    c.post("/api/extension/engine", json={"engine": "claude"})
    r = c.post("/api/extension/engine", json={"engine": None})
    assert r.status_code == 200 and r.json()["engine"] is None
    config = page_server.get_translation_config()
    assert config["engine"] is None and config["api_key"] == ""


def test_invalid_input_changes_nothing_and_echoes_nothing(env):
    c = _client()
    c.post("/api/extension/engine", json={"engine": "fake"})
    bad = ({"engine": "nope-" + SECRET}, {"engine": "claude", "model": "gpt-" + SECRET},
           {"engine": None, "model": "claude-sonnet-5"}, {"engine": "fake_mt", "model": "x"},
           {"engine": 3}, {"engine": "claude", "api_key": SECRET})
    for body in bad:
        r = c.post("/api/extension/engine", json=body)
        assert r.status_code == 422, body
        assert SECRET not in r.text
    assert c.get("/api/extension/engine").json()["engine"] == "fake"


def test_startup_pushes_saved_engine(env):
    _write_key(env)
    extension_service.set_translation_settings("claude")
    page_server.set_config_provider(None)
    page_server.set_translation_config(engine=None, api_key="")
    src_store.set_setting("page_server_enabled", True)
    with TestClient(create_app(ApiSettings(background_services=True))):
        pass
    config = page_server.get_translation_config()
    assert config["engine"] == "claude" and config["api_key"] == SECRET
    assert page_server._build_engine(config) is not None


def test_startup_with_bridge_off_pushes_nothing(env):
    extension_service.set_translation_settings("fake")
    page_server.set_config_provider(None)
    page_server.set_translation_config(engine=None, api_key="")
    with TestClient(create_app(ApiSettings(background_services=True))):
        pass
    assert page_server.get_translation_config()["engine"] is None


def test_turning_the_bridge_on_pushes_the_engine(env):
    extension_service.set_translation_settings("fake")
    page_server.set_config_provider(None)
    page_server.set_translation_config(engine=None, api_key="")
    c = _client(background_services=True)
    assert c.post("/api/extension/enabled", json={"enabled": True}).status_code == 200
    config = page_server.get_translation_config()
    assert config["engine"] == "fake" and config["api_key"] == "local"


def test_stale_saved_engine_reads_as_none(env):
    db.set_app_setting(extension_service.ENGINE_SETTING, {"engine": "retired-engine"})
    assert extension_service.get_translation_settings()["engine"] is None
    assert extension_service.resolved_translation_config()["engine"] is None


def test_a_saved_local_ollama_model_reads_as_the_hosted_default(env):
    db.set_app_setting(extension_service.ENGINE_SETTING, {"engine": "ollama", "model": "qwen3:8b"})
    assert extension_service.get_translation_settings()["model"] is None
    config = extension_service.resolved_translation_config()
    assert config["engine"] == "ollama" and config["model"] is None
    assert page_server._build_engine(config).model == "gemma4:31b-cloud"


def test_a_saved_hosted_ollama_model_is_kept(env):
    db.set_app_setting(extension_service.ENGINE_SETTING, {"engine": "ollama", "model": "gpt-oss:120b-cloud"})
    assert extension_service.resolved_translation_config()["model"] == "gpt-oss:120b-cloud"


def test_text_block_translates_or_says_why_not(env):
    extension_service.set_translation_settings("claude")
    out = page_server.translate_text_block("你好", "zh", "en", store=False)
    assert out["translated_text"] == ""
    assert out["notes"][0][0] == "warning" and "(claude) has no key" in out["notes"][0][1]
    extension_service.set_translation_settings("fake")
    out = page_server.translate_text_block("你好", "zh", "en", store=False)
    assert out["engine"] == "fake" and out["translated_text"]
    assert not out["notes"]


def test_text_block_drops_site_notices_before_translating(env):
    extension_service.set_translation_settings("fake")
    body = ["她推开门，屋里很安静。"] * 8
    page = "\n".join(["关闭小说连续阅读模式，阅读体验更佳", *body, "内容未完，请继续阅读下一页"])
    out = page_server.translate_text_block(page, "zh", "en", store=False)
    assert out["source_text"] == "\n".join(body)


def test_broken_provider_keeps_pushed_config(env):
    page_server.set_translation_config(engine="fake", api_key="offline")

    def boom():
        raise RuntimeError("db gone")
    page_server.set_config_provider(boom)
    assert page_server.get_translation_config()["engine"] == "fake"


def _admin_headers():
    u = auth_service.grant_admin_local("admin@example.com")
    s = auth_service.create_session(u["id"])
    return {"Cookie": f"{api_auth.COOKIE_NAME}={s['session_token']}",
            api_auth.CSRF_HEADER: s["csrf_token"]}


def test_remote_admin_reads_but_cannot_write(env):
    _write_key(env)
    app = create_app(ApiSettings(auth_mode="on"))
    remote = TestClient(app, base_url=REMOTE, raise_server_exceptions=False)
    h = _admin_headers()
    r = remote.get("/api/extension/engine", headers=h)
    assert r.status_code == 200 and SECRET not in r.text
    assert remote.get("/api/extension/engine").status_code == 401
    r = remote.post("/api/extension/engine", json={"engine": "claude"}, headers=h)
    assert r.status_code == 403
    assert db.get_app_setting(extension_service.ENGINE_SETTING) is None


def test_remote_household_user_cannot_read(env):
    app = create_app(ApiSettings(auth_mode="on"))
    remote = TestClient(app, base_url=REMOTE, raise_server_exceptions=False)
    u = auth_service.add_user("member@example.com")
    s = auth_service.create_session(u["id"])
    r = remote.get("/api/extension/engine",
                   headers={"Cookie": f"{api_auth.COOKIE_NAME}={s['session_token']}"})
    assert r.status_code == 403


HF_TOKEN = "hf_" + "A1b2C3d4E5" * 4


def _set_prefs(**prefs):
    for name, value in prefs.items():
        db.set_app_setting(settings_service._PREF_PREFIX + name, value)


def test_resolved_config_carries_no_ocr_overrides_by_default(env):
    config = extension_service.resolved_translation_config()
    assert config["tesseract_cmd"] is None and config["hf_token"] is None
    assert config["ocr_backend"] is None and config["prefer_paddle_vl_manga"] is False


def test_resolved_config_carries_the_saved_ocr_settings(env):
    env.write_text(f"BAIHE_HF_TOKEN={HF_TOKEN}\n", encoding="utf-8")
    _set_prefs(tesseract_cmd="/opt/tess/tesseract", ocr_backend="tesseract",
               ocr_prefer_paddle_vl_manga=True)
    config = extension_service.resolved_translation_config()
    assert config["tesseract_cmd"] == "/opt/tess/tesseract"
    assert config["ocr_backend"] == "tesseract"
    assert config["prefer_paddle_vl_manga"] is True
    assert config["hf_token"] == HF_TOKEN
    # Also with no engine chosen: OCR-only pages still use the saved OCR setup.
    extension_service.set_translation_settings(None)
    assert extension_service.get_translation_settings()["engine"] is None
    extension_service.push_translation_config()
    assert page_server.get_translation_config()["tesseract_cmd"] == "/opt/tess/tesseract"


def test_a_saved_auto_backend_stays_language_driven(env):
    _set_prefs(ocr_backend="auto")
    assert extension_service.resolved_translation_config()["ocr_backend"] is None


def test_the_page_pipeline_receives_the_saved_ocr_settings(env, monkeypatch):
    from scanlate import scanlate
    env.write_text(f"BAIHE_HF_TOKEN={HF_TOKEN}\n", encoding="utf-8")
    _set_prefs(tesseract_cmd="/opt/tess/tesseract")
    seen = {}

    def fake_detect(image_path, source_language, **kwargs):
        seen.update(kwargs)
        return [], [("warning", f"download failed with token {HF_TOKEN}")]

    monkeypatch.setattr(scanlate, "detect_and_ocr_page", fake_detect)
    page_server.set_config_provider(extension_service.resolved_translation_config)
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (20, 20), (255, 255, 255)).save(buf, "PNG")
    out = page_server.translate_image(buf.getvalue(), "image/png", store=False,
                                      source_language="zh")
    assert seen["tesseract_cmd"] == "/opt/tess/tesseract"
    assert seen["hf_token"] == HF_TOKEN
    assert HF_TOKEN not in str(out) and "[REDACTED]" in str(out["notes"])


def test_no_response_exposes_the_ocr_settings_or_hf_token(env):
    env.write_text(f"BAIHE_HF_TOKEN={HF_TOKEN}\n", encoding="utf-8")
    _set_prefs(tesseract_cmd="/opt/tess/tesseract")
    c = _client()
    for r in (c.get("/api/extension/status"), c.get("/api/extension/engine"),
              c.post("/api/extension/engine", json={"engine": "fake"})):
        assert HF_TOKEN not in r.text and "/opt/tess" not in r.text


def test_pc_downloads_the_extension_as_a_zip(env):
    import io
    import zipfile
    r = _client().get("/api/extension/download")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/zip"
    assert "baihe-extension.zip" in r.headers["content-disposition"]
    names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    assert "baihe-extension/manifest.json" in names and "baihe-extension/background.js" in names
    assert not any(n.endswith((".py", ".pyc")) for n in names)


def test_the_extension_download_needs_a_sign_in_and_the_extension_right(env):
    from tests.test_device_tokens import _app, _h, _member, _remote
    app = _app()
    assert _remote(app).get("/api/extension/download").status_code in (401, 403)
    allowed, session_ok = _member("ext@example.com")
    r = _remote(app).get("/api/extension/download", headers=_h(session_ok))
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    denied, session_no = _member("noext@example.com", send=False)
    assert _remote(app).get("/api/extension/download", headers=_h(session_no)).status_code == 403


def test_download_says_so_when_the_extension_files_are_missing(env, monkeypatch, tmp_path):
    monkeypatch.setattr(extension_service, "_EXTENSION_DIR", str(tmp_path / "nope"))
    assert _client().get("/api/extension/download").status_code == 404


@pytest.mark.parametrize("language,backend,expected", [
    ("zh", "rapidocr", True), ("ko", "paddle", True), ("ja", "manga_ocr", False)])
def test_quick_read_looks_for_lettering_on_the_art_only_when_the_ocr_can(
        language, backend, expected, monkeypatch, tmp_path):
    import ocr
    monkeypatch.setattr(ocr, "rapidocr_model_path", lambda spec: str(tmp_path / spec["file"]))
    assert page_server._reads_art_captions(language, backend) is expected


def test_a_japanese_page_reads_its_titles_with_rapidocr_when_its_models_are_on_disk(
        monkeypatch, tmp_path):
    # Balloons are read with manga-ocr, one box at a time, so a title drawn on the art
    # was never read as a whole and each glyph the detector boxed was translated alone.
    import ocr
    from scanlate import scanlate
    monkeypatch.setattr(ocr, "rapidocr_model_path", lambda spec: str(tmp_path / spec["file"]))
    for spec in (ocr.RAPIDOCR_MEDIUM_DET_MODEL, ocr.RAPIDOCR_MEDIUM_REC_MODEL):
        (tmp_path / spec["file"]).write_bytes(b"x")
    assert page_server._reads_art_captions("ja", "manga_ocr") is True
    assert scanlate.caption_line_backend("ja", "manga_ocr") == "rapidocr"
    assert scanlate.caption_line_backend("ko", "manga_ocr") is None
