"""Live capture routes (API batch 1, spec L-1). The capture job itself is
faked: no ffmpeg, yt-dlp, Whisper, DNS or engine call."""
import os
import socket
import time

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

import background_jobs
from engine_backends import local as engine_local
from jobs import job_launch
import db
from live import live_translate
from api import auth as api_auth
from api.api_config import ApiSettings
from api.server import create_app
from services import auth_service, live_service, translate_service

PUBLIC = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
URL = "https://www.youtube.com/watch?v=abc"
OTHER_URL = "https://www.youtube.com/watch?v=other"
THIRD_URL = "https://www.youtube.com/watch?v=third"
SECRET = "sk-ant-" + "a" * 40


def _wait(cond, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


@pytest.fixture
def fake_live(monkeypatch, isolated_db):
    background_jobs.clear_all_jobs()
    live_service._sessions.clear()
    monkeypatch.setattr(job_launch, "get_gpu_limit_enabled", lambda: False)
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: PUBLIC)
    monkeypatch.setattr(translate_service, "resolve_api_key", lambda name: SECRET)
    # A start with no engine named asks whether Ollama answers; the probe would connect to the faked address.
    monkeypatch.setattr(engine_local, "check_ollama_reachable", lambda url: False)
    seen = {}

    def fake_run(job_id, url, out_dir, segment_seconds, source_language, whisper_size, engine,
                 **kw):
        seen.update(url=url, out_dir=out_dir, kw=kw)
        background_jobs.set_result(job_id, [
            {"start": 0, "end": 2, "text": "你好", "translated": "Hello"},
            {"start": 2, "end": 4, "text": "再见",
             "translated": f"[translation failed: /home/me/x key {SECRET}]"}])
        background_jobs.update_progress(job_id, 0.5, f"Capturing into {out_dir}")
        # Runs until stopped, like the real capture. A short cutoff here let
        # the session end on its own while a test was still relying on it
        # being active (the 409 check in test_auth_on_permissions comes after
        # a cold Claude-engine build, over 1 s even on an idle machine), so
        # the one-session guard let a second start through. The teardown
        # below always cancels; the job-gone check covers a cleared record.
        _wait(lambda: background_jobs.is_cancel_requested(job_id)
              or background_jobs.get_status(job_id) is None, timeout=60.0)
    monkeypatch.setattr(live_translate, "run_live_job", fake_run)
    yield seen
    for sid in list(live_service._sessions):
        live_translate.bump_generation(sid)
        background_jobs.request_cancel(sid)
    _wait(lambda: not any(background_jobs.is_running(s) for s in live_service._sessions))
    background_jobs.clear_all_jobs()
    live_service._sessions.clear()


@pytest.fixture
def client(fake_live):
    return TestClient(create_app(ApiSettings()), raise_server_exceptions=False,
                      headers={"X-Baihe-Local": "1"})  # as the React client sends


def _no_leak(r, extra=()):
    for bad in (SECRET, "/home/me", db.LIBRARY_DIR, "baihe_live_", *extra):
        assert bad not in r.text, bad


def test_start_poll_stop_flow(client, fake_live):
    r = client.post("/api/live/sessions", json={"url": URL, "engine": "fake",
                                                "max_minutes": 5, "use_gpu": True})
    assert r.status_code == 200, r.text
    sid = r.json()["session_id"]
    # the job thread may not have reached the fake runner yet
    assert _wait(lambda: "kw" in fake_live)
    assert fake_live["kw"]["use_gpu"] is True and fake_live["kw"]["max_seconds"] == 300
    assert _wait(lambda: client.get(f"/api/live/sessions/{sid}").json()["next_index"] == 2)
    g = client.get(f"/api/live/sessions/{sid}")
    b = g.json()
    assert b["status"] == "running" and [c["translated"] for c in b["cues"]][0] == "Hello"
    assert "<path>" in b["message"]
    _no_leak(g, (fake_live["out_dir"],))
    after = client.get(f"/api/live/sessions/{sid}", params={"after": 1}).json()
    assert len(after["cues"]) == 1 and after["next_index"] == 2
    lst = client.get("/api/live/sessions")
    assert lst.status_code == 200 and lst.json()[0]["session_id"] == sid
    assert lst.json()[0]["cue_count"] == 2
    s = client.post(f"/api/live/sessions/{sid}/stop")
    assert s.status_code == 200 and s.json() == {"session_id": sid, "stopping": True,
                                                 "finishing": False}
    assert _wait(lambda: client.get(f"/api/live/sessions/{sid}").json()["status"] == "cancelled")
    assert client.post(f"/api/live/sessions/{sid}/stop").status_code == 200  # idempotent


def test_every_picker_whisper_size_passes_the_start_schema():
    import whisper_models
    from api.schemas import LiveSessionStart
    for size in whisper_models.LIVE_WHISPER_SIZES:
        assert LiveSessionStart(url=URL, whisper_size=size).whisper_size == size


def test_the_delayed_player_option_reaches_the_job_and_the_status_at_the_pc(client, fake_live):
    started = client.post("/api/live/sessions", json={"url": URL, "engine": "fake", "delayed_player": True})
    assert started.status_code == 200, started.text
    sid = started.json()["session_id"]
    assert _wait(lambda: "kw" in fake_live)
    assert fake_live["kw"]["delayed_player"] == 480  # the picture height; 0 when the option is off
    assert client.get(f"/api/live/sessions/{sid}").json()["delayed_player"] is True
    client.post(f"/api/live/sessions/{sid}/stop")


def test_player_files_are_served_by_name_only(client, fake_live):
    sid = client.post("/api/live/sessions", json={"url": URL, "engine": "fake"}).json()["session_id"]
    folder = os.path.join(live_service._sessions[sid]["dir"], "player")
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "video.m3u8"), "w") as fh:
        fh.write("#EXTM3U\n")
    ok = client.get(f"/api/live/player/{sid}/video.m3u8")
    assert ok.status_code == 200 and ok.headers["content-type"].startswith("application/vnd.apple.mpegurl")
    assert ok.headers["cache-control"] == "no-store"
    assert client.get(f"/api/live/player/{sid}/audio.m3u8").status_code == 404
    assert client.get(f"/api/live/player/{sid}/chunk_00000.wav").status_code == 422
    assert client.get(f"/api/live/player/live_{'0' * 32}/video.m3u8").status_code == 404
    client.post(f"/api/live/sessions/{sid}/stop")


def test_a_player_segment_another_program_holds_open_is_a_503_not_a_500(client, fake_live, monkeypatch):
    import builtins
    import errno
    sid = client.post("/api/live/sessions", json={"url": URL, "engine": "fake"}).json()["session_id"]
    folder = os.path.join(live_service._sessions[sid]["dir"], "player")
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "video.m3u8"), "w") as fh:
        fh.write("#EXTM3U\n")
    real_open = builtins.open

    def locked(path, *a, **k):
        if str(path).endswith("video.m3u8"):
            exc = PermissionError(errno.EACCES, "The process cannot access the file")
            exc.winerror = 32
            raise exc
        return real_open(path, *a, **k)
    monkeypatch.setattr(builtins, "open", locked)
    r = client.get(f"/api/live/player/{sid}/video.m3u8")
    assert r.status_code == 503 and r.json()["error"]["code"] == "file_in_use"
    monkeypatch.setattr(builtins, "open", real_open)
    client.post(f"/api/live/sessions/{sid}/stop")


def test_404_and_422(client):
    unknown = "live_" + "0" * 32
    assert client.get(f"/api/live/sessions/{unknown}").status_code == 404
    assert client.post(f"/api/live/sessions/{unknown}/stop").status_code == 404
    assert client.post(f"/api/live/sessions/{unknown}/extend").status_code == 404
    assert client.get("/api/live/sessions/not-a-session").status_code == 422
    assert client.post("/api/live/sessions/x/stop").status_code == 422
    for body in ({"url": "file:///etc/passwd", "engine": "fake"},
                 {"url": URL, "engine": "fake", "source_language": "fr"},
                 {"url": URL, "engine": "fake", "whisper_size": "huge"},
                 {"url": URL, "engine": "nope"},
                 {"url": URL, "cookies": "x"},
                 {"url": URL, "use_gpu": "yes"},
                 {}):
        r = client.post("/api/live/sessions", json=body)
        assert r.status_code == 422, body
    assert client.get(f"/api/live/sessions/{unknown}", params={"after": -1}).status_code == 422


def test_private_host_422_and_no_key_503(client, monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.2", 443))])
    assert client.post("/api/live/sessions",
                       json={"url": "http://router.local/", "engine": "fake"}
                       ).status_code == 422
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: PUBLIC)
    monkeypatch.setattr(translate_service, "resolve_api_key", lambda name: None)
    r = client.post("/api/live/sessions", json={"url": URL, "engine": "claude"})
    assert r.status_code == 503 and r.json()["error"]["code"] == "dependency_unavailable"
    _no_leak(r)


def _on_client():
    return TestClient(create_app(ApiSettings(auth_mode="on")),
                      base_url="https://baihe.example.com", raise_server_exceptions=False)


def _headers(*perms, email="kid@example.com", revoke=()):
    u = auth_service.add_user(email)
    for p in perms:
        auth_service.grant_permission(u["id"], p)
    for p in revoke:
        auth_service.revoke_permission(u["id"], p)
    s = auth_service.create_session(u["id"])
    return {"Cookie": f"{api_auth.COOKIE_NAME}={s['session_token']}",
            api_auth.CSRF_HEADER: s["csrf_token"]}


def test_the_delayed_player_from_away_needs_its_right(fake_live, monkeypatch):
    from services import model_readiness_service
    monkeypatch.setattr(model_readiness_service, "whisper_ready", lambda *a: True)
    c = _on_client()
    body = {"url": URL, "engine": "fake", "delayed_player": True}
    importer = _headers("media.import_url", email="imp@example.com", revoke=("live.delayed_player",))
    refused = c.post("/api/live/sessions", json=body, headers=importer)
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "forbidden"
    assert c.get("/api/live/sessions", headers=importer).json() == []
    # An ordinary session does not report a player.
    plain = c.post("/api/live/sessions", json={"url": URL, "engine": "fake"}, headers=importer)
    assert plain.status_code == 200
    assert c.get(f"/api/live/sessions/{plain.json()['session_id']}", headers=importer).json()["delayed_player"] is False
    c.post(f"/api/live/sessions/{plain.json()['session_id']}/stop", headers=importer)
    allowed = _headers("media.import_url", email="own@example.com")   # the right is a household default
    ok = c.post("/api/live/sessions", json=body, headers=allowed)
    assert ok.status_code == 200
    assert c.get(f"/api/live/sessions/{ok.json()['session_id']}", headers=allowed).json()["delayed_player"] is True
    c.post(f"/api/live/sessions/{ok.json()['session_id']}/stop", headers=allowed)


def test_auth_on_permissions(fake_live, monkeypatch):
    from services import model_readiness_service
    # On disk, so the remote run is refused only by the rule under test.
    monkeypatch.setattr(model_readiness_service, "whisper_ready", lambda *a: True)
    c = _on_client()
    free = {"url": URL, "engine": "fake"}
    paid = {"url": URL, "engine": "claude"}
    assert c.post("/api/live/sessions", json=free).status_code == 401
    household = _headers()
    assert c.post("/api/live/sessions", json=free, headers=household).status_code == 403
    importer = _headers("media.import_url", email="imp@example.com")
    assert c.post("/api/live/sessions", json=paid, headers=importer).status_code == 403
    r = c.post("/api/live/sessions", json=free, headers=importer)
    assert r.status_code == 200
    sid = r.json()["session_id"]
    # An omitted engine runs the free Ollama default, so no engines.paid is
    # needed. A second stream may run beside the first; the third is the 409, not a 403.
    assert c.post("/api/live/sessions", json={**free, "url": OTHER_URL}, headers=importer).status_code == 200
    assert c.post("/api/live/sessions", json={"url": THIRD_URL}, headers=importer).status_code == 409
    spender = _headers("media.import_url", "engines.paid", email="pay@example.com")
    # past the permission checks; refused only because two sessions are running
    assert c.post("/api/live/sessions", json={**paid, "url": THIRD_URL}, headers=spender).status_code == 409
    # reads: library.read; stop: jobs.cancel (both household defaults).
    # Auth B2: a session is its starter's; another user gets a 404.
    assert c.get(f"/api/live/sessions/{sid}", headers=importer).status_code == 200
    assert c.get(f"/api/live/sessions/{sid}", headers=household).status_code == 404
    assert c.get("/api/live/sessions", headers=household).json() == []
    reader_only = _headers(email="ro@example.com", revoke=("jobs.cancel",))
    assert c.post(f"/api/live/sessions/{sid}/stop", headers=reader_only).status_code == 403
    no_read = _headers(email="nr@example.com", revoke=("library.read",))
    assert c.get(f"/api/live/sessions/{sid}", headers=no_read).status_code == 403
    assert c.post(f"/api/live/sessions/{sid}/stop", headers=household).status_code == 404
    assert c.post(f"/api/live/sessions/{sid}/stop", headers=importer).status_code == 200


def test_extend_is_404_unseen_403_not_the_starter_409_finishing(fake_live, monkeypatch):
    # The fake capture has no time limit of its own, so the limit is faked here.
    monkeypatch.setattr(live_translate, "extend_time_limit", lambda job_id, seconds, longest: 3000.0)
    from services import model_readiness_service
    monkeypatch.setattr(model_readiness_service, "whisper_ready", lambda *a: True)
    c = _on_client()
    starter = _headers("media.import_url", email="imp@example.com")
    sid = c.post("/api/live/sessions", json={"url": URL, "engine": "fake"}, headers=starter).json()["session_id"]
    assert _wait(lambda: background_jobs.is_running(sid))
    stranger = _headers("media.import_url", email="other@example.com")
    assert c.post(f"/api/live/sessions/{sid}/extend", headers=stranger).status_code == 404
    viewer = auth_service.add_user("viewer@example.com")
    auth_service.grant_permission(viewer["id"], "media.import_url")
    live_service._sessions[sid]["viewers"].add(viewer["id"])
    s = auth_service.create_session(viewer["id"])
    as_viewer = {"Cookie": f"{api_auth.COOKIE_NAME}={s['session_token']}",
                 api_auth.CSRF_HEADER: s["csrf_token"]}
    assert c.post(f"/api/live/sessions/{sid}/extend", headers=as_viewer).status_code == 403
    r = c.post(f"/api/live/sessions/{sid}/extend", headers=starter)
    assert r.status_code == 200 and r.json()["time_left_seconds"] == 3000
    live_translate.mark_finishing(sid)
    r = c.post(f"/api/live/sessions/{sid}/extend", headers=starter)
    assert r.status_code == 409 and "already finishing" in r.text


def test_two_sessions_at_a_time(client, fake_live):
    body = {"url": URL, "engine": "fake"}
    first = client.post("/api/live/sessions", json=body)
    assert first.status_code == 200
    assert client.post("/api/live/sessions", json={**body, "url": OTHER_URL}).status_code == 200
    for _ in range(3):
        r = client.post("/api/live/sessions", json={**body, "url": THIRD_URL})
        assert r.status_code == 409 and r.json()["error"]["code"] == "conflict"
    assert len(live_service._sessions) == 2
    joined = client.post("/api/live/sessions", json=body)
    assert joined.status_code == 200 and joined.json() == {"session_id": first.json()["session_id"], "joined": True, "gpu": False}
    sid = first.json()["session_id"]
    client.post(f"/api/live/sessions/{sid}/stop")
    assert _wait(lambda: client.get(f"/api/live/sessions/{sid}").json()["status"] == "cancelled")
    assert _wait(lambda: client.post("/api/live/sessions", json={**body, "url": THIRD_URL}).status_code == 200)


def test_job_gets_stream_check_and_proxy(client, fake_live):
    r = client.post("/api/live/sessions", json={"url": URL, "engine": "fake"})
    assert r.status_code == 200
    assert _wait(lambda: "kw" in fake_live)
    assert fake_live["kw"]["stream_url_check"] is live_service.check_stream_url
    assert fake_live["kw"]["proxy"].startswith("http://baihe:")
    assert "@127.0.0.1:" in fake_live["kw"]["proxy"]
    # ffmpeg's input limits are fixed in live_translate, not chosen per caller.
    assert not {"protocol_whitelist", "format_whitelist"} & set(fake_live["kw"])
    assert not {"hls", "dash", "imf", "concat"} & set(
        live_translate.FFMPEG_FORMAT_WHITELIST.split(","))


@pytest.mark.parametrize("bad", ["file:///etc/passwd", "rtmp://example.com/live", "concat:a|b",
                                 "http://user:pw@example.com/x", "https:///nohost", None, "",
                                 "data:text/plain,x"])
def test_stream_url_check_refuses_non_http(fake_live, bad):
    with pytest.raises(live_service.InvalidInputError) as e:
        live_service.check_stream_url(bad)
    assert "etc/passwd" not in str(e.value) and "pw@" not in str(e.value)


def test_stream_url_check_refuses_private_host_and_allows_long_public(fake_live, monkeypatch):
    long_url = "https://manifest.googlevideo.com/api/manifest/hls_playlist/" + "x" * 4000
    live_service.check_stream_url(long_url)
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 80))])
    with pytest.raises(live_service.InvalidInputError) as e:
        live_service.check_stream_url("http://metadata.example/latest?sig=SECRETSIG")
    assert "SECRETSIG" not in str(e.value)


def test_refused_stream_url_ends_the_job_without_leaking(client, fake_live, monkeypatch):
    def fake_run(job_id, url, out_dir, *a, stream_url_check=None, **kw):
        stream_url_check("file:///etc/passwd?token=" + SECRET)
    monkeypatch.setattr(live_translate, "run_live_job", fake_run)
    sid = client.post("/api/live/sessions", json={"url": URL, "engine": "fake"}
                      ).json()["session_id"]
    assert _wait(lambda: client.get(f"/api/live/sessions/{sid}").json()["status"] == "error")
    g = client.get(f"/api/live/sessions/{sid}")
    assert "not a public" in g.json()["message"]
    _no_leak(g, ("etc/passwd",))


def test_a_title_the_caller_cannot_see_is_refused_like_other_title_routes(client, fake_live):
    r = client.post("/api/live/sessions", json={"url": URL, "engine": "fake", "glossary_drama_id": 424242})
    assert r.status_code == 404 and "Title not found." in r.text
    assert "kw" not in fake_live


def test_a_visible_title_reaches_the_job_as_a_hint_function_not_an_id(client, fake_live):
    did = db.create_drama(title_en="T", source_language="zh")
    r = client.post("/api/live/sessions", json={"url": URL, "engine": "fake", "glossary_drama_id": did})
    assert r.status_code == 200, r.text
    assert _wait(lambda: "kw" in fake_live)
    assert callable(fake_live["kw"]["term_hints"])
    _no_leak(r)


def test_a_series_the_caller_cannot_see_is_refused(client, fake_live):
    r = client.post("/api/live/sessions", json={"url": URL, "engine": "fake", "series_id": 424242})
    assert r.status_code == 404 and "Series not found." in r.text
    assert "kw" not in fake_live


def test_a_visible_series_reaches_the_job_as_a_hint_function(client, fake_live):
    sid = db.get_or_create_series("S")
    r = client.post("/api/live/sessions", json={"url": URL, "engine": "fake", "series_id": sid})
    assert r.status_code == 200, r.text
    assert _wait(lambda: "kw" in fake_live)
    assert callable(fake_live["kw"]["term_hints"])
    _no_leak(r)


def test_ids_are_strict_positive_integers(client, fake_live):
    for body in ({"series_id": "3"}, {"series_id": 0}, {"glossary_drama_id": 1.5},
                 {"glossary_drama_id": True}, {"series_id": 2 ** 63}):
        r = client.post("/api/live/sessions", json={"url": URL, "engine": "fake", **body})
        assert r.status_code == 422, body


def test_the_form_options_are_the_values_start_checks(client, monkeypatch):
    from engine_backends import engine_registry
    monkeypatch.setattr(engine_registry, "model_override_for_default",
                        lambda name: "translategemma:12b" if name == "ollama" else None)
    r = client.get("/api/live/options")
    assert r.status_code == 200, r.text
    o = r.json()
    assert o["default_model"] == "translategemma:12b"
    assert [lang["code"] for lang in o["languages"]] == list(live_service.SOURCE_LANGUAGES)
    assert o["whisper_sizes"] == list(live_service.WHISPER_SIZES)
    # Numbers outside a range are clamped by Start, so the ranges are Start's own.
    assert (o["segment_range"], o["overlap_range"], o["max_minutes_range"]) == (
        list(live_service.SEGMENT_RANGE), list(live_service.OVERLAP_RANGE),
        list(live_service.MAX_MINUTES_RANGE))
    assert o["max_url_len"] == live_service.MAX_URL_LEN
    assert client.post("/api/live/sessions", json={
        "url": URL, "source_language": "en"}).status_code == 422
    tall = max(o["player_heights"]) + 1
    assert client.post("/api/live/sessions", json={
        "url": URL, "delayed_player": True, "player_height": tall}).status_code == 422
    assert o["defaults"]["player_height"] in o["player_heights"]
    assert o["defaults"]["whisper_size"] in o["whisper_sizes"]


def test_ollama_check_passes_the_model(client, monkeypatch):
    seen = []
    monkeypatch.setattr(live_service, "check_ollama",
                        lambda *a: seen.append(a) or {"ok": True, "model": "m", "message": None})
    r = client.get("/api/live/ollama-check", params={"model": "m"})
    assert r.status_code == 200 and seen == [("m",)]


def test_a_start_with_no_engine_is_gated_on_the_engine_it_will_run(client, monkeypatch):
    from api.routers import live_routes
    from lib.errors import ForbiddenError
    seen = []

    def gate(request, engine, **kw):
        seen.append(engine)
        raise ForbiddenError("stop here")
    monkeypatch.setattr(live_service, "default_engine", lambda: "openai")
    monkeypatch.setattr(live_routes, "require_engines_allowed", gate)
    r = client.post("/api/live/sessions", json={"url": "https://example.com/live"})
    assert r.status_code == 403 and seen == ["openai"]


def test_fixing_a_name_is_the_sessions_starter_only(fake_live, monkeypatch):
    from services import model_readiness_service
    monkeypatch.setattr(model_readiness_service, "whisper_ready", lambda *a: True)
    c = _on_client()
    importer = _headers("media.import_url", email="imp@example.com", revoke=("lines.edit",))
    sid = c.post("/api/live/sessions", json={"url": URL, "engine": "fake"}, headers=importer).json()["session_id"]
    assert _wait(lambda: background_jobs.is_running(sid))
    fix = {"source": "月岡", "english": "Tsukioka"}
    other = _headers("media.import_url", email="other@example.com")
    assert c.post(f"/api/live/sessions/{sid}/names", json=fix, headers=other).status_code == 404
    assert c.post(f"/api/live/sessions/{sid}/names", json={**fix, "save_to_glossary": True},
                  headers=importer).status_code == 403
    assert c.post(f"/api/live/sessions/{sid}/names", json={**fix, "source": "x" * 41},
                  headers=importer).status_code == 422
    r = c.post(f"/api/live/sessions/{sid}/names", json=fix, headers=importer)
    assert r.status_code == 200 and r.json()["fixes"] == [fix]
    status = c.get(f"/api/live/sessions/{sid}", headers=importer).json()
    assert status["name_fixes"] == [fix] and status["can_fix_names"] is True and status["has_glossary"] is False
