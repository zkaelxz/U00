"""The Diagnostics model download: what can be fetched, who may start it, and how a
job ends. The Hub and ModelScope fetches are replaced; no network, no model."""
import sys
import time

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

import background_jobs
from api.api_config import ApiSettings
from api.server import create_app
from services import auth_service
from services import model_download_service as svc
from tests.api_helpers import session_headers
from tests.job_helpers import wait_for_job

REMOTE = "https://baihe.example.com"
PC = {"X-Baihe-Local": "1"}   # what the app's PC-only calls send
LOCAL = dict(base_url="http://127.0.0.1:8600", client=("127.0.0.1", 5000))


@pytest.fixture
def models(isolated_db, monkeypatch):
    """Every catalog model starts not downloaded; a fetch marks it downloaded unless it fails."""
    state = {mid: False for mid in svc.CATALOG}
    fetched = []
    patched = {}
    for mid, entry in svc.CATALOG.items():
        def fetch(report, cancelled, mid=mid):
            report(0.5, "halfway")
            fetched.append(mid)
            state[mid] = True
        patched[mid] = {**entry, "ready": lambda mid=mid: state[mid], "fetch": fetch}
    monkeypatch.setattr(svc, "CATALOG", patched)
    yield state, fetched
    for mid in patched:
        background_jobs.clear_job(svc.job_id(mid))


@pytest.fixture
def client(models):
    return TestClient(create_app(ApiSettings()), raise_server_exceptions=False)


def test_lists_each_model_with_whether_it_is_on_disk(client, models):
    state, _ = models
    state["sensevoice"] = True
    body = client.get("/api/diagnostics/model-downloads").json()
    assert {m["id"]: m["downloaded"] for m in body["models"]} == {
        "qwen3_asr": False, "sensevoice": True, "manga_ocr": False, "paddle_vl_18": False, "manga_ocr_ar": False, "bge_m3": False, "lama_manga": False, "comic_bubble_detector": False, "hisam_text_mask": False, "koharu_highres": False, "koharu_layout_addon": False, "hayai_ocr": False, "fusealign": False, "vocal_separation_fv4": False, "nemotron_diarization": False, "pyannote_diarization": False,
        "whisper_large_v3": False, "whisper_large_v3_turbo": False, "whisper_ja_1_5b": False,
        "whisper_medium": False, "whisper_anime": False,
        "whisper_breeze_asr_25": False, "whisper_thonburian": False}
    assert body["models"][0]["job_id"] == "model_download_qwen3_asr"


def test_a_check_that_cannot_tell_counts_as_not_downloaded(client, monkeypatch):
    def boom():
        raise OSError("disk gone")
    monkeypatch.setitem(svc.CATALOG, "sensevoice", {**svc.CATALOG["sensevoice"], "ready": boom})
    models = client.get("/api/diagnostics/model-downloads").json()["models"]
    assert [m["downloaded"] for m in models if m["id"] == "sensevoice"] == [False]


def test_start_downloads_in_the_background_and_then_reads_downloaded(client, models):
    state, fetched = models
    r = client.post("/api/diagnostics/model-downloads/manga_ocr/start", headers=PC)
    assert r.status_code == 200 and r.json() == {"job_id": "model_download_manga_ocr", "started": True}
    job = wait_for_job("model_download_manga_ocr")
    assert job["status"] == "done" and fetched == ["manga_ocr"]
    assert background_jobs.get_status("model_download_manga_ocr")["result"] == {"status": "ok"}
    assert client.post("/api/diagnostics/model-downloads/manga_ocr/start", headers=PC).status_code == 409


def test_unknown_model_is_refused(client):
    assert client.post("/api/diagnostics/model-downloads/whisper_large/start", headers=PC).status_code == 422
    assert client.post("/api/diagnostics/model-downloads/Bad-Name/start", headers=PC).status_code == 422


def test_second_download_waits_for_the_running_one(client, models, monkeypatch):
    monkeypatch.setattr(svc, "_running_other_than", lambda mid: "Qwen3-ASR and its aligner")
    r = client.post("/api/diagnostics/model-downloads/sensevoice/start", headers=PC)
    assert r.status_code == 409 and "Qwen3-ASR" in r.json()["error"]["message"]


def test_a_failed_download_stores_a_redacted_reason_without_paths(client, models, monkeypatch):
    def fail(report, cancelled):
        raise RuntimeError("HTTP 500 for /home/someone/private/cache with sk-ant-api03-SECRETSECRETSECRET123456")
    monkeypatch.setitem(svc.CATALOG, "qwen3_asr", {**svc.CATALOG["qwen3_asr"], "fetch": fail})
    client.post("/api/diagnostics/model-downloads/qwen3_asr/start", headers=PC)
    job = wait_for_job("model_download_qwen3_asr")
    assert job["status"] == "error"
    detail = background_jobs.get_status("model_download_qwen3_asr")["result"]["detail"]
    assert detail.startswith("Couldn't download Qwen3-ASR")
    assert "SECRET" not in detail and "/home/someone" not in detail


def test_a_download_that_leaves_the_files_incomplete_fails(client, models, monkeypatch):
    monkeypatch.setitem(svc.CATALOG, "manga_ocr", {**svc.CATALOG["manga_ocr"],
                                                   "fetch": lambda report, cancelled: None})
    client.post("/api/diagnostics/model-downloads/manga_ocr/start", headers=PC)
    assert wait_for_job("model_download_manga_ocr")["status"] == "error"
    detail = background_jobs.get_status("model_download_manga_ocr")["result"]["detail"]
    assert "incomplete" in detail


def test_missing_package_gives_a_plain_instruction(monkeypatch):
    import builtins
    real = builtins.__import__

    def no_modelscope(name, *a, **k):
        if name.startswith("modelscope"):
            raise ImportError(name)
        return real(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", no_modelscope)
    with pytest.raises(svc.ModelDownloadFailed, match="Packages and installs"):
        svc._fetch_modelscope(lambda f, m: None, lambda: False)


def test_hub_fetch_downloads_each_repo_at_its_pinned_revision(monkeypatch):
    hub = pytest.importorskip("huggingface_hub")
    calls = []
    monkeypatch.setattr(hub, "snapshot_download",
                        lambda repo, **kw: calls.append((repo, kw["revision"], kw["etag_timeout"])))
    messages = []
    svc._fetch_hub(["kha-white/manga-ocr-base", "Qwen/Qwen3-ForcedAligner-0.6B-hf"],
                   lambda f, m: messages.append((f, m)), lambda: False)
    assert [(c[0], c[1]) for c in calls] == [
        ("kha-white/manga-ocr-base", "aa6573bd10b0d446cbf622e29c3e084914df9741"),
        ("Qwen/Qwen3-ForcedAligner-0.6B-hf", "c07281df297b9905d24a508279258cccf987a064")]
    assert messages[0][0] == 0.0 and messages[1][0] == 0.5


def test_hub_fetch_works_when_the_package_loads_its_submodules_lazily(monkeypatch):
    """huggingface_hub 2.x resolves `utils` on first import, so `huggingface_hub.utils` read as an
    attribute of the bare package failed on a PC that had not imported it yet."""
    import sys
    import types

    class LazyHub(types.ModuleType):
        def __getattr__(self, name):
            raise AttributeError(f"No huggingface_hub attribute {name}")

    hub = LazyHub("huggingface_hub")
    calls = []
    hub.snapshot_download = lambda repo, **kw: calls.append(repo)
    utils = types.ModuleType("huggingface_hub.utils")
    utils.tqdm = type("tqdm", (), {})
    monkeypatch.setitem(sys.modules, "huggingface_hub", hub)
    monkeypatch.setitem(sys.modules, "huggingface_hub.utils", utils)
    svc._fetch_hub(["kha-white/manga-ocr-base"], lambda f, m: None, lambda: False)
    assert calls == ["kha-white/manga-ocr-base"]


def test_hub_progress_bar_reports_bytes_and_survives_a_disabled_bar(monkeypatch):
    hub = pytest.importorskip("huggingface_hub")
    bars = []
    monkeypatch.setattr(hub, "snapshot_download",
                        lambda repo, **kw: bars.append(kw["tqdm_class"]))
    messages = []
    svc._fetch_hub(["kha-white/manga-ocr-base"], lambda f, m: messages.append(m), lambda: False)
    bar = bars[0]
    # A disabled bar skips tqdm's init, so it has no `unit`; the library creates
    # one when progress bars are switched off.
    bar(total=2, unit="B", disable=True).update(1)
    bar(total=2, unit="it").update(1)
    bar(total=2_000_000_000, unit="B").update(1_500_000_000)
    assert messages[-1] == "Downloading kha-white/manga-ocr-base… 1.5 GB so far"


def test_hub_progress_moves_with_the_bytes_of_a_single_repo(monkeypatch):
    hub = pytest.importorskip("huggingface_hub")
    bars = []
    monkeypatch.setattr(hub, "snapshot_download", lambda repo, **kw: bars.append(kw["tqdm_class"]))
    fractions = []
    svc._fetch_hub(["kha-white/manga-ocr-base"], lambda f, m: fractions.append(f), lambda: False)
    bar = bars[0](total=1000, unit="B")
    bar.update(250)
    bar.update(250)
    assert fractions[-2:] == [0.25, 0.5]
    bar.update(2000)          # more bytes than announced never reads as finished
    assert fractions[-1] < 1.0


def test_start_is_pc_only_and_reading_needs_admin(models):
    app = create_app(ApiSettings(auth_mode="on"))
    remote = TestClient(app, base_url=REMOTE, raise_server_exceptions=False)
    url = "/api/diagnostics/model-downloads"
    assert remote.get(url).status_code == 401
    u = auth_service.add_user("kid@example.com")
    kid = auth_service.create_session(u["id"])
    assert remote.get(url, headers=session_headers(kid)).status_code == 403
    admin = _admin_session()
    assert remote.get(url, headers=session_headers(admin)).status_code == 200
    start = url + "/manga_ocr/start"
    assert remote.post(start, headers={**PC, **session_headers(admin)}).status_code == 403
    local = TestClient(app, raise_server_exceptions=False, **LOCAL)
    assert local.post(start, headers={**PC, "X-Forwarded-For": "1.2.3.4"}).status_code == 403
    assert models[1] == []
    assert local.post(start, headers=PC).status_code == 200
    wait_for_job("model_download_manga_ocr")


def _admin_session():
    u = auth_service.grant_admin_local("admin@example.com")
    return auth_service.create_session(u["id"])


def test_a_whisper_download_fetches_the_pinned_model_with_the_saved_token(monkeypatch):
    import whisper_models
    from services import settings_service
    calls = []
    monkeypatch.setattr(settings_service, "resolve_key", lambda key: "tok" if key == "hf_token" else None)
    monkeypatch.setattr(whisper_models, "_fetch_pinned_model", lambda size, token: calls.append(("pinned", size, token)))
    monkeypatch.setattr(whisper_models, "_fetch_anime_whisper", lambda token: calls.append(("anime", token)))
    monkeypatch.setattr(whisper_models, "_download_model", lambda size, token: calls.append(("generic", size, token)))
    svc._fetch_whisper("breeze-asr-25")(lambda *a: None, lambda: False)
    svc._fetch_whisper("large-v3")(lambda *a: None, lambda: False)
    svc._fetch_whisper("anime-whisper")(lambda *a: None, lambda: False)
    assert calls == [("pinned", "breeze-asr-25", "tok"), ("generic", "large-v3", "tok"), ("anime", "tok")]


def test_nemotron_download_fetches_only_the_files_the_loader_reads(monkeypatch):
    calls = []
    monkeypatch.setattr(svc, "_fetch_hub", lambda repos, report, cancelled, allow_patterns=None: calls.append((repos, allow_patterns)))
    svc._fetch_nemotron(lambda *a: None, lambda: False)
    assert calls == [(["nvidia/Nemotron-3-Diarization"], ["config.json", "processor_config.json", "model.safetensors"])]


def test_pyannote_download_uses_the_saved_token_and_explains_a_refusal(monkeypatch):
    import types
    from services import settings_service
    huggingface_hub = types.ModuleType("huggingface_hub")
    monkeypatch.setitem(sys.modules, "huggingface_hub", huggingface_hub)
    monkeypatch.setattr(settings_service, "resolve_key", lambda key: "tok")
    calls = []
    huggingface_hub.snapshot_download = lambda repo, **kw: calls.append((repo, kw["token"]))
    svc._fetch_pyannote(lambda *a: None, lambda: False)
    assert calls == [("pyannote/speaker-diarization-community-1", "tok")]

    class GatedRepoError(Exception):
        pass

    def refuse(repo, **kw):
        raise GatedRepoError("401 for a token that is not allowed")
    huggingface_hub.snapshot_download = refuse
    with pytest.raises(svc.ModelDownloadFailed) as err:
        svc._fetch_pyannote(lambda *a: None, lambda: False)
    assert "accept the terms at https://huggingface.co/pyannote/speaker-diarization-community-1" in str(err.value)
    assert "tok" not in str(err.value).replace("token", "")


def test_pyannote_download_without_a_token_says_where_to_add_one(monkeypatch):
    from services import settings_service
    monkeypatch.setattr(settings_service, "resolve_key", lambda key: None)
    with pytest.raises(svc.ModelDownloadFailed, match="Hugging Face token"):
        svc._fetch_pyannote(lambda *a: None, lambda: False)


def _fake_child(monkeypatch, tmp_path, script):
    """Runs `script` (a python snippet) in place of the ModelScope download child."""
    import types
    for name in ("modelscope", "modelscope.hub"):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    monkeypatch.setitem(sys.modules, "modelscope.hub.snapshot_download", types.ModuleType("modelscope.hub.snapshot_download"))
    monkeypatch.setenv("MODELSCOPE_CACHE", str(tmp_path))
    monkeypatch.setattr(svc, "_MODELSCOPE_CHILD", script)
    monkeypatch.setattr(svc, "_POLL_SECONDS", 0.05)


def test_sensevoice_download_reports_bytes_from_the_cache(monkeypatch, tmp_path):
    folder = tmp_path / "models" / "iic" / "SenseVoiceSmall"
    _fake_child(monkeypatch, tmp_path, (
        "import os, time\n"
        f"os.makedirs({str(folder)!r}, exist_ok=True)\n"
        f"open({str(folder / 'model.pt')!r}, 'wb').write(b'x' * 5000000)\n"
        "time.sleep(1)"))
    seen = []
    svc._fetch_modelscope(lambda f, m: seen.append(m), lambda: False)
    assert any("5 MB so far" in m for m in seen)


def test_sensevoice_download_that_receives_nothing_is_stopped_with_a_plain_reason(monkeypatch, tmp_path):
    _fake_child(monkeypatch, tmp_path, "import time; time.sleep(30)")
    monkeypatch.setattr(svc, "_STALL_SECONDS", 0.2)
    started = time.monotonic()
    with pytest.raises(svc.ModelDownloadFailed, match="ModelScope"):
        svc._fetch_modelscope(lambda f, m: None, lambda: False)
    assert time.monotonic() - started < 15   # the child was killed, not waited for


def test_sensevoice_download_cancel_stops_the_child(monkeypatch, tmp_path):
    _fake_child(monkeypatch, tmp_path, "import time; time.sleep(30)")
    started = time.monotonic()
    with pytest.raises(background_jobs.JobCancelled):
        svc._fetch_modelscope(lambda f, m: None, lambda: True)
    assert time.monotonic() - started < 15


def test_bge_m3_is_ready_once_ollama_lists_it_and_a_missing_server_counts_as_not_ready(monkeypatch):
    from engine_backends import ollama_server
    monkeypatch.setattr(ollama_server, "_tag_entries", lambda url, timeout=5: [{"name": "bge-m3:latest"}])
    assert ollama_server.model_pulled("http://o:1", "bge-m3")

    def down(url, timeout=5):
        raise OSError("refused")
    monkeypatch.setattr(ollama_server, "_tag_entries", down)
    assert not ollama_server.model_pulled("http://o:1", "bge-m3")


def test_pulling_bge_m3_says_plainly_when_ollama_is_down_or_refuses(monkeypatch):
    from engine_backends import ollama_server
    monkeypatch.setattr(ollama_server, "check_ollama_reachable", lambda url: False)
    with pytest.raises(svc.ModelDownloadFailed, match="isn't running"):
        svc._fetch_bge_m3(lambda *a: None, lambda: False)

    monkeypatch.setattr(ollama_server, "check_ollama_reachable", lambda url: True)

    def refuse(url, model, progress=None, cancelled=None):
        raise ValueError("pull model manifest: file does not exist")
    monkeypatch.setattr(ollama_server, "pull_model", refuse)
    with pytest.raises(svc.ModelDownloadFailed, match="could not pull bge-m3"):
        svc._fetch_bge_m3(lambda *a: None, lambda: False)


class _StreamResp:
    ok, status_code = True, 200

    def __init__(self, lines, hold=None):
        self._lines, self._hold, self.closed = lines, hold, False

    def iter_lines(self):
        yield from self._lines
        if self._hold:
            self._hold.wait(10)

    def close(self):
        self.closed = True
        if self._hold:
            self._hold.set()


def _fake_session(monkeypatch, resp, sent=None, before_reply=None):
    from lib import http

    class Session:
        def close(self):
            pass

        def post(self, url, **kw):
            if before_reply:
                before_reply()
            if sent is not None:
                sent.update(url=url, json=kw["json"])
            return resp
    monkeypatch.setattr(http, "session", lambda **kw: Session())


def test_pull_model_streams_progress_across_layers(monkeypatch):
    import json
    from engine_backends import ollama_server
    resp = _StreamResp([json.dumps(e).encode() for e in (
        {"status": "pulling manifest"},
        {"digest": "a", "total": 1000, "completed": 250},
        {"digest": "b", "total": 1000, "completed": 0},
        {"digest": "a", "total": 1000, "completed": 1000},
        {"status": "success"})])
    sent, seen = {}, []
    _fake_session(monkeypatch, resp, sent)
    assert ollama_server.pull_model("http://o:1", "bge-m3", lambda d, t: seen.append((d, t))) is True
    assert sent["url"].endswith("/api/pull") and sent["json"] == {"model": "bge-m3", "stream": True}
    assert seen == [(250, 1000), (250, 2000), (1000, 2000)]
    assert resp.closed


def test_pull_model_raises_the_servers_error_without_paths(monkeypatch):
    import json
    from engine_backends import ollama_server
    _fake_session(monkeypatch, _StreamResp([json.dumps(
        {"error": "write /usr/share/ollama/blobs/x: no space left"}).encode()]))
    with pytest.raises(ValueError, match="no space left") as caught:
        ollama_server.pull_model("http://o:1", "bge-m3")
    assert "/usr/share" not in str(caught.value)


def test_pull_model_cancel_closes_the_connection_while_the_server_is_quiet(monkeypatch):
    import threading
    from engine_backends import ollama_server
    resp = _StreamResp([], hold=threading.Event())
    _fake_session(monkeypatch, resp)
    started = time.monotonic()
    assert ollama_server.pull_model("http://o:1", "bge-m3", None, lambda: True) is False
    assert time.monotonic() - started < 3 and resp.closed


def test_cancelling_the_bge_m3_download_ends_the_job_as_cancelled(monkeypatch):
    from engine_backends import ollama_server
    monkeypatch.setattr(ollama_server, "check_ollama_reachable", lambda url: True)
    monkeypatch.setattr(ollama_server, "pull_model", lambda url, model, progress, cancelled: False)
    with pytest.raises(background_jobs.JobCancelled):
        svc._fetch_bge_m3(lambda *a: None, lambda: True)


def test_pull_model_cancelled_before_ollama_answers_closes_the_late_response(monkeypatch):
    import threading
    from engine_backends import ollama_server
    asked, release, answered = threading.Event(), threading.Event(), threading.Event()
    resp = _StreamResp([b'{"digest": "a", "total": 10, "completed": 1}'])
    seen = []

    def wait_for_cancel():
        asked.set()
        release.wait(10)

    _fake_session(monkeypatch, resp, before_reply=wait_for_cancel)
    real_close = resp.close

    def close():
        real_close()
        answered.set()
    resp.close = close
    # Cancel only once the request is in flight, so no response exists yet when it is seen.
    cancel = lambda: asked.is_set()  # noqa: E731
    assert ollama_server.pull_model("http://o:1", "bge-m3", seen.append, cancel) is False
    release.set()
    assert answered.wait(5), "the late response was left open, so Ollama would keep pulling"
    assert seen == []


def test_pull_model_reports_the_reason_in_an_error_status(monkeypatch):
    from engine_backends import ollama_server

    class Refused(_StreamResp):
        ok, status_code = False, 404
        content = b'{"error": "pull model manifest: file does not exist"}'
    _fake_session(monkeypatch, Refused([]))
    with pytest.raises(ValueError, match="file does not exist"):
        ollama_server.pull_model("http://o:1", "bge-m3")


def test_the_fv4_download_fetches_that_model(monkeypatch):
    import audio_preprocess
    asked = []
    monkeypatch.setattr(audio_preprocess, "download_separation_model",
                        lambda model, cancel_check_cb=None: asked.append(model))
    svc.CATALOG["vocal_separation_fv4"]["fetch"](lambda f, m: None, lambda: False)
    assert asked == [audio_preprocess.MEL_ROFORMER_FV4_MODEL]


def test_a_cancelled_fv4_download_reads_as_cancelled(monkeypatch):
    import audio_preprocess

    def cancel(model, cancel_check_cb=None):
        raise audio_preprocess.VocalSeparationCancelled("Vocal separation cancelled.")
    monkeypatch.setattr(audio_preprocess, "download_separation_model", cancel)
    with pytest.raises(background_jobs.JobCancelled):
        svc.CATALOG["vocal_separation_fv4"]["fetch"](lambda f, m: None, lambda: True)


class TestPreferredModelsTick:
    """After an update the preferred default model is fetched in the quiet hours only, once a night."""

    @pytest.fixture
    def night(self, models, monkeypatch, tmp_path):
        from services import app_update_service as aus
        from services import update_service
        state, fetched = models
        monkeypatch.setattr(update_service, "current_version", lambda: "0.2.1")
        monkeypatch.setattr(aus, "in_quiet_hours", lambda now=None: True)
        real_pending = aus.update_pending
        monkeypatch.setattr(aus, "update_pending", lambda: False)
        monkeypatch.setattr(svc.importlib.util, "find_spec", lambda name: object())
        monkeypatch.setattr(svc, "_free_bytes", lambda folder: 50 * 1024 ** 3)
        monkeypatch.setattr(svc, "_preferred_model_dir", lambda: str(tmp_path))
        self.aus = aus
        self._real_pending = real_pending
        self.monkeypatch = monkeypatch
        return state, fetched

    def _wait(self):
        wait_for_job(svc.job_id("vocal_separation_fv4"))

    def test_fetches_the_missing_model_in_the_quiet_hours(self, night):
        state, fetched = night
        svc.preferred_models_tick()
        self._wait()
        assert fetched == ["vocal_separation_fv4"]

    @pytest.mark.parametrize("why", ["daytime", "update_waiting", "low_disk", "no_separator", "job_running"])
    def test_waits_when_the_night_is_not_free(self, night, why):
        state, fetched = night
        mp = self.monkeypatch
        if why == "daytime":
            mp.setattr(self.aus, "in_quiet_hours", lambda now=None: False)
        elif why == "update_waiting":
            mp.setattr(self.aus, "update_pending", lambda: True)
        elif why == "low_disk":
            mp.setattr(svc, "_free_bytes", lambda folder: 1024 ** 3)
        elif why == "no_separator":
            mp.setattr(svc.importlib.util, "find_spec", lambda name: None)
        else:
            mp.setattr(svc.background_jobs, "active_job_ids", lambda: ["x"])
        svc.preferred_models_tick()
        assert fetched == []

    def test_one_try_a_night(self, night):
        state, fetched = night
        state["vocal_separation_fv4"] = False
        svc.preferred_models_tick()
        self._wait()
        state["vocal_separation_fv4"] = False
        svc.preferred_models_tick()
        assert fetched == ["vocal_separation_fv4"]

    def test_nothing_when_it_is_already_on_disk(self, night):
        import db
        state, fetched = night
        state["vocal_separation_fv4"] = True
        svc.preferred_models_tick()
        assert fetched == []
        assert db.get_app_setting(svc._PREFERRED_VERSION_KEY) == "0.2.1"

    def test_a_source_checkout_does_nothing(self, night):
        from services import update_service
        state, fetched = night
        self.monkeypatch.setattr(update_service, "current_version", lambda: None)
        svc.preferred_models_tick()
        assert fetched == []

    def test_a_low_disk_night_still_uses_up_the_night(self, night):
        import db
        state, fetched = night
        self.monkeypatch.setattr(svc, "_free_bytes", lambda folder: 1024 ** 3)
        svc.preferred_models_tick(now=1_700_000_000)
        assert db.get_app_setting(svc._PREFERRED_TRIED_KEY) is not None
        self.monkeypatch.setattr(svc, "_free_bytes", lambda folder: 50 * 1024 ** 3)
        svc.preferred_models_tick(now=1_700_000_000)
        assert fetched == []
        svc.preferred_models_tick(now=1_700_000_000 + 2 * 86400)
        self._wait()
        assert fetched == ["vocal_separation_fv4"]

    def test_a_failing_check_never_raises(self, night):
        from services import update_service
        def boom():
            raise OSError("manifest unreadable")
        self.monkeypatch.setattr(update_service, "current_version", boom)
        svc.preferred_models_tick()

    def test_update_pending_sees_a_verified_update(self, night):
        from services import app_update_service as real
        self.monkeypatch.setattr(real, "update_pending", self._real_pending)
        self.monkeypatch.setattr(self.aus, "_verified", {"version": "9"})
        self.monkeypatch.setattr(self.aus, "apply_busy", lambda: False)
        assert self.aus.update_pending() is True


def test_the_comic_detector_downloads_its_pinned_repo_and_is_ready_by_the_cache_check(monkeypatch):
    from scanlate import scanlate_detect
    fetched = []
    monkeypatch.setattr(svc, "_fetch_hub", lambda repos, report, cancelled, **kw: fetched.append(repos))
    svc.CATALOG["comic_bubble_detector"]["fetch"](lambda *a: None, lambda: False)
    assert fetched == [[scanlate_detect._BUBBLE_ML_REPO]]
    monkeypatch.setattr(scanlate_detect, "bubble_ml_weights_cached", lambda: True)
    assert svc.CATALOG["comic_bubble_detector"]["ready"]() is True


def test_the_hayai_download_counts_its_weights_even_before_the_package_is_installed(tmp_path, monkeypatch):
    from image_ocr import ocr
    from lib import model_offline
    for name, size in ocr.HAYAI_OCR_FILES.items():
        (tmp_path / name).write_bytes(b"\0" * size if size < 2000 else b"")
    monkeypatch.setattr(model_offline, "hf_snapshot", lambda repo, revision: str(tmp_path))
    monkeypatch.setattr(ocr, "backend_problem", lambda name: "hayai-ocr is not installed")
    assert ocr.hayai_weights_on_disk() is False      # the big files are not there yet
    monkeypatch.setattr(ocr, "_snapshot_complete", lambda folder, required: True)
    assert ocr.hayai_weights_on_disk() is True
    assert ocr.hayai_ocr_on_disk() is False           # the reader itself still needs its package
