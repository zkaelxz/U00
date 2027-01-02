"""A Live cloud translate request that gets no answer in time is sent once more, never twice captioned."""
import pytest

from engine_backends import local, shared

def _plain() -> bool:
    """The session's own abort check: never trips."""
    return False


CLOUD = {"model": "gemma4:31b-cloud"}
LOCAL = {"model": "gemma4:12b"}


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch):
    monkeypatch.setattr(local, "_soft_limit_state", {"slow_in_a_row": 0, "paused_until": 0.0})
    token = local.soft_request_limit_var.set(0.05)
    yield
    local.soft_request_limit_var.reset(token)


def _fake(monkeypatch, first_stalls=True):
    """_ollama_chat_abortable stand-in: a request made under the limit's own check stalls until
    that check trips, like a stuck cloud call; one made under the session's check answers."""
    calls = []

    def fake(base_url, payload, check, cloud_key=None):
        calls.append(payload["model"])
        if first_stalls and check is not _plain:
            while not check():
                pass
            raise shared.TranslationCancelled("cancelled")
        return {"message": {"content": f"answer {len(calls)}"}}
    monkeypatch.setattr(local, "_ollama_chat_abortable", fake)
    monkeypatch.setattr(local, "_cloud_key_for", lambda model: None)
    return calls


def test_a_stalled_cloud_request_is_sent_once_more(monkeypatch):
    calls = _fake(monkeypatch)
    token = local.abort_check_var.set(_plain)
    try:
        assert local._ollama_chat("http://x", CLOUD)["message"]["content"] == "answer 2"
    finally:
        local.abort_check_var.reset(token)
    assert len(calls) == 2


def test_a_stop_is_not_mistaken_for_a_stall(monkeypatch):
    calls = _fake(monkeypatch)
    token = local.abort_check_var.set(lambda: True)
    try:
        with pytest.raises(shared.TranslationCancelled):
            local._ollama_chat("http://x", CLOUD)
    finally:
        local.abort_check_var.reset(token)
    assert len(calls) == 1


def test_a_request_answered_in_time_is_sent_once(monkeypatch):
    calls = _fake(monkeypatch, first_stalls=False)
    token = local.abort_check_var.set(_plain)
    try:
        local._ollama_chat("http://x", CLOUD)
    finally:
        local.abort_check_var.reset(token)
    assert len(calls) == 1


def test_a_local_model_is_never_limited(monkeypatch):
    # A local model may spend minutes loading; a second request would only load it twice.
    calls = []

    def fake(base_url, payload, check, cloud_key=None):
        calls.append(check)
        return {"message": {"content": "ok"}}
    monkeypatch.setattr(local, "_ollama_chat_abortable", fake)
    token = local.abort_check_var.set(_plain)
    try:
        local._ollama_chat("http://x", LOCAL)
    finally:
        local.abort_check_var.reset(token)
    assert len(calls) == 1 and calls[0]() is False


def test_three_stalls_in_a_row_pause_the_limit(monkeypatch, caplog):
    # A service that is slow for everyone gains nothing from a second request.
    calls = _fake(monkeypatch)
    caplog.set_level("INFO")
    token = local.abort_check_var.set(_plain)
    try:
        for _ in range(local.SOFT_LIMIT_GIVE_UP_AFTER):
            local._ollama_chat("http://x", CLOUD)
        assert local._soft_limit_state["paused_until"] > 0
        assert "not sending again for" in caplog.text
        before = len(calls)
        local._ollama_chat("http://x", CLOUD)
    finally:
        local.abort_check_var.reset(token)
    assert len(calls) == before + 1


def test_no_limit_set_leaves_the_request_alone(monkeypatch):
    calls = _fake(monkeypatch, first_stalls=False)
    local.soft_request_limit_var.set(None)
    token = local.abort_check_var.set(_plain)
    try:
        local._ollama_chat("http://x", CLOUD)
    finally:
        local.abort_check_var.reset(token)
    assert len(calls) == 1
