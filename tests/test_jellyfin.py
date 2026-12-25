"""
Tests for the optional Jellyfin connector (roadmap Step 39,
services/jellyfin_service.py and api/routers/jellyfin_routes.py). Fully
mocked: no Jellyfin server, no network, no real key.
"""
import os

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
requests = pytest.importorskip("requests")

from fastapi.testclient import TestClient

import env_reader
import db
from api.api_config import ApiSettings
from api.server import create_app
from services import jellyfin_service as jf
from services import settings_service
from lib.errors import (ConflictError, DependencyUnavailableError,
                                     InvalidInputError, NotFoundError)

KEY = "0123456789abcdef0123456789abcdef"
URL = "http://192.168.1.20:8096"


class Resp:
    headers = {}

    def __init__(self, status=200, data=None, raw=None):
        import json
        self.status_code = status
        self._body = raw if raw is not None else (json.dumps(data).encode() if data is not None
                                                  else b"")

    def iter_content(self, size):
        for i in range(0, len(self._body), size):
            yield self._body[i:i + size]

    def close(self):
        pass


class FakeSession:
    """Stands in for requests.Session; routes by (method, path)."""
    routes = {}
    calls = []

    def __init__(self):
        self.trust_env = True

    def request(self, method, url, params=None, headers=None, timeout=None,
                allow_redirects=True, stream=False):
        assert timeout and allow_redirects is False and self.trust_env is False and stream
        path = url[len(URL):]
        FakeSession.calls.append((method, path, dict(params or {}), headers))
        handler = FakeSession.routes.get((method, path))
        if handler is None:
            return Resp(404)
        return handler(params or {})

    def close(self):
        pass


def _stream(lang):
    return {"Type": "Subtitle", "Language": lang}


@pytest.fixture
def lib(tmp_path):
    root = tmp_path / "Media"
    (root / "Show").mkdir(parents=True)
    (root / "Show" / "S01E01.mkv").write_bytes(b"v")
    (root / "Movie").mkdir()
    (root / "Movie" / "Movie.mp4").write_bytes(b"v")
    return root


@pytest.fixture
def setup(isolated_db, monkeypatch, lib, tmp_path):
    env = tmp_path / ".env"
    monkeypatch.setattr(env_reader, "default_env_path", lambda: str(env))
    monkeypatch.setattr(jf.socket, "getaddrinfo",
                        lambda host, port, **kw: [(2, 1, 6, "", ("192.168.1.20", port))])
    FakeSession.routes, FakeSession.calls = {}, []
    monkeypatch.setattr(requests, "Session", FakeSession)
    jf.set_key(KEY)
    jf.set_config(enabled=True, server_url=URL, library_dir=str(lib))
    items = [
        {"Id": "ep1", "Name": "Pilot", "Type": "Episode", "SeriesName": "Show",
         "ParentIndexNumber": 1, "IndexNumber": 1, "Path": str(lib / "Show" / "S01E01.mkv"),
         "MediaStreams": [{"Type": "Video"}, _stream("chi")]},
        {"Id": "mv1", "Name": "Movie", "Type": "Movie", "Path": str(lib / "Movie" / "Movie.mp4"),
         "MediaStreams": [_stream("eng")]},
        {"Id": "mv2", "Name": "Elsewhere", "Type": "Movie", "Path": "/srv/other/x.mkv",
         "MediaStreams": []},
    ]

    def list_items(params):
        if "Ids" in params:
            return Resp(200, {"Items": [i for i in items if i["Id"] == params["Ids"]]})
        start, limit = int(params["StartIndex"]), int(params["Limit"])
        return Resp(200, {"Items": items[start:start + limit], "TotalRecordCount": len(items)})
    FakeSession.routes = {
        ("GET", "/Items"): list_items,
        ("GET", "/System/Info"): lambda p: Resp(200, {"ServerName": "Den", "Version": "10.9.0"}),
        ("POST", "/Library/Refresh"): lambda p: Resp(204),
        ("POST", "/Items/ep1/Refresh"): lambda p: Resp(204 if p.get("metadataRefreshMode")
                                                      == "Default" else 400),
    }
    drama = db.create_drama(title_en="My Drama", source_language="zh")
    db.save_lines(drama, _lines())
    return drama, lib


def _lines():
    from core import Line
    return [Line(idx=0, start=0.0, end=1.5, zh="你好", en="Hello"),
            Line(idx=1, start=2.0, end=3.0, zh="再见", en="Bye")]


def test_off_by_default(isolated_db):
    cfg = jf.get_config()
    assert cfg["enabled"] is False and cfg["server_url"] is None
    with pytest.raises(ConflictError):
        jf.scan()


def test_config_never_returns_key(setup):
    cfg = jf.get_config()
    assert cfg["key_configured"] is True and KEY not in str(cfg)


def test_bad_scheme_and_credentials_refused(setup):
    for bad in ("file:///etc/passwd", "ftp://x", "http://user:pw@host:8096", "javascript:x"):
        with pytest.raises(InvalidInputError):
            jf.set_config(server_url=bad)
    with pytest.raises(InvalidInputError):
        jf.set_key("not a key!")


def test_link_local_and_own_ports_refused(setup, monkeypatch):
    monkeypatch.setattr(jf.socket, "getaddrinfo",
                        lambda host, port, **kw: [(2, 1, 6, "", ("169.254.169.254", port))])
    with pytest.raises(InvalidInputError):
        jf.test_connection()
    monkeypatch.setattr(jf.socket, "getaddrinfo",
                        lambda host, port, **kw: [(2, 1, 6, "", ("127.0.0.1", port))])
    jf.set_config(server_url="http://127.0.0.1:8756")
    with pytest.raises(InvalidInputError):
        jf.test_connection()
    jf._check_target("http://localhost:8096")  # a Jellyfin on this PC is fine


def test_household_port_refused_only_when_set(setup, monkeypatch):
    monkeypatch.setattr(jf.socket, "getaddrinfo",
                        lambda host, port, **kw: [(2, 1, 6, "", ("127.0.0.1", port))])
    monkeypatch.delenv(settings_service.HOUSEHOLD_PORT_ENV, raising=False)
    jf._check_target("http://127.0.0.1:8610")  # unset: an ordinary local port
    monkeypatch.setenv(settings_service.HOUSEHOLD_PORT_ENV, "8610")
    with pytest.raises(InvalidInputError):
        jf._check_target("http://127.0.0.1:8610")
    jf._check_target("http://localhost:8096")


def test_changed_api_port_is_refused_and_default_still_is(setup, monkeypatch):
    monkeypatch.setattr(jf.socket, "getaddrinfo",
                        lambda host, port, **kw: [(2, 1, 6, "", ("127.0.0.1", port))])
    monkeypatch.setenv(settings_service.API_PORT_ENV, "9123")
    for port in (9123, 8600, 8756):
        with pytest.raises(InvalidInputError):
            jf._check_target(f"http://127.0.0.1:{port}")
    jf._check_target("http://localhost:8096")


def test_test_connection_sends_key_as_header(setup):
    assert jf.test_connection() == {"ok": True, "server_name": "Den", "version": "10.9.0"}
    method, path, params, headers = FakeSession.calls[-1]
    assert KEY not in path and KEY not in str(params)
    assert headers["Authorization"] == f'MediaBrowser Token="{KEY}"'


def test_bad_key_and_unreachable_are_fixed_text(setup):
    FakeSession.routes[("GET", "/System/Info")] = lambda p: Resp(401)
    with pytest.raises(DependencyUnavailableError) as e:
        jf.test_connection()
    assert KEY not in str(e.value) and URL not in str(e.value)

    def boom(p):
        raise requests.ConnectionError(f"failed {URL}?api_key={KEY}")
    FakeSession.routes[("GET", "/System/Info")] = boom
    with pytest.raises(DependencyUnavailableError) as e:
        jf.test_connection()
    assert KEY not in str(e.value) and "192.168" not in str(e.value)


def test_redirect_is_not_followed_and_never_carries_the_key_elsewhere(setup):
    FakeSession.routes[("GET", "/System/Info")] = lambda p: Resp(302)
    with pytest.raises(DependencyUnavailableError):
        jf.test_connection()
    assert len(FakeSession.calls) == 1


def test_scan_identifies_items_missing_target_language(setup):
    r = jf.scan("en")
    assert (r["total"], r["with_subtitles"], r["missing"]) == (3, 1, 2)
    by = {i["id"]: i for i in r["items"]}
    assert set(by) == {"ep1", "mv2"}
    assert by["ep1"]["writable"] is True and by["mv2"]["writable"] is False
    assert by["ep1"]["series"] == "Show" and by["ep1"]["episode"] == 1
    assert "Path" not in str(r) and "/srv/other" not in str(r)
    zh = jf.scan("zh")
    assert zh["missing"] == 2 and {i["id"] for i in zh["items"]} == {"mv1", "mv2"}
    # read-only: only GETs went out
    assert {c[0] for c in FakeSession.calls} == {"GET"}


def test_scan_pages(setup, monkeypatch):
    monkeypatch.setattr(jf, "PAGE_SIZE", 2)
    assert jf.scan("en")["total"] == 3
    starts = [c[2]["StartIndex"] for c in FakeSession.calls if c[1] == "/Items"]
    assert starts == [0, 2]


def test_send_next_to_item_uses_jellyfin_naming(setup):
    drama, lib = setup
    r = jf.send_to_jellyfin(drama, item_id="ep1")
    dest = lib / "Show" / "S01E01.eng.srt"
    assert dest.is_file() and "Hello" in dest.read_text(encoding="utf-8")
    assert r["files"] == [os.path.join("Show", "S01E01.eng.srt")]
    assert r["refresh"] == "done"
    assert FakeSession.calls[-1][:2] == ("POST", "/Items/ep1/Refresh")


def test_send_never_overwrites_without_consent(setup):
    drama, lib = setup
    dest = lib / "Show" / "S01E01.eng.srt"
    dest.write_text("mine", encoding="utf-8")
    with pytest.raises(ConflictError):
        jf.send_to_jellyfin(drama, item_id="ep1", refresh=False)
    assert dest.read_text(encoding="utf-8") == "mine"
    jf.send_to_jellyfin(drama, item_id="ep1", refresh=False, overwrite=True)
    assert "Hello" in dest.read_text(encoding="utf-8")


def test_send_refuses_item_outside_library(setup):
    drama, _ = setup
    with pytest.raises(InvalidInputError):
        jf.send_to_jellyfin(drama, item_id="mv2")
    with pytest.raises(NotFoundError):
        jf.send_to_jellyfin(drama, item_id="nope")
    with pytest.raises(InvalidInputError):
        jf.send_to_jellyfin(drama, item_id="../../etc")


def test_send_new_title_folder_layout(setup):
    drama, lib = setup
    folder = db.drama_dir(drama)
    with open(os.path.join(folder, "src.mkv"), "wb") as f:
        f.write(b"video")
    db.update_drama(drama, source_video_filename="src.mkv")
    r = jf.send_to_jellyfin(drama, fmt="ass", media="source")
    assert (lib / "My Drama" / "My Drama.mkv").read_bytes() == b"video"
    assert (lib / "My Drama" / "My Drama.eng.ass").is_file()
    assert r["refresh"] == "done" and FakeSession.calls[-1][:2] == ("POST", "/Library/Refresh")


def test_send_ass_carries_the_chosen_style(setup):
    drama, lib = setup
    jf.send_to_jellyfin(drama, item_id="ep1", fmt="ass", refresh=False,
                        ass={"preset": "Clean", "style": {"font": "Noto Serif", "size": 48},
                             "include_notes": False})
    text = (lib / "Show" / "S01E01.eng.ass").read_text(encoding="utf-8")
    assert "Noto Serif" in text and ",48," in text


def test_send_ass_rows_follow_the_video_it_sits_beside(setup, monkeypatch):
    from services import export_service
    drama, lib = setup
    seen = []
    monkeypatch.setattr(export_service, "video_frame_aspect",
                        lambda path: seen.append(os.path.basename(path)) or 9 / 16)
    jf.send_to_jellyfin(drama, item_id="ep1", fmt="ass", refresh=False)
    assert seen == ["S01E01.mkv"]
    folder = db.drama_dir(drama)
    with open(os.path.join(folder, "src.mkv"), "wb") as f:
        f.write(b"video")
    db.update_drama(drama, source_video_filename="src.mkv")
    seen.clear()
    jf.send_to_jellyfin(drama, fmt="ass", media="source", refresh=False)
    assert seen == ["src.mkv"]
    # With no video sent along, the title's own video is still measured.
    seen.clear()
    jf.send_to_jellyfin(drama, fmt="ass", overwrite=True, refresh=False)
    assert seen == ["src.mkv"]


def test_send_route_passes_the_ass_request_through(setup, monkeypatch):
    drama, lib = setup
    from api.schemas import JellyfinSendRequest
    from api.routers import jellyfin_routes
    seen = {}
    monkeypatch.setattr(jellyfin_routes.jellyfin_service, "send_to_jellyfin",
                        lambda *a, **kw: seen.update(kw) or {})
    jellyfin_routes.send(JellyfinSendRequest(
        format="ass", ass={"preset": "Clean", "style": {"size": 48}, "wrap_chars_en": 40}), drama)
    assert seen["ass"]["style"] == {"size": 48} and seen["ass"]["wrap_chars_en"] == 40
    assert "field" not in seen["ass"]
    jellyfin_routes.send(JellyfinSendRequest(format="srt"), drama)
    assert seen["ass"] is None


def test_send_title_is_sanitized(setup):
    drama, lib = setup
    db.update_drama(drama, title_en='../..\\evil:name?')
    jf.send_to_jellyfin(drama, refresh=False)
    made = [p for p in lib.rglob("*.srt")]
    assert len(made) == 1 and lib in made[0].parents
    assert ".." not in made[0].parent.name


def test_send_refused_while_a_job_runs_for_the_drama(setup, monkeypatch):
    drama, lib = setup
    from services import drama_service
    monkeypatch.setattr(drama_service, "job_running_for_drama", lambda did: did == drama)
    with pytest.raises(ConflictError) as e:
        jf.send_to_jellyfin(drama, item_id="ep1")
    assert e.value.details["reason"] == "job_running"
    assert not (lib / "Show" / "S01E01.eng.srt").exists()


def test_refresh_failure_keeps_the_file(setup):
    drama, lib = setup
    FakeSession.routes[("POST", "/Items/ep1/Refresh")] = lambda p: Resp(500)
    r = jf.send_to_jellyfin(drama, item_id="ep1")
    assert r["refresh"] == "failed" and (lib / "Show" / "S01E01.eng.srt").is_file()


def test_send_requires_enabled_and_folder(setup):
    drama, _ = setup
    jf.set_config(enabled=False)
    with pytest.raises(ConflictError):
        jf.send_to_jellyfin(drama)
    jf.set_config(enabled=True, library_dir="")
    with pytest.raises(InvalidInputError):
        jf.send_to_jellyfin(drama)
    with pytest.raises(InvalidInputError):
        jf.set_config(library_dir="relative/path")


def test_item_is_matched_by_id_not_position(setup):
    drama, lib = setup
    everything = FakeSession.routes[("GET", "/Items")]
    # a server that ignores Ids and returns the whole library
    FakeSession.routes[("GET", "/Items")] = lambda p: everything({"StartIndex": 0, "Limit": 99})
    jf.send_to_jellyfin(drama, item_id="mv1", refresh=False, overwrite=True)
    assert (lib / "Movie" / "Movie.eng.srt").is_file()
    assert not (lib / "Show" / "S01E01.eng.srt").exists()


@pytest.mark.symlinks
def test_planted_temp_link_is_never_followed(setup, tmp_path):
    drama, lib = setup
    outside = tmp_path / "outside.txt"
    outside.write_text("precious", encoding="utf-8")
    for name in ("S01E01.eng.srt.baihe-tmp", ".baihe-planted.tmp"):
        os.symlink(outside, lib / "Show" / name)
    jf.send_to_jellyfin(drama, item_id="ep1", refresh=False)
    assert outside.read_text(encoding="utf-8") == "precious"
    dest = lib / "Show" / "S01E01.eng.srt"
    assert dest.is_file() and not dest.is_symlink()


@pytest.mark.symlinks
def test_symlinked_title_folder_is_refused(setup, tmp_path):
    drama, lib = setup
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    os.symlink(elsewhere, lib / "My Drama")
    with pytest.raises(InvalidInputError):
        jf.send_to_jellyfin(drama, refresh=False)
    assert list(elsewhere.iterdir()) == []


def test_folder_send_checks_every_file_before_writing(setup):
    drama, lib = setup
    folder = db.drama_dir(drama)
    with open(os.path.join(folder, "src.mkv"), "wb") as f:
        f.write(b"video")
    db.update_drama(drama, source_video_filename="src.mkv")
    (lib / "My Drama").mkdir()
    (lib / "My Drama" / "My Drama.eng.srt").write_text("mine", encoding="utf-8")
    with pytest.raises(ConflictError):
        jf.send_to_jellyfin(drama, media="source", refresh=False)
    assert sorted(p.name for p in (lib / "My Drama").iterdir()) == ["My Drama.eng.srt"]


def test_video_is_copied_not_linked(setup):
    drama, lib = setup
    src = os.path.join(db.drama_dir(drama), "src.mkv")
    with open(src, "wb") as f:
        f.write(b"video")
    db.update_drama(drama, source_video_filename="src.mkv")
    jf.send_to_jellyfin(drama, media="source", refresh=False)
    assert os.stat(src).st_nlink == 1


def test_dubbed_media_needs_a_dubbed_video(setup):
    drama, lib = setup
    with pytest.raises(InvalidInputError):
        jf.send_to_jellyfin(drama, media="dubbed", refresh=False)
    from services import artifact_service
    path = artifact_service.output_path(drama, "dubbed_video", "voice.dub.mp4")
    with open(path, "wb") as f:
        f.write(b"dub")
    jf.send_to_jellyfin(drama, media="dubbed", refresh=False)
    assert (lib / "My Drama" / "My Drama.mp4").read_bytes() == b"dub"


def test_oversized_reply_is_refused(setup, monkeypatch):
    monkeypatch.setattr(jf, "MAX_RESPONSE_BYTES", 100)
    FakeSession.routes[("GET", "/System/Info")] = lambda p: Resp(200, raw=b"{" + b" " * 500 + b"}")
    with pytest.raises(DependencyUnavailableError):
        jf.test_connection()


def test_slow_reply_hits_the_deadline_and_is_closed(setup, monkeypatch):
    from lib import capped_body
    now = [0.0]
    monkeypatch.setattr(capped_body.time, "monotonic", lambda: now[0])

    class Slow(Resp):
        closed = False

        def iter_content(self, size):
            for chunk in super().iter_content(size):
                now[0] += jf.READ_DEADLINE + 1
                yield chunk

        def close(self):
            self.closed = True
    resp = Slow(200, raw=b"x" * 200_000)
    FakeSession.routes[("GET", "/System/Info")] = lambda p: resp
    with pytest.raises(DependencyUnavailableError):
        jf.test_connection()
    assert resp.closed


def test_reply_declaring_more_than_the_cap_is_refused_unread(setup, monkeypatch):
    monkeypatch.setattr(jf, "MAX_RESPONSE_BYTES", 100)

    class Big(Resp):
        headers = {"Content-Length": "5000"}
        read = False

        def iter_content(self, size):
            Big.read = True
            return super().iter_content(size)
    FakeSession.routes[("GET", "/System/Info")] = lambda p: Big(200, raw=b"{}")
    with pytest.raises(DependencyUnavailableError):
        jf.test_connection()
    assert Big.read is False




# --- routes -----------------------------------------------------------------

def test_routes_round_trip(local_client, setup):
    drama, lib = setup
    cfg = local_client.get("/api/jellyfin/config")
    assert cfg.status_code == 200 and KEY not in cfg.text and cfg.json()["enabled"] is True
    assert local_client.post("/api/jellyfin/test").json()["server_name"] == "Den"
    scan = local_client.post("/api/jellyfin/scan", json={"language": "en"})
    assert scan.status_code == 200 and scan.json()["missing"] == 2
    sent = local_client.post(f"/api/jellyfin/dramas/{drama}/send", json={"item_id": "ep1"})
    assert sent.status_code == 200, sent.text
    assert (lib / "Show" / "S01E01.eng.srt").is_file()
    again = local_client.post(f"/api/jellyfin/dramas/{drama}/send", json={"item_id": "ep1"})
    assert again.status_code == 409


def test_key_and_address_routes_use_the_key_write_gate(setup, isolated_db):
    drama, lib = setup
    closed = TestClient(create_app(ApiSettings()), raise_server_exceptions=False,
                        headers={"X-Baihe-Local": "1"})
    assert closed.post("/api/jellyfin/key", json={"value": KEY, "confirm": True}).status_code == 403
    assert closed.post("/api/jellyfin/key/clear", json={"confirm": True}).status_code == 403
    r = closed.post("/api/jellyfin/config", json={"server_url": "http://evil.example", "confirm": True})
    assert r.status_code == 403 and jf.get_config()["server_url"] == URL
    assert closed.post("/api/jellyfin/config", json={"enabled": False}).status_code == 200
    opened = TestClient(create_app(ApiSettings(allow_key_writes=True)), raise_server_exceptions=False,
                        headers={"X-Baihe-Local": "1"})
    assert opened.post("/api/jellyfin/key", json={"value": KEY}).status_code == 422  # no confirm
    r = opened.post("/api/jellyfin/key", json={"value": KEY, "confirm": True})
    assert r.status_code == 200 and KEY not in r.text and r.json()["key_configured"] is True
    r = opened.post("/api/jellyfin/config", json={"server_url": "http://10.0.0.5:8096", "confirm": True})
    assert r.status_code == 200 and r.json()["server_url"] == "http://10.0.0.5:8096"
    assert opened.post("/api/jellyfin/key/clear", json={"confirm": True}).json()["key_configured"] is False


def test_routes_validation(local_client, setup):
    drama, _ = setup
    assert local_client.post("/api/jellyfin/config", json={"api_key": KEY}).status_code == 422
    assert local_client.post("/api/jellyfin/config", json={"library_dir": "relative"}).status_code == 422
    assert local_client.post("/api/jellyfin/scan", json={"language": "xx"}).status_code == 422
    assert local_client.post("/api/jellyfin/dramas/99999/send", json={}).status_code == 404
    assert local_client.post(f"/api/jellyfin/dramas/{drama}/send",
                       json={"format": "exe"}).status_code == 422


def test_folder_names_fit_the_name_limit_and_skip_device_names():
    long_cjk = jf._safe_name("长" * 119)
    assert len((long_cjk + ".chi.srt").encode("utf-8")) <= 255
    assert long_cjk and "�" not in long_cjk
    assert jf._safe_name("CON") == "_CON" and jf._safe_name("nul.Season 1") == "_nul.Season 1"
    assert jf._safe_name("My Drama") == "My Drama"
    assert jf._safe_name("a" * 150) == "a" * 120


@pytest.mark.parametrize("status, expected", [
    (301, jf._REDIRECTED), (308, jf._REDIRECTED),
    (404, jf._NOT_JELLYFIN), (500, jf._SERVER_ERROR), (503, jf._SERVER_ERROR),
])
def test_each_http_failure_names_its_own_reason(setup, status, expected):
    FakeSession.routes[("GET", "/System/Info")] = lambda p: Resp(status)
    with pytest.raises(DependencyUnavailableError) as e:
        jf.test_connection()
    assert str(e.value) == expected and URL not in str(e.value)


def test_region_tagged_subtitle_language_counts_as_present(setup):
    FakeSession.routes[("GET", "/Items")] = lambda p: Resp(200, {"TotalRecordCount": 3, "Items": [
        {"Id": "a", "Name": "A", "Type": "Movie", "MediaStreams": [_stream("zh-CN")]},
        {"Id": "b", "Name": "B", "Type": "Movie", "MediaStreams": [_stream("zho")]},
        {"Id": "c", "Name": "C", "Type": "Movie", "MediaStreams": [_stream("zh_Hant")]},
    ]})
    assert jf.scan("zh")["missing"] == 0
    assert jf.scan("en")["missing"] == 3


def test_scan_lists_items_baihe_can_write_beside_first(setup, lib, monkeypatch):
    monkeypatch.setattr(jf, "MAX_REPORT_ITEMS", 2)
    elsewhere = [{"Id": f"x{i}", "Name": "X", "Type": "Movie", "Path": f"/srv/other/{i}.mkv"}
                 for i in range(3)]
    mine = {"Id": "mine", "Name": "Mine", "Type": "Movie", "Path": str(lib / "Movie" / "Movie.mp4")}
    FakeSession.routes[("GET", "/Items")] = lambda p: Resp(
        200, {"TotalRecordCount": 4, "Items": elsewhere + [mine]})
    r = jf.scan("en")
    assert [i["id"] for i in r["items"]] == ["mine", "x0"] and r["items"][0]["writable"]
    assert r["truncated"] is True and r["missing"] == 4


def test_folder_item_is_not_offered_or_written_beside(setup, lib):
    drama, _ = setup
    disc = lib / "Disc"
    (disc / "VIDEO_TS").mkdir(parents=True)
    FakeSession.routes[("GET", "/Items")] = lambda p: Resp(200, {"TotalRecordCount": 1, "Items": [
        {"Id": "dvd", "Name": "Disc", "Type": "Movie", "Path": str(disc)}]})
    assert jf.scan("en")["items"][0]["writable"] is False
    with pytest.raises(NotFoundError):
        jf.send_to_jellyfin(drama, item_id="dvd", refresh=False)
    assert sorted(p.name for p in lib.iterdir()) == ["Disc", "Movie", "Show"]


@pytest.mark.parametrize("exc, expected", [
    (PermissionError(13, "Access is denied"), jf._WRITE_DENIED),
    (OSError(28, "No space left on device"), jf._WRITE_DISK_FULL),
    (OSError(5, "I/O error"), jf._WRITE_FAILED),
])
def test_write_failure_says_why(setup, monkeypatch, exc, expected):
    drama, lib = setup

    def fail(*a, **k):
        raise exc
    monkeypatch.setattr(jf.tempfile, "mkstemp", fail)
    with pytest.raises(DependencyUnavailableError) as e:
        jf.send_to_jellyfin(drama, item_id="ep1", refresh=False)
    assert str(e.value) == expected and str(lib) not in str(e.value)


@pytest.mark.parametrize("winerror", [5, 32])
def test_a_file_held_open_on_windows_is_not_called_a_rights_problem(setup, monkeypatch, winerror):
    drama, _ = setup
    held = PermissionError(13, "Access is denied")
    held.winerror = winerror

    def fail(*a, **k):
        raise held
    monkeypatch.setattr(jf.os, "replace", fail)
    with pytest.raises(DependencyUnavailableError) as e:
        jf.send_to_jellyfin(drama, item_id="ep1", refresh=False)
    assert str(e.value) == jf._WRITE_FAILED


def test_transcoding_video_reads_sessions_with_a_short_timeout(setup, monkeypatch):
    seen = []
    real = jf.http.request

    def spy(*a, **kw):
        seen.append((kw["timeout"], kw["deadline"]))
        return real(*a, **kw)
    monkeypatch.setattr(jf.http, "request", spy)
    sessions = [{"UserName": "Alex Example"},
                {"NowPlayingItem": {"Name": "Movie"}, "TranscodingInfo": {"IsVideoDirect": False, "VideoCodec": "h264",
                                     "HardwareAccelerationType": "nvenc"}}]
    FakeSession.routes[("GET", "/Sessions")] = lambda p: Resp(200, sessions)
    assert jf.transcoding_video() is True
    assert seen == [(jf.SESSIONS_TIMEOUT, jf.SESSIONS_DEADLINE)]
    assert FakeSession.calls[-1][3]["Authorization"] == f'MediaBrowser Token="{KEY}"'


def test_transcoding_video_ignores_direct_play_and_remux(setup):
    sessions = [{"NowPlayingItem": {"Name": "Movie"}},
                {"TranscodingInfo": {"IsVideoDirect": True, "IsAudioDirect": False}}]
    FakeSession.routes[("GET", "/Sessions")] = lambda p: Resp(200, sessions)
    assert jf.transcoding_video() is False
    FakeSession.routes[("GET", "/Sessions")] = lambda p: Resp(200, [])
    assert jf.transcoding_video() is False


def test_transcoding_video_fails_closed_with_fixed_text(setup):
    FakeSession.routes[("GET", "/Sessions")] = lambda p: Resp(200, {"not": "a list"})
    with pytest.raises(DependencyUnavailableError):
        jf.transcoding_video()
    FakeSession.routes[("GET", "/Sessions")] = lambda p: Resp(401)
    with pytest.raises(DependencyUnavailableError) as e:
        jf.transcoding_video()
    assert KEY not in str(e.value) and URL not in str(e.value)
    jf.set_config(enabled=False)
    with pytest.raises(ConflictError):
        jf.transcoding_video()


def test_transcoding_video_ignores_audio_only_and_software_transcodes(setup):
    music = {"IsVideoDirect": False, "IsAudioDirect": False, "VideoCodec": None,
             "AudioCodec": "aac", "HardwareAccelerationType": "nvenc"}
    software = {"IsVideoDirect": False, "VideoCodec": "h264", "HardwareAccelerationType": "none"}
    older_server = {"IsVideoDirect": False, "VideoCodec": "h264"}
    for info in (music, software, older_server):
        FakeSession.routes[("GET", "/Sessions")] = lambda p, info=info: Resp(
            200, [{"TranscodingInfo": info}])
        assert jf.transcoding_video() is False


def test_transcoding_video_ignores_a_server_on_another_machine(setup, monkeypatch):
    monkeypatch.setattr(jf.socket, "getaddrinfo",
                        lambda host, port, **kw: [(2, 1, 6, "", (
                            "192.168.1.20" if host == "192.168.1.20" else "192.168.1.30", port))])
    FakeSession.routes[("GET", "/Sessions")] = lambda p: Resp(200, [{"TranscodingInfo": {
        "IsVideoDirect": False, "VideoCodec": "h264", "HardwareAccelerationType": "nvenc"}}])
    assert jf.transcoding_video() is False
    assert not [c for c in FakeSession.calls if c[1] == "/Sessions"]


def test_transcoding_video_failures_are_logged_at_debug_only(setup, caplog):
    FakeSession.routes[("GET", "/Sessions")] = lambda p: Resp(500)
    with caplog.at_level("INFO", logger=jf.log.name):
        with pytest.raises(DependencyUnavailableError):
            jf.transcoding_video()
    assert not [r for r in caplog.records if r.levelno >= 20]
