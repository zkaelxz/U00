"""The OpenAI-compatible server's settings (address, key, model), who may change or use it, and
how its unknown price is treated by estimates, caps, member limits and unattended work."""
import contextlib
import json
import sqlite3

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

import core
import db
import env_reader
import paid_limits
from api import auth as api_auth
from api.api_config import ApiSettings
from api.server import create_app
from engine_backends import compatible_server, engine_registry, paid_calls
from lib import http
from lib.errors import ForbiddenError, InvalidInputError, MissingKeyError, UnsupportedOperationError
from services import (auth_service, benchmark_judge_service, benchmark_lab_service,
                      benchmark_translate_sweep_service, compare_transcription_service, diagnostics_gaps_service,
                      engine_routing_service, extension_bridge_service, extension_service, glossary_extract_service,
                      library_admin_service, library_service, live_follow_poller, live_follow_service,
                      live_spend_service, model_reeval_service, page_run_service, page_server, paid_job_service,
                      queue_night, queue_service, queue_translate_settings, quick_read_runs, quick_video_service,
                      scanlate_pages_service, settings_service, spend_history_service, stronger_engine_service,
                      translate_preset_service, translate_run_service, translate_service, workspace_job_service)
from tests.job_helpers import wait_for_job
from tests.test_openai_compatible_engine import Reply

NAME = "openai_compatible"
URL_NAME = "openai_compatible_url"
KEY = "my+home/key=77"
HOME = "http://192.168.1.20:1234/v1"
PUBLIC = "https://llm.example.com/v1"
MODEL = "qwen/qwen3-8b@4bit"
SETTINGS = "/api/settings"
MODELS = f"{SETTINGS}/engine-routing/compatible-models"
TEXT = {"text": "你好", "source_language": "zh", "target_language": "en"}


@pytest.fixture
def env(isolated_db, tmp_path, monkeypatch):
    path = tmp_path / ".env"
    monkeypatch.setattr(env_reader, "default_env_path", lambda: str(path))
    for names in settings_service.ENV_NAMES.values():
        for name in names:
            monkeypatch.delenv(name, raising=False)
    return path


@pytest.fixture
def requests_sent(monkeypatch):
    """Every request the app tries to make; each is answered with the last item of `answers`."""
    sent, answers = [], [Reply(200, {"data": [{"id": "a"}, {"id": "/home/alex/b.gguf"}]})]

    def connect(url, ip, headers, timeout=None, method="GET", **kw):
        sent.append((method, url))
        return answers[-1]
    monkeypatch.setattr(http, "pinned_get", connect)
    return sent, answers


def _save(address=HOME, key=KEY, model=MODEL):
    settings_service.set_endpoint_url(URL_NAME, address)
    if key:
        settings_service.set_engine_key(NAME, key)
    settings_service.set_settings({"openai_compatible_model": model})


def _pc():
    return TestClient(create_app(ApiSettings(allow_key_writes=True)), base_url="http://127.0.0.1:8600",
                      client=("127.0.0.1", 50000), raise_server_exceptions=False,
                      headers={"X-Baihe-Local": "1"})     # as the React client sends


def _away():
    """The app as another device reaches it, signed in through the web address."""
    return TestClient(create_app(ApiSettings(auth_mode="on", serve_frontend=False, allow_key_writes=True),
                                 frontend_dist=None),
                      base_url="https://baihe.example.com", client=("203.0.113.9", 5000),
                      raise_server_exceptions=False)


def _signed_in(user):
    s = auth_service.create_session(user["id"], "pytest", "203.0.113.9")
    return {"Cookie": f"{api_auth.COOKIE_NAME}={s['session_token']}", api_auth.CSRF_HEADER: s["csrf_token"]}


def _member(*permissions, limit=None):
    user = auth_service.add_user("kid@example.com")
    for permission in permissions:
        auth_service.grant_permission(user["id"], permission)
    if limit is not None:
        auth_service.admin_set_paid_limit(user["id"], limit)
    return user


def _title(engine=NAME):
    did = db.create_drama(title_zh="D", source_language="zh", translation_engine=engine,
                          transcript_mode="whisper")
    db.save_lines(did, [core.Line(idx=0, start=0, end=1, zh="你好", en="")])
    return did


# --- the address -----------------------------------------------------------------

@pytest.mark.parametrize("typed, saved, free", [
    ("http://localhost:1234/v1", "http://localhost:1234/v1", True),
    ("http://192.168.1.20:8080/v1/", "http://192.168.1.20:8080/v1", True),
    ("http://100.101.102.103:8000/v1", "http://100.101.102.103:8000/v1", True),
    ("http://[::1]:8080/v1", "http://[::1]:8080/v1", True),
    ("https://llm.example.com/api/v1/chat/completions", "https://llm.example.com/api/v1", False),
    ("https://llm.example.com/v1/models", "https://llm.example.com/v1", False),
    # A name is public whatever it resolves to, so no DNS answer can turn a paid server free.
    ("http://my-nas.local:1234/v1", "http://my-nas.local:1234/v1", False),
])
def test_an_address_is_saved_clean_and_only_one_at_home_counts_as_free(env, typed, saved, free):
    out = settings_service.set_endpoint_url(URL_NAME, f"  {typed} ")
    assert out == {"name": URL_NAME, "url": saved, "configured": True, "key_removed": False}
    overview = settings_service.get_settings_overview()
    assert overview["endpoints"][URL_NAME] == saved and overview["openai_compatible_free"] is free


@pytest.mark.parametrize("address", [
    "ftp://192.168.1.20/v1", "file:///etc/passwd", "192.168.1.20:1234/v1", "http://", "",
    "http://me:hunter2@192.168.1.20/v1", "http://hunter2@192.168.1.20/v1",
    "http://192.168.1.20/v1?key=hunter2", "http://192.168.1.20/v1#hunter2",
    "http://192.168.1.20/v1\nBAIHE_CLAUDE_KEY=hunter2", "http://192.168.1.20\\@hunter2/",
    "http://169.254.169.254/latest", "http://0.0.0.0:1234/v1", "http://[fe80::1]:1234/v1", "http://224.0.0.1/v1",
    "http://127.0.0.1:8600/v1", "http://localhost:8600", "http://127.0.0.1:8756/v1"])
def test_an_unusable_address_is_refused_without_repeating_it(env, address):
    with pytest.raises(InvalidInputError) as err:
        settings_service.set_endpoint_url(URL_NAME, address)
    assert "hunter2" not in str(err.value)
    assert not env.exists() and compatible_server.saved_server() is None


def _free_and_at_home():
    overview = settings_service.get_settings_overview()
    return overview["openai_compatible_free"], overview["openai_compatible_at_home"]


def test_the_overview_says_neither_free_nor_paid_until_there_is_a_server(env):
    assert _free_and_at_home() == (None, False)


def test_an_ollama_model_that_runs_in_ollamas_cloud_is_not_free_on_a_home_server(env):
    _save("http://localhost:11434/v1", model="gpt-oss:120b-cloud")
    assert not engine_registry.is_free_engine(NAME) and _free_and_at_home() == (False, True)
    settings_service.set_settings({"openai_compatible_model": "qwen3:8b"})
    assert engine_registry.is_free_engine(NAME) and _free_and_at_home() == (True, True)
    settings_service.set_endpoint_url(URL_NAME, PUBLIC)
    assert _free_and_at_home() == (False, False)


def test_an_address_env_holds_badly_can_be_replaced_or_removed(env):
    for change in (lambda: settings_service.set_endpoint_url(URL_NAME, HOME),
                   lambda: settings_service.clear_endpoint_url(URL_NAME)):
        env.write_text(f"BAIHE_OPENAI_COMPATIBLE_URL=http://[::1:8080/v1\nBAIHE_OPENAI_COMPATIBLE_KEY={KEY}\n")
        assert compatible_server.saved_server() is None
        assert change()["key_removed"] is True      # it was typed for an address nobody can read
        assert KEY not in env.read_text()


# --- the key ---------------------------------------------------------------------

@pytest.mark.parametrize("moved_to, kept", [
    ("http://192.168.1.20:1234/other/v1", True),
    ("http://192.168.1.20:9999/v1", False),
    ("https://192.168.1.20:1234/v1", False),
    ("http://192.168.1.21:1234/v1", False),
])
def test_the_key_goes_when_the_address_becomes_another_server(env, moved_to, kept):
    _save()
    env.write_text(env.read_text() + "OTHER=1\n")
    assert settings_service.set_endpoint_url(URL_NAME, moved_to)["key_removed"] is not kept
    assert compatible_server.saved_server().key == (KEY if kept else "")
    assert (KEY in env.read_text()) is kept and "OTHER=1" in env.read_text()


def test_clearing_the_address_takes_the_key_with_it(env):
    _save()
    out = settings_service.clear_endpoint_url(URL_NAME)
    assert out == {"name": URL_NAME, "url": None, "configured": False, "key_removed": True}
    assert KEY not in env.read_text() and compatible_server.saved_server() is None


def test_a_key_from_the_pcs_environment_goes_only_to_an_address_from_there(env, monkeypatch):
    monkeypatch.setenv("BAIHE_OPENAI_COMPATIBLE_KEY", KEY)
    _save(PUBLIC, key=None)
    assert compatible_server.saved_server().headers == {} and settings_service.key_status()[NAME] is False
    assert KEY in diagnostics_gaps_service._bundle_secrets()     # unused, but still hidden in Send logs
    settings_service.clear_endpoint_url(URL_NAME)
    monkeypatch.setenv("BAIHE_OPENAI_COMPATIBLE_URL", HOME)
    server = compatible_server.saved_server()
    assert (server.address, server.key) == (HOME, KEY) and settings_service.key_status()[NAME] is True
    # A server saved in Settings takes over from both.
    assert settings_service.set_endpoint_url(URL_NAME, PUBLIC)["key_removed"] is True
    assert compatible_server.saved_server().headers == {}


def test_a_key_typed_for_an_address_from_the_pcs_environment_is_used_with_it(env, monkeypatch):
    monkeypatch.setenv("BAIHE_OPENAI_COMPATIBLE_URL", HOME)
    monkeypatch.setenv("BAIHE_OPENAI_COMPATIBLE_KEY", "an-older-key")
    assert settings_service.set_engine_key(NAME, KEY)["configured"] is True
    server = compatible_server.saved_server()
    assert (server.address, server.key) == (HOME, KEY)


def test_openais_own_key_is_never_used_for_another_server(env, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-real")
    settings_service.set_engine_key("openai", "sk-openai-saved")
    _save(key=None)
    assert compatible_server.saved_server().headers == {}


def test_nothing_the_api_returns_holds_the_key(env, requests_sent):
    _save()
    pc = _pc()
    for r in (pc.get(SETTINGS), pc.get("/api/translate/engines"), pc.get(f"{SETTINGS}/engine-routing"),
              pc.get(f"{SETTINGS}/schema"), pc.post(MODELS)):
        assert r.status_code == 200 and KEY not in r.text and "my+home" not in r.text
    env.write_text("BAIHE_OPENAI_COMPATIBLE_URL=http://me:hunter2@192.168.1.20/v1\n")
    body = pc.get(SETTINGS)
    assert body.json()["endpoints"][URL_NAME] is None and "hunter2" not in body.text


# --- the model -------------------------------------------------------------------

@pytest.mark.parametrize("model", ["/home/alex/x.gguf", "C:/models/x.gguf", "../x", "a//b", "a b", "a\nb",
                                   "<b>", "x" * 101])
def test_a_model_name_that_could_be_a_file_path_or_markup_is_refused(env, model):
    with pytest.raises(InvalidInputError):
        settings_service.set_settings({"openai_compatible_model": model})
    assert compatible_server.saved_model() is None


def test_the_engine_is_listed_with_the_saved_model_once_it_is_set_up(env):
    def listed():
        return next(e for e in translate_service.list_engines() if e["name"] == NAME)
    assert listed()["key_configured"] is False
    _save(key=None)
    assert listed()["key_configured"] is True and listed()["models"] == [MODEL]
    assert (listed()["free"], listed()["price_unknown"]) == (True, False)
    settings_service.set_endpoint_url(URL_NAME, PUBLIC)
    assert (listed()["free"], listed()["price_unknown"]) == (False, True)


@pytest.mark.parametrize("picked", [True, False])
def test_the_browser_extension_uses_the_model_in_settings_and_never_an_older_models_pages(env, picked):
    _save()
    if picked:
        assert extension_service.set_translation_settings(NAME, MODEL)["model"] == MODEL
    else:
        settings_service.set_settings({"default_engine": NAME})
    page_server.set_config_provider(extension_service.resolved_translation_config)
    before = page_server.get_translation_config()
    settings_service.set_settings({"openai_compatible_model": "another"})
    after = page_server.get_translation_config()
    # Remembered pages are found by these two.
    assert [(c["engine"], c["model"]) for c in (before, after)] == [(NAME, MODEL), (NAME, "another")]
    assert page_server._build_engine(after).model == "another"
    assert extension_service.get_translation_settings()["model"] == "another"


def test_a_saved_choice_keeps_no_copy_of_the_models_name(env, requests_sent):
    """The copy would be refused as soon as another model is saved in Settings."""
    _save()
    assert live_follow_service.clean_options({"engine": NAME, "model": MODEL})["model"] is None
    assert live_follow_service.clean_options({"engine": "claude", "model": "m"})["model"] == "m"
    assert translate_preset_service.save_translate_preset("Home", NAME, MODEL)["preset"]["engine_model"] is None
    did = _title()
    assert queue_translate_settings.check_translate_settings(
        db.get_drama(did), NAME, {"model": MODEL, "batch_size": 5}) == {"batch_size": 5}
    requests_sent[1].append(Reply(200, {"choices": [{"message": {"content": '{"1": "Hello"}'}}]}))
    run = translate_run_service.start_translate_run(did, model=MODEL)
    assert wait_for_job(run["job_id"], timeout=20)["status"] == "done"
    settings_service.set_settings({"openai_compatible_model": "another"})
    names = glossary_extract_service.start_lines_glossary_run(did)     # on the model of the title's last run
    assert wait_for_job(names["job_id"], timeout=20)["status"] == "done"


def test_a_model_promoted_in_a_check_counts_only_while_it_is_the_one_in_settings(env):
    _save()
    settings_service.set_settings({"default_engine": NAME})
    db.set_app_setting(model_reeval_service._PRODUCTION_KEY,
                       json.dumps({"translation": {"engine": NAME, "model": MODEL}}))
    assert model_reeval_service.get_production()["source"] == "promoted"
    settings_service.set_settings({"openai_compatible_model": "another"})
    now = model_reeval_service.get_production()
    assert (now["source"], now["engine"], now["model"]) == ("settings", NAME, "another")


# --- who may change it, from where -------------------------------------------------

@pytest.mark.parametrize("who", ["admin", "member"])
def test_nobody_away_from_the_pc_can_change_the_server_or_reach_it(env, requests_sent, who):
    _save()
    before = env.read_text()
    user = (auth_service.grant_admin_local("admin@example.com") if who == "admin"
            else _member("engines.paid"))
    away = _away()
    for path, body in ((f"{SETTINGS}/endpoints/{URL_NAME}", {"url": "http://192.168.1.1/admin", "confirm": True}),
                       (f"{SETTINGS}/endpoints/{URL_NAME}", {"url": PUBLIC, "confirm": True}),
                       (f"{SETTINGS}/endpoints/{URL_NAME}/clear", {"confirm": True}),
                       (f"{SETTINGS}/keys/{NAME}", {"value": "another-key", "confirm": True}),
                       (f"{SETTINGS}/keys/{NAME}/clear", {"confirm": True}),
                       (SETTINGS, {"openai_compatible_model": "another"}),
                       (f"{SETTINGS}/engine-routing/engines/{NAME}/test", {}),
                       (MODELS, {})):
        assert away.post(path, json=body, headers=_signed_in(user)).status_code == 403, path
    assert env.read_text() == before and compatible_server.saved_model() == MODEL
    assert requests_sent[0] == []


def test_the_pc_owner_sets_the_server_up_through_the_api(env):
    pc = _pc()
    r = pc.post(f"{SETTINGS}/endpoints/{URL_NAME}", json={"url": HOME, "confirm": True})
    assert r.json() == {"name": URL_NAME, "url": HOME, "configured": True, "key_removed": False}
    assert pc.post(f"{SETTINGS}/keys/{NAME}", json={"value": KEY, "confirm": True}).json()["configured"] is True
    assert pc.post(SETTINGS, json={"openai_compatible_model": MODEL}).status_code == 200
    assert pc.post(SETTINGS, json={"openai_compatible_model": "a b"}).status_code == 422
    r = pc.post(f"{SETTINGS}/endpoints/{URL_NAME}", json={"url": PUBLIC, "confirm": True})
    assert r.json()["key_removed"] is True


# --- the model list and the Test ---------------------------------------------------

def test_the_model_list_comes_from_the_saved_server_only(env, requests_sent):
    sent, answers = requests_sent
    pc = _pc()
    assert pc.post(MODELS).status_code == 422 and sent == []
    _save()
    # A client can't name an address: a body is not part of the route.
    r = pc.post(MODELS, json={"url": "http://192.168.1.1", "address": "http://192.168.1.1"})
    assert r.json() == {"models": ["a"], "hidden": 1} and sent == [("GET", f"{HOME}/models")]


@pytest.mark.parametrize("reply, says", [
    (Reply(401, {"error": {"message": f"wrong key {KEY}"}}), "Check its key"),
    (Reply(404, b"<html>not here</html>"), "Check its address"),
    (Reply(200, b"<html>a router page</html>"), "did not answer in OpenAI's format"),
    (Reply(200, {"data": "none"}), "did not answer in OpenAI's format"),
    (Reply(302, {}, {"Location": "http://192.168.1.1/"}), "answered with a redirect"),
])
def test_a_model_list_that_fails_says_why_without_the_address_or_key(env, requests_sent, reply, says):
    sent, answers = requests_sent
    _save()
    answers.append(reply)
    r = _pc().post(MODELS)
    assert r.status_code == 503 and says in r.json()["error"]["message"]
    assert KEY not in r.text and "192.168" not in r.text and len(sent) == 1


def test_the_test_button_sends_one_small_request_and_needs_a_server(env, requests_sent):
    sent, answers = requests_sent
    pc, path = _pc(), f"{SETTINGS}/engine-routing/engines/{NAME}/test"
    r = pc.post(path, json={})
    assert r.status_code == 503 and "Add its address and model" in r.json()["error"]["message"] and sent == []
    _save(key=None)
    answers.append(Reply(200, {"choices": [{"message": {"content": '{"1": "Hello"}'}}]}))
    assert pc.post(path, json={}).json()["status"] == "working"
    assert sent == [("POST", f"{HOME}/chat/completions")]
    # Another server, or another model, has not been tested.
    settings_service.set_settings({"openai_compatible_model": "another"})
    assert engine_routing_service.engine_status(NAME)["status"] == "untested"
    assert pc.post(path, json={}).json()["status"] == "working"
    settings_service.set_endpoint_url(URL_NAME, "http://192.168.1.21:1234/v1")
    assert engine_routing_service.engine_status(NAME)["status"] == "untested"


# --- free at home, paid at a public server ------------------------------------------

def test_a_home_server_is_open_to_every_account_and_outside_the_cap(env):
    _save()
    settings_service.set_settings({"monthly_cap_usd": 1})
    db.log_usage(None, "claude", "m", "translate", 1, 1, 5.0)     # the cap is used up
    member = _member()
    r = _away().post("/api/translate/estimate", headers=_signed_in(member),
                     json={**TEXT, "engine": NAME})
    assert r.status_code == 200
    assert (r.json()["estimated_usd"], r.json()["price_unknown"], r.json()["cap_applies"]) == (0, False, False)
    est = translate_run_service.estimate_translate_cost(_title())
    assert est["free"] is True and est["cap_applies"] is False and not est["monthly_refusal"]


def test_a_public_server_needs_the_paid_engine_permission(env):
    _save(PUBLIC)
    member, away = _member(), _away()
    ask = {**TEXT, "engine": NAME}
    r = away.post("/api/translate/estimate", headers=_signed_in(member), json=ask)
    assert r.status_code == 403
    auth_service.grant_permission(member["id"], "engines.paid")
    r = away.post("/api/translate/estimate", headers=_signed_in(member), json=ask)
    assert r.status_code == 200
    assert (r.json()["estimated_usd"], r.json()["price_unknown"], r.json()["cap_applies"]) == (None, True, True)


def test_a_member_with_a_monthly_limit_cannot_use_an_engine_that_limit_cannot_count(env, requests_sent):
    _save(PUBLIC)
    member, away = _member("engines.paid", limit=5), _away()
    settings_service.set_settings({"default_engine": NAME})
    r = away.post("/api/translate/estimate", headers=_signed_in(member), json={**TEXT, "engine": NAME})
    assert r.status_code == 403 and r.json()["error"]["message"] == paid_limits.PRICE_UNKNOWN_MESSAGE
    # Not naming one gives the engine every account may use, as for a member without the permission.
    r = away.post("/api/translate/estimate", headers=_signed_in(member), json=TEXT)
    assert r.status_code == 200 and r.json()["engine"] == "ollama"
    # Work that reaches the engine some other way is stopped where the engine is made.
    with db.spending_for(member["id"]), pytest.raises(UnsupportedOperationError) as err:
        engine_registry.get_engine(NAME)
    assert str(err.value) == paid_limits.PRICE_UNKNOWN_MESSAGE and requests_sent[0] == []
    settings_service.set_endpoint_url(URL_NAME, HOME)
    with db.spending_for(member["id"]):
        assert engine_registry.get_engine(NAME).model == MODEL


def test_a_member_is_stopped_when_the_server_becomes_a_paid_one_after_the_run_was_let_through(env):
    _save(HOME)
    member = _member()
    with db.spending_for(member["id"]):
        assert engine_registry.get_engine(NAME).model == MODEL
        settings_service.set_endpoint_url(URL_NAME, PUBLIC)
        with pytest.raises(ForbiddenError) as err:
            engine_registry.get_engine(NAME)
        assert str(err.value) == paid_limits.NOT_ALLOWED_MESSAGE
        auth_service.grant_permission(member["id"], "engines.paid")
        assert engine_registry.get_engine(NAME).model == MODEL
        auth_service.deactivate_user(member["id"])
        with pytest.raises(ForbiddenError):
            engine_registry.get_engine(NAME)


def test_a_run_on_a_public_server_stops_at_a_used_up_cap_and_shows_no_price(env, requests_sent):
    _save(PUBLIC)
    did = _title()
    settings_service.set_settings({"monthly_cap_usd": 1})
    est = translate_run_service.estimate_translate_cost(did)
    assert est["price_unknown"] is True and est["cap_applies"] is True and est["free"] is False
    assert est["estimated_usd"] is None and est["estimate_above_cap"] is False and not est["monthly_refusal"]
    db.log_usage(None, "claude", "m", "translate", 1, 1, 5.0)
    assert translate_run_service.estimate_translate_cost(did)["monthly_refusal"]
    with pytest.raises(UnsupportedOperationError):
        translate_run_service.start_translate_run(did)
    assert requests_sent[0] == []


def test_no_estimate_calls_a_public_server_free(env):
    _save(PUBLIC)
    did = _title()

    def compare_estimate():
        return compare_transcription_service.estimate_compare(
            did, {"kind": "range", "from_number": 1, "to_number": 1}, translate=True, engine=NAME)
    compare = compare_estimate()
    assert compare["price_unknown"] is True and compare["estimated_usd"] is None and compare["free"] is False
    assert "price not known" in engine_registry.engine_picker_label(NAME)
    settings_service.set_endpoint_url(URL_NAME, HOME)
    compare = compare_estimate()
    assert compare["price_unknown"] is False and compare["free"] is True
    assert engine_registry.engine_picker_label(NAME).startswith("Free")


def test_a_comic_run_never_picks_the_unpriced_engine_as_the_cheapest(env):
    engines = [{"name": NAME, "key_configured": True}, {"name": "claude", "key_configured": True}]
    assert scanlate_pages_service.default_engine(engines) == "claude"
    settings_service.set_settings({"default_engine": NAME})
    assert scanlate_pages_service.default_engine(engines) == NAME      # chosen by the owner


# --- work nobody is watching --------------------------------------------------------

def _unattended_starts(did):
    """Each way Baihe can start this title's or engine's paid work by itself: a callable that says
    whether it went ahead."""
    def refused(call, *errors):
        with contextlib.suppress(*errors):
            call()
            return False
        return True
    preset = db.save_preset("Quick", translation_engine=NAME,
                            options_json=json.dumps({"quick_source_language": "ja"}))
    return {
        "a batch or series": lambda: refused(
            lambda: paid_job_service.require_cap_for_unattended(NAME, False, None), UnsupportedOperationError),
        "the queue": lambda: refused(
            lambda: queue_service._check_translate_spend(did), UnsupportedOperationError),
        "a live follow": lambda: bool(live_follow_poller._gate_refusal(NAME, None)),
        "a quick video": lambda: refused(
            lambda: quick_video_service.start(None, "https://example.com/v", preset, False,
                                              holds_paid=True, at_pc=True), InvalidInputError),
        "names after an import": lambda: refused(
            lambda: page_run_service.start_step(None, db.get_drama(did), queue_service.NAMES,
                                                {"source": "novel", "engine": NAME}), UnsupportedOperationError),
        "translating after an import": lambda: refused(
            lambda: page_run_service.start_step(None, db.get_drama(did), queue_service.RUN_TRANSLATE,
                                                {"engine": NAME, "capped": True}), UnsupportedOperationError),
    }


@pytest.fixture
def no_real_starts(monkeypatch):
    """The downloads and runs those starts would begin."""
    from services import url_media_service
    monkeypatch.setattr(url_media_service, "check_link", lambda url: url)
    monkeypatch.setattr(url_media_service, "start_url_download", lambda drama_id, *a, **kw: {"job_id": "d"})
    started = []
    for service, name in ((glossary_extract_service, "start_novel_glossary_run"),
                          (glossary_extract_service, "start_lines_glossary_run"),
                          (translate_run_service, "start_translate_run")):
        monkeypatch.setattr(service, name, lambda did, engine_name=None, _name=name, **kw:
                            started.append((_name, engine_name)) or {"job_id": "j"})
    return started


def test_unattended_work_is_refused_on_a_public_server_even_with_a_cap(env, no_real_starts, requests_sent):
    did = _title()
    settings_service.set_settings({"monthly_cap_usd": 50, "default_engine": NAME})
    _save(PUBLIC)
    titles = len(db.list_dramas())
    starts = _unattended_starts(did)
    assert {name: refused() for name, refused in starts.items()} == dict.fromkeys(starts, True)
    assert len(db.list_dramas()) == titles and no_real_starts == []
    assert queue_night._paid_check() is None and requests_sent[0] == []


def test_unattended_work_says_so_when_the_server_was_removed(env, no_real_starts):
    # No server has no known price either, but a sentence about prices would send people the wrong way.
    did = _title()
    settings_service.set_settings({"monthly_cap_usd": 50, "default_engine": NAME})
    drama = db.get_drama(did)
    preset = db.save_preset("Quick", translation_engine=NAME,
                            options_json=json.dumps({"quick_source_language": "ja"}))
    for start in (
            lambda: paid_job_service.require_cap_for_unattended(NAME, False, None),
            lambda: queue_service._check_translate_spend(did),
            lambda: quick_video_service.start(None, "https://example.com/v", preset, False,
                                              holds_paid=True, at_pc=True),
            lambda: page_run_service.start_step(None, drama, queue_service.NAMES,
                                                {"source": "novel", "engine": NAME})):
        with pytest.raises(MissingKeyError, match="server is not set up"):
            start()
    assert live_follow_poller._gate_refusal(NAME, None) == "not started: that engine's server is not set up"
    assert no_real_starts == []


@pytest.mark.parametrize("address, reason, words", [
    (PUBLIC, "price_unknown", "its engine's price isn't known, so it must be started by hand"),
    (None, "no_server", "its engine's server isn't set up")])
def test_a_library_batch_leaves_such_titles_out_and_runs_the_others(env, monkeypatch, address, reason, words):
    settings_service.set_settings({"monthly_cap_usd": 50})
    if address:
        _save(address)
    ours, other = _title(), _title("claude")
    for did in (ours, other):
        db.update_drama(did, status="aligned")
    started = []
    monkeypatch.setattr(library_admin_service.job_launch, "start_job", lambda *a, **kw: started.append(a[3]) or True)
    assert library_admin_service.bulk_translate_engines([ours, other])["engines"] == ["claude"]
    result = library_admin_service.start_bulk_translate([ours, other])
    assert (result["queued"], result["skipped"]) == ([other], [{"drama_id": ours, "reason": reason}])
    with pytest.raises(InvalidInputError) as err:
        library_admin_service.start_bulk_translate([ours])
    assert str(err.value) == f"Nothing was started. Skipped: D ({words})." and started == [[other]]


def test_a_batch_already_running_leaves_a_title_out_once_its_server_is_a_public_one(env, monkeypatch, requests_sent):
    _save(HOME)
    did = _title()
    settings_service.set_settings({"monthly_cap_usd": 50})
    result = {}
    monkeypatch.setattr(workspace_job_service.background_jobs, "set_result", lambda job_id, r: result.update(r))
    settings_service.set_endpoint_url(URL_NAME, PUBLIC)
    workspace_job_service.run_bulk_series_translate_job("series", [did], {NAME: "set up"}, monthly_cap=50)
    assert result["skipped_cap"] == [did] and requests_sent[0] == []


def test_a_batch_already_running_follows_a_change_of_the_model(env, monkeypatch):
    _save(HOME)
    did, used = _title(), []
    monkeypatch.setattr(workspace_job_service, "_start_bulk_title",
                        lambda did, drama, rows, plan, *a: used.append(plan["engine"].model) and False)
    settled = workspace_job_service.bulk_title_model(db.get_drama(did), NAME)
    settings_service.set_settings({"openai_compatible_model": "another"})
    workspace_job_service.run_bulk_series_translate_job("series", [did], {NAME: "set up"}, models={(did, NAME): settled})
    assert used == ["another"]


def test_unattended_work_runs_on_a_home_server_without_a_cap(env, no_real_starts):
    did = _title()
    settings_service.set_settings({"monthly_cap_usd": 0, "default_engine": NAME})
    _save(HOME)
    starts = _unattended_starts(did)
    assert {name: refused() for name, refused in starts.items()} == dict.fromkeys(starts, False)


def test_a_run_a_person_starts_goes_ahead_on_a_public_server_as_on_any_paid_engine(env, no_real_starts):
    # Its steps go through the queue too, but someone chose the engine and pressed the button.
    _save(PUBLIC)
    settings_service.set_settings({"monthly_cap_usd": 0})
    drama = db.get_drama(_title())
    page_run_service.start_step(None, drama, queue_service.NAMES, {})
    page_run_service.start_step(None, drama, queue_service.RUN_TRANSLATE, {"engine": NAME})
    assert no_real_starts == [("start_lines_glossary_run", NAME), ("start_translate_run", NAME)]


# --- what is shown after a run --------------------------------------------------------

def test_spend_leaves_out_calls_with_no_known_price_and_says_how_many(env):
    did, member = _title(), _member("engines.paid")
    _save(PUBLIC)
    with db.spending_for(member["id"]):
        db.log_usage(did, NAME, MODEL, "translate", 100, 20, 0.0)
    db.log_usage(did, NAME, MODEL, "translate", 100, 20, 0.0)
    db.log_usage(did, "claude", "m", "translate", 1, 1, 0.5)
    settings_service.set_endpoint_url(URL_NAME, HOME)
    db.log_usage(did, NAME, MODEL, "translate", 100, 20, 0.0)     # at home it is free, which is a price

    assert db.get_month_spend() == 0.5
    month = settings_service.month_spend_status()
    assert (month["month_spend_usd"], month["month_unpriced_calls"]) == (0.5, 2)
    usage = library_service.get_library_dashboard()["usage"]
    assert (usage["estimated_cost_usd"], usage["call_count"], usage["unpriced_calls"]) == (0.5, 4, 2)
    title, = library_service.list_cost_by_drama()
    assert (title["estimated_cost_usd"], title["call_count"], title["unpriced_calls"]) == (0.5, 4, 2)
    row = next(u for u in auth_service.admin_list_users() if u["id"] == member["id"])
    assert (row["month_paid_spend_usd"], row["month_unpriced_calls"]) == (0.0, 1)
    history = spend_history_service.get_spend_history()
    assert (history["months"][0]["cost_usd"], history["months"][0]["unpriced_calls"]) == (0.5, 2)
    by_engine = {r["label"]: r for r in history["by_engine_model"]}
    assert sum(r["unpriced_calls"] for r in by_engine.values()) == 2
    assert [r["unpriced_calls"] for r in history["by_title"]] == [2]


def test_an_unknown_price_is_still_counted_while_the_database_is_busy(env, monkeypatch):
    _save(PUBLIC)
    def locked(rows):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(db.usage, "_save_rows", locked)
    db.log_usage(None, NAME, MODEL, "translate", 100, 20, 0.0)
    db.log_usage(None, "claude", "m", "translate", 1, 1, 0.5)
    assert db.get_month_spend() == 0.5 and db.get_month_unpriced_calls() == {None: 1}
    assert db.get_month_spend_by_user() == {}


def test_a_quick_reads_cost_is_not_known_once_one_of_its_calls_has_no_price(env):
    _save(PUBLIC)
    quick_read_runs.begin("run-aaaaaaaa", None, "https://site.example/a/ch-1", 1, extension_bridge_service.mark_cancelled)
    with paid_calls.metering(quick_read_runs.meter("run-aaaaaaaa")):
        for name in ("claude", NAME):
            engine = type("E", (), {"model": "claude-sonnet-4-5"})()
            paid_calls.usage_logger(None, name, engine, "extension_translate")(900, 400)
    quick_read_runs.page_finished("run-aaaaaaaa")
    run, = quick_read_runs.recent_runs({"is_local_owner": True})
    assert (run["paid_calls"], run["cost_usd"]) == (2, None)


def test_a_stronger_engine_suggestion_shows_no_price(env, monkeypatch, requests_sent):
    monkeypatch.setattr(http, "check_public", lambda url: "93.184.216.34")
    _save(PUBLIC)
    did = _title("claude")
    line, = db.load_line_objects(did)
    engine_routing_service.set_capability_engine("translation.high_quality", NAME)
    assert stronger_engine_service._estimate(NAME, "你好", 100) is None
    requests_sent[1].append(Reply(200, {"choices": [{"message": {"content": '{"1": "Hello"}'}}]}))
    tried = stronger_engine_service.try_line(did, line.id, NAME)
    assert (tried["text"], tried["cost_usd"]) == ("Hello", None)
    settings_service.set_endpoint_url(URL_NAME, HOME)
    assert stronger_engine_service._estimate(NAME, "你好", 100) == 0
    assert stronger_engine_service.try_line(did, line.id, NAME)["cost_usd"] == 0


def test_a_live_spend_limit_is_not_promised_for_an_engine_it_cannot_count(env):
    _save(PUBLIC)
    settings_service.set_settings({"monthly_cap_usd": 0})
    assert live_spend_service.session_budget(engine_registry.get_engine(NAME), NAME, 1.0) is None


# --- Benchmark Lab --------------------------------------------------------------------

@pytest.fixture
def lab_set(env):
    benchmark_lab_service.import_golden_set("g", "你好\tHello\n谢谢\tThanks\n", "tsv", "public")


def test_the_lab_offers_the_engine_and_says_its_price_is_not_known(lab_set):
    _save(PUBLIC)
    assert NAME in {e["name"] for e in benchmark_lab_service.get_options()["translation_engines"]}
    est = benchmark_lab_service.estimate("translation", [{"engine": NAME, "model": None}, {"engine": "fake", "model": None}],
                                         "public", "g")
    assert [c["price_unknown"] for c in est["configs"]] == [True, False] and est["price_unknown"] is True
    judged = benchmark_judge_service.estimate_with_judge(
        "translation", [{"engine": "fake", "model": None}], "public", "g", None, {"engine": NAME, "model": None})
    assert judged["judge"]["price_unknown"] is True and judged["price_unknown"] is True
    settings_service.set_endpoint_url(URL_NAME, HOME)
    est = benchmark_lab_service.estimate("translation", [{"engine": NAME, "model": None}], "public", "g")
    assert est["price_unknown"] is False and est["estimated_cost_usd"] == 0


@pytest.mark.parametrize("address, cost", [(PUBLIC, None), (HOME, 0)])
def test_a_lab_run_records_no_cost_for_an_unknown_price(lab_set, requests_sent, monkeypatch, address, cost):
    monkeypatch.setattr(http, "check_public", lambda url: "93.184.216.34")
    _save(address)
    requests_sent[1].append(Reply(200, {"choices": [{"message": {"content": '{"1": "Hello"}'}}],
                                        "usage": {"prompt_tokens": 9, "completion_tokens": 3}}))
    started = benchmark_lab_service.start_run("translation", [{"engine": NAME}], tier="public", set_name="g")
    assert wait_for_job(benchmark_lab_service.JOB_ID, timeout=20)["status"] == "done"
    assert db.get_benchmark_session(started["session_ids"][0])["total_cost_usd"] == cost


@pytest.mark.parametrize("address, cost", [(PUBLIC, None), (HOME, 0)])
def test_a_judges_cost_is_not_shown_as_nothing_when_its_price_is_not_known(lab_set, requests_sent, monkeypatch,
                                                                           address, cost):
    monkeypatch.setattr(http, "check_public", lambda url: "93.184.216.34")
    _save(address)
    scores = '{"1": {"accuracy": 1, "tone": 1, "naturalness": 1}}'
    requests_sent[1].append(Reply(200, {"choices": [{"message": {"content": scores}}]}))
    started = benchmark_judge_service.start_run("translation", [{"engine": "fake"}], tier="public", set_name="g",
                                                judge={"engine": NAME})
    assert wait_for_job(benchmark_lab_service.JOB_ID, timeout=20)["status"] == "done"
    run = benchmark_lab_service.get_run(started["session_ids"][0])["run"]
    judge = benchmark_judge_service.annotate_runs([run])[0]["judge"]
    assert (judge["scored"], judge["cost_usd"]) == (2, cost)


def test_a_settings_sweep_says_its_price_is_not_known(env):
    _save(PUBLIC)
    db.create_benchmark_clip_cases([
        {"label": f"{title}{i}", "stage": "translation", "content_type": "audio_drama", "source_language": "zh",
         "source_text": f"{title}{i}", "reference_text": f"EN {title}{i}", "tier": "application", "set_name": "s",
         "title": title, "scene_order": i, "tags": "[]"} for title in "ABCD" for i in range(1, 7)])
    est = benchmark_translate_sweep_service.estimate("s", "zh", NAME)
    assert (est["price_unknown"], est["cap_applies"], est["model"]) == (True, True, MODEL)
    settings_service.set_endpoint_url(URL_NAME, HOME)
    assert benchmark_translate_sweep_service.estimate("s", "zh", NAME)["price_unknown"] is False


def test_a_scheduled_model_check_never_starts_on_an_unknown_price(lab_set, monkeypatch):
    _save(PUBLIC)
    settings_service.set_settings({"default_engine": "fake", "monthly_cap_usd": 50})
    model_reeval_service.add_candidate(NAME)
    model_reeval_service.set_settings(True, 1, tier="public", set_name="g", max_cost_usd=5)
    monkeypatch.setattr(model_reeval_service, "is_due", lambda: True)
    monkeypatch.setattr(model_reeval_service, "run_now", lambda **kw: pytest.fail("started"))
    assert model_reeval_service.run_if_due() is False
    assert model_reeval_service.report()["error"] == paid_job_service.NO_PRICE_MESSAGE
