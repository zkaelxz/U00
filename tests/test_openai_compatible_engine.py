"""The OpenAI-compatible engine's requests: id-keyed matching, retries, where the key and the
text may go, and what an error may say. lib.http's one connection call and DNS are faked."""
import contextlib
import json
import socket
import time

import pytest
import requests

import core
import db
import env_reader
from engine_backends import compatible_server, engine_registry, fallback, openai_compat, pricing
from engine_backends import shared as engine_shared
from lib import http, url_guard
from lib.errors import InvalidInputError, MissingKeyError
from services import settings_service, translate_run_service
from tests.http_fakes import StreamedBody
from tests.job_helpers import wait_for_job

# No provider's key shape, with characters a server may escape when it repeats the key.
KEY = "my+home/key=77"
HOME = "http://192.168.1.20:1234/v1"
PUBLIC = "https://llm.example.com/v1"
MODEL = "qwen/qwen3-8b@4bit"
ZH_EN = {"source_language": "zh", "target_language": "en"}


class Reply(StreamedBody):
    def __init__(self, status=200, body=None, headers=None):
        self.status_code, self._body, self.headers = status, body, headers or {}

    def json(self):
        if isinstance(self._body, bytes):
            raise ValueError
        return self._body

    def _streamed_bytes(self):
        return self._body if isinstance(self._body, bytes) else json.dumps(self._body).encode()


def _refuses(refusal):
    return Reply(200, {"choices": [{"message": {"content": None, "refusal": refusal}, "finish_reason": "stop"}]})


def _says(content, finish="stop", **extra):
    return Reply(200, {"choices": [{"message": {"content": content}, "finish_reason": finish}],
                       "usage": {"prompt_tokens": 100, "completion_tokens": 20}, **extra})


@pytest.fixture
def server(isolated_db, tmp_path, monkeypatch):
    """A home server with a key and a model saved. Answers with `replies` in order, or with
    `answer(request body)` when set, and records every request in `calls`."""
    path = tmp_path / ".env"
    monkeypatch.setattr(env_reader, "default_env_path", lambda: str(path))
    for name in ("openai_compatible", "openai_compatible_url"):
        monkeypatch.delenv(settings_service.ENV_NAMES[name][0], raising=False)
    monkeypatch.setattr(engine_shared, "_cancellable_sleep", lambda s: None)

    class Server:
        calls, replies, answer = [], [], None

        def save(self, address=HOME, key=KEY, model=MODEL):
            settings_service.set_endpoint_url("openai_compatible_url", address)
            if key:
                settings_service.set_engine_key("openai_compatible", key)
            settings_service.set_settings({"openai_compatible_model": model})

        def connect(self, url, ip, headers, timeout=None, method="GET", **kw):
            self.calls.append({"url": url, "ip": ip, "headers": headers or {}, "timeout": timeout,
                               "method": method, **kw})
            reply = self.answer(kw["json"]) if self.answer else self.replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply

    fake = Server()
    fake.calls, fake.replies = [], []
    monkeypatch.setattr(http, "pinned_get", fake.connect)
    fake.save()
    return fake


@pytest.fixture
def dns(monkeypatch):
    """What each name resolves to; anything else has no address."""
    names = {}

    def lookup(host, port, *a, **kw):
        if host not in names:
            raise socket.gaierror
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (names[host], port))]
    monkeypatch.setattr(url_guard.socket, "getaddrinfo", lookup)
    return names


def _engine():
    return engine_registry.get_engine("openai_compatible", "unused", None)


# --- requests --------------------------------------------------------------------

def test_out_of_order_replies_land_on_their_own_lines_and_a_missing_one_is_asked_again(server):
    server.replies += [_says('{"3": "three", "1": "one", "99": "stray"}'), _says('{"2": "two"}')]
    assert _engine().translate_batch(["一", "二", "三"], ZH_EN) == ["one", "two", "three"]
    assert len(server.calls) == 2
    asked_again = server.calls[1]["json"]["messages"][-1]["content"]
    assert "二" in asked_again and "三" not in asked_again


def test_the_key_is_sent_only_in_the_authorization_header(server):
    server.replies.append(_says('{"1": "Hello"}'))
    assert _engine().translate_batch(["你好"], ZH_EN) == ["Hello"]
    call, = server.calls
    assert call["headers"] == {"Authorization": f"Bearer {KEY}"}
    assert call["url"] == f"{HOME}/chat/completions" and call["method"] == "POST"
    assert KEY not in json.dumps(call["json"]) and not call.get("params")
    assert call["json"]["model"] == MODEL
    assert all(t > 0 for t in call["timeout"])


def test_a_server_without_a_key_gets_no_authorization_header(server):
    settings_service.clear_engine_key("openai_compatible")
    server.replies.append(_says('{"1": "Hello"}'))
    assert _engine().translate_batch(["你好"], ZH_EN) == ["Hello"]
    assert server.calls[0]["headers"] == {}


def test_a_busy_server_is_asked_again_after_a_wait(server):
    server.replies += [Reply(429, {"error": {"message": "slow down"}}), _says("fine")]
    engine = _engine()
    assert engine_shared.call_with_backoff(
        lambda: engine.chat([{"role": "user", "content": "x"}])) == "fine"
    assert len(server.calls) == 2


@pytest.mark.parametrize("body", [
    {"error": {"message": "no such model"}}, {"error": "no such model"}, {"message": "no such model"},
    {"detail": "no such model"}, [{"error": {"message": "no such model"}}]])
def test_an_error_is_quoted_whichever_way_the_server_wraps_it(server, body):
    server.replies.append(Reply(400, body))
    with pytest.raises(requests.HTTPError, match="returned HTTP 400: no such model"):
        _engine().chat([])


def test_an_error_reported_inside_a_200_reply_is_an_error(server):
    server.replies += [Reply(200, {"error": {"code": 429, "message": "upstream busy"}}),
                       Reply(200, {"error": "boom"})]
    with pytest.raises(requests.HTTPError, match="HTTP 429: upstream busy") as busy:
        _engine().chat([])
    assert fallback.is_transient_fallback_error(busy.value)
    with pytest.raises(requests.HTTPError, match="boom"):
        _engine().chat([])


@pytest.mark.parametrize("thoughts, answer", [
    ("<think>%s</think>", "%s"),
    ("%s</think>", "%s"),       # the server's chat template put the opening tag in the prompt
    ("so </think>, no: %s</think>", "%s"),
    ([{"type": "thinking", "text": "%s"}], [{"type": "text", "text": "%s"}]),
])
def test_a_reasoning_models_thoughts_are_not_taken_for_the_answer(server, thoughts, answer):
    def filled(part, text):
        return part % text if isinstance(part, str) else [{**p, "text": p["text"] % text} for p in part]
    # A reply that ends with its thoughts has no answer, so the line is asked for again.
    thought = filled(thoughts, '{"1": "a thought"}')
    server.replies += [_says(thought), _says(thought + filled(answer, '{"1": "Hello"}'))]
    assert _engine().translate_batch(["你好"], ZH_EN) == ["Hello"] and len(server.calls) == 2
    # Plain text, as for a summary, is shown as it comes.
    server.replies.append(_says(filled(thoughts, "a thought") + filled(answer, "\n\nHello")))
    assert _engine().chat([]) == "Hello"


def test_thoughts_that_were_cut_off_are_no_answer_and_a_repeated_tag_does_not_hold_the_app_up(server):
    server.replies += [_says("<think>It says", finish="length"), _says("<think>" * 16_000)]
    assert _engine().chat([]) == ""
    began = time.monotonic()
    assert _engine().chat([]) == "" and time.monotonic() - began < 2


@pytest.mark.parametrize("body", [b"<html>hi</html>", {"models": []}, ["x"], {"choices": "none"}])
def test_a_reply_in_another_format_says_to_check_the_address(server, body):
    server.replies.append(Reply(200, body))
    with pytest.raises(http.FetchError) as err:
        _engine().chat([])
    assert str(err.value) == compatible_server.NOT_COMPATIBLE


@pytest.mark.parametrize("address, cost", [(HOME, 0.0), (PUBLIC, None)])
def test_a_run_flags_a_line_that_stays_untranslated_and_logs_its_tokens_at_no_price(server, dns, address, cost):
    dns["llm.example.com"] = "93.184.216.34"
    server.save(address)
    did = db.create_drama(title_zh="D", source_language="zh")
    db.save_lines(did, [core.Line(idx=i, start=i, end=i + 1, zh=zh, en="")
                        for i, zh in enumerate(("他昨天没有来学校", "你好"))])
    # The first line always comes back in Chinese, which must not be saved as its English.
    server.answer = lambda body: _says('{"2": "Hello", "1": "他昨天没有来学校"}')
    settings_service.set_settings({"translate_alignment_check": False, "episode_brief": False})
    job = translate_run_service.start_translate_run(did, engine_name="openai_compatible")
    assert wait_for_job(job["job_id"], timeout=20)["status"] == "done"
    kept_chinese, hello = db.load_lines(did)
    assert hello["en"] == "Hello" and not hello["flag"]
    assert not kept_chinese["en"] and kept_chinese["flag"]
    with contextlib.closing(db.get_conn()) as conn:
        rows = conn.execute("SELECT engine, model, input_tokens, estimated_cost_usd FROM usage_log").fetchall()
    assert {(r[0], r[1], r[3]) for r in rows} == {("openai_compatible", MODEL, cost)}
    assert sum(r[2] for r in rows) == 100 * len(server.calls)


# --- what an error may say -------------------------------------------------------

@pytest.mark.parametrize("spelled", [
    KEY, KEY.replace("/", "\\/"), KEY.replace("+", "\\u002B"), KEY.replace("/", "%2F").replace("+", "%2b"),
])
def test_an_error_that_repeats_the_key_never_shows_it(server, spelled):
    server.replies.append(Reply(401, f'{{"error": {{"message": "bad key {spelled} used"}}}}'.encode()))
    with pytest.raises(requests.HTTPError) as err:
        _engine().chat([])
    assert str(err.value) == ("The OpenAI-compatible server returned HTTP 401: bad key [REDACTED] used. "
                              "Check its key in Settings.")
    for secret in (KEY, spelled, "home"):
        assert secret not in err.value.response.text and secret not in repr(err.value)


def test_an_error_names_no_address_and_no_file_of_the_server(server):
    server.replies.append(Reply(404, {"error": f"model '/home/alex/models/x.gguf' not found at {HOME}/x"}))
    with pytest.raises(requests.HTTPError) as err:
        _engine().chat([])
    assert "192.168" not in str(err.value) and "alex" not in str(err.value)
    assert "returned HTTP 404" in str(err.value) and "its model in Settings" in str(err.value)


@pytest.mark.parametrize("said, kept", [
    ("Cannot connect to host nas:8000 [Connect call failed ('192.168.1.20', 8000)]",
     "Cannot connect to host [address] [Connect call failed ('[address]', 8000)]"),
    ("HTTPConnectionPool(host='nas.lan', port=8000) failed", "HTTPConnectionPool(host=[address], port=8000) failed"),
    ("dial tcp 10.0.0.7:11434 refused, dial tcp [fe80::1] refused, ::ffff:10.0.0.7 refused",
     "dial tcp [address] refused, dial tcp [[address]] refused, [address] refused"),
    # What only looks like an address stays, or the message would lose its point.
    ("model 'qwen2.5:14b' needs 8192 tokens, asked at 12:30:45 for 9001 (std::bad_alloc)",
     "model 'qwen2.5:14b' needs 8192 tokens, asked at 12:30:45 for 9001 (std::bad_alloc)"),
])
def test_an_error_names_no_other_machine_of_the_home_network(server, said, kept):
    server.replies.append(Reply(500, {"error": {"message": said}}))
    with pytest.raises(requests.HTTPError) as err:
        _engine().chat([])
    assert str(err.value) == f"The OpenAI-compatible server returned HTTP 500: {kept}"


@pytest.mark.parametrize("refusal, kept", [
    (f"Not this one. {KEY} asked {HOME}/x about /home/alex/x.gguf", "Not this one. [REDACTED] asked [url] about [path]"),
    ({"why": KEY}, "{'why': '[REDACTED]'}"),
    ("  \n", "refused"),
    ("no" * 5000, "no" * 150),
])
def test_a_refusal_is_kept_with_its_line_as_short_and_clean_as_an_error(server, refusal, kept):
    did = db.create_drama(title_zh="D", source_language="zh")
    db.save_lines(did, [core.Line(idx=0, start=0, end=1, zh="你好", en="")])
    server.answer = lambda body: _refuses(refusal)
    settings_service.set_settings({"translate_alignment_check": False, "episode_brief": False})
    job = translate_run_service.start_translate_run(did, engine_name="openai_compatible")
    result = wait_for_job(job["job_id"], timeout=20)
    line, = db.load_lines(did)
    assert (line["en"], line["flag"], line["flag_note"]) == ("", "content_blocked", f"openai_compatible: {kept}")
    assert KEY not in json.dumps(result, default=str)


def test_a_server_that_does_not_answer_is_reported_without_its_address(server):
    server.replies.append(requests.ConnectionError(f"{HOME} refused {KEY}"))
    with pytest.raises(http.FetchError) as err:
        _engine().chat([])
    assert str(err.value) == compatible_server.UNREACHABLE
    assert fallback.is_transient_fallback_error(err.value)


# --- where a request may go ------------------------------------------------------

def test_a_home_server_is_reached_directly_without_a_proxy(server):
    server.replies.append(_says("hi"))
    _engine().chat([])
    assert server.calls[0]["ip"] is None and server.calls[0]["trust_env"] is False


def test_a_public_server_is_connected_to_at_the_address_that_was_checked(server, dns):
    dns["llm.example.com"] = "93.184.216.34"
    server.save(PUBLIC)
    server.replies.append(_says("hi"))
    _engine().chat([])
    assert server.calls[0]["ip"] == "93.184.216.34" and server.calls[0]["trust_env"] is False
    assert server.calls[0]["url"] == f"{PUBLIC}/chat/completions"


@pytest.mark.parametrize("leads_to", ["127.0.0.1", "192.168.1.1", "169.254.169.254"])
def test_a_name_that_comes_to_lead_home_is_refused_before_anything_is_sent(server, dns, leads_to):
    dns["llm.example.com"] = "93.184.216.34"
    server.save(PUBLIC)
    engine = _engine()
    dns["llm.example.com"] = leads_to
    with pytest.raises(InvalidInputError) as err:
        engine.chat([])
    assert str(err.value) == compatible_server.LEADS_HOME and server.calls == []


def test_a_redirect_is_not_followed(server):
    server.replies.append(Reply(302, {}, {"Location": "http://169.254.169.254/latest"}))
    with pytest.raises(engine_shared.ProviderRedirected) as err:
        _engine().chat([])
    assert str(err.value) == compatible_server.REDIRECTED and len(server.calls) == 1


def test_a_hand_edited_address_with_a_sign_in_is_not_used(server, tmp_path):
    (tmp_path / ".env").write_text("BAIHE_OPENAI_COMPATIBLE_URL=http://me:hunter2@192.168.1.20/v1\n")
    with pytest.raises(MissingKeyError) as err:
        _engine()
    assert "hunter2" not in str(err.value) and server.calls == []


# --- which model -----------------------------------------------------------------

def test_only_the_model_saved_in_settings_runs(server):
    assert engine_registry.get_engine("openai_compatible", None, MODEL).model == MODEL
    with pytest.raises(InvalidInputError) as err:
        engine_registry.get_engine("openai_compatible", None, "a-dearer-model")
    assert str(err.value) == openai_compat.MODEL_NOT_OFFERED


@pytest.mark.parametrize("missing", ["address", "model"])
def test_without_an_address_or_a_model_the_engine_says_what_to_add(server, missing):
    if missing == "address":
        settings_service.clear_endpoint_url("openai_compatible_url")
    else:
        settings_service.set_settings({"openai_compatible_model": ""})
    with pytest.raises(MissingKeyError, match="Add its address and model in Settings"):
        _engine()


def test_a_name_openai_also_uses_gets_none_of_openais_prices(server):
    priced = next(iter(pricing.OPENAI_MODELS))
    server.save(model=priced)
    assert pricing.estimate_cost(priced, 1000, 1000) > 0
    assert pricing.estimate_cost_for_engine(_engine(), 1000, 1000) == 0


# --- the model list --------------------------------------------------------------

def test_the_model_list_keeps_usable_names_and_counts_the_others(server):
    server.replies.append(Reply(200, {"data": [
        {"id": "a"}, {"id": "b/c:free"}, {"id": "a"}, {"id": "/home/alex/x.gguf"}, {"id": "C:/m/x.gguf"},
        {"id": "x" * 200}, {"id": 5}, "odd"]}))
    assert compatible_server.list_models(compatible_server.saved_server()) == (["a", "b/c:free"], 3)
    call, = server.calls
    assert (call["method"], call["url"]) == ("GET", f"{HOME}/models")
    assert call["headers"] == {"Authorization": f"Bearer {KEY}"} and call["timeout"] > 0
