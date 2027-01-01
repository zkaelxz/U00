"""
Route batch 2B (M4): the Reader API over services/reader_service.py.

Fully mocked: no network, no models, no real LLM. Engines are faked by
patching translate_service.resolve_api_key / engine_registry.get_engine
and the story/wiki/QA helpers the service calls.
"""
import os
import time
from urllib.parse import quote

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

import db
from api import auth as api_auth
from api.api_config import ApiSettings
from api.server import create_app
from core import Line
from services import auth_service, reader_service
from tests.api_helpers import loopback_client

BASE = "/api/reader/dramas"
REMOTE = "https://baihe.example.com"



@pytest.fixture
def client(isolated_db):
    return loopback_client(create_app(ApiSettings()))


def _lines(n, zh="你好", en="Hello"):
    return [Line(idx=i, start=float(i), end=float(i + 1), zh=f"{zh}{i}",
                 en=f"{en} {i}" if en else "") for i in range(n)]


@pytest.fixture
def drama(isolated_db):
    did = db.create_drama(title_en="Story", source_language="zh")
    db.save_lines(did, _lines(10))
    return did


class _FakeEngine:
    supports_reference = True
    model = "fake"


@pytest.fixture
def fake_engine(monkeypatch):
    from services import translate_service
    from engine_backends import engine_registry
    monkeypatch.setattr(translate_service, "resolve_api_key", lambda name, env_path=None: "k")
    monkeypatch.setattr(engine_registry, "get_engine", lambda *a, **k: _FakeEngine())


def _code(r):
    return r.json()["error"]["code"]


# Every route with a body/query that passes validation, so an unknown drama
# is the only reason to fail.
ROUTES = [
    ("GET", "/page", None),
    ("GET", "/page.html", None),
    ("GET", "/overview", None),
    ("POST", "/progress", {"page": 1}),
    ("GET", "/watch-position", None),
    ("POST", "/watch-position", {"seconds": 5}),
    ("GET", "/notes", None),
    ("POST", "/notes", {"notes": "x"}),
    ("GET", "/media", None),
    ("GET", "/bookmarks", None),
    ("POST", "/bookmarks", {"at_seconds": 1}),
    ("PATCH", "/bookmarks/{bookmark_id}", {"note": "x"}),
    ("DELETE", "/bookmarks/{bookmark_id}", None),
    ("GET", "/captions/Source", None),
    ("GET", "/ear-marks", None),
    ("POST", "/ear-marks", {}),
    ("POST", "/lookup", {"page": 1}),
    ("GET", "/lines/1/study", None),
    ("GET", "/vocab", None),
    ("POST", "/vocab/rich", {"words": ["猫"]}),
    ("GET", "/vocab/export.csv", None),
    ("GET", "/vocab/export.apkg", None),
    ("POST", "/story/who", {"name": "A"}),
    ("POST", "/story/explain", {"phrase": "A"}),
    ("POST", "/story/recap", {"page": 1}),
    ("POST", "/story/relationships", {}),
    ("GET", "/wiki", None),
    ("POST", "/wiki/update", {}),
    ("POST", "/wiki/clear", {"confirm": True}),
    ("GET", "/wiki/export.md", None),
    ("POST", "/ask", {"question": "Who?"}),
]
LLM_ROUTES = [(p, b) for m, p, b in ROUTES
              if p.startswith("/story/") or p in ("/wiki/update", "/ask")]


def _call(c, method, path, body, **kw):
    path = path.replace("{bookmark_id}", "1")
    if method == "GET":
        return c.get(path, **kw)
    if method == "DELETE":
        return c.delete(path, **kw)
    if method == "PATCH":
        return c.patch(path, json=body, **kw)
    return c.post(path, json=body, **kw)


def test_every_reader_route_is_covered():
    app = create_app(ApiSettings())
    paths = {(sorted(m)[0], p[len(BASE) + len("/{drama_id}"):])
             for _r, p, m, _d in api_auth.iter_route_declarations(app) if p.startswith(BASE)}
    listed = {(m, p.replace("/Source", "/{track}").replace("/English", "/{track}").replace("/lines/1/", "/lines/{line_id}/"))
              for m, p, _b in ROUTES}
    assert paths == listed


@pytest.mark.parametrize("method,path,body", ROUTES)
def test_unknown_drama_is_404(client, method, path, body, fake_engine):
    r = _call(client, method, f"{BASE}/99999{path}", body)
    assert r.status_code == 404 and _code(r) == "not_found"


# --- reads, progress, notes ------------------------------------------------

def test_overview_progress_and_notes(client, drama):
    r = client.get(f"{BASE}/{drama}/overview")
    assert r.status_code == 200
    assert r.json()["line_count"] == 10 and r.json()["last_page"] == 1
    r = client.post(f"{BASE}/{drama}/progress", json={"page": 1, "chapter_size": 10})
    assert r.status_code == 200 and r.json()["last_line_idx"] == 9
    assert client.get(f"{BASE}/{drama}/overview").json()["last_line_idx"] == 9
    # past the last page, chapter_size out of range, unknown field
    assert client.post(f"{BASE}/{drama}/progress", json={"page": 2, "chapter_size": 10}).status_code == 422
    assert client.post(f"{BASE}/{drama}/progress", json={"page": 1, "chapter_size": 5}).status_code == 422
    assert client.post(f"{BASE}/{drama}/progress", json={"page": 1, "x": 1}).status_code == 422

    assert client.post(f"{BASE}/{drama}/notes", json={"notes": "mine"}).json()["notes"] == "mine"
    assert client.get(f"{BASE}/{drama}/notes").json() == {"drama_id": drama, "notes": "mine"}
    assert client.post(f"{BASE}/{drama}/notes",
                       json={"notes": "x" * 100_001}).status_code == 422


def test_an_older_page_save_keeps_the_newer_place(client, isolated_db):
    did = isolated_db.create_drama(title_en="N", media_type="audio_drama")
    isolated_db.save_lines(did, [Line(idx=i, start=i, end=i + 1, zh="字") for i in range(25)])
    url = f"{BASE}/{did}/progress"
    client.post(url, json={"page": 3, "chapter_size": 10, "at_ms": 2000})
    late = client.post(url, json={"page": 1, "chapter_size": 10, "at_ms": 1000})
    # The answer is about the page asked for (the Reader takes its last line from it); the stored place is not.
    assert late.status_code == 200 and (late.json()["last_page"], late.json()["last_line_idx"]) == (1, 9)
    assert client.get(f"{BASE}/{did}/overview").json()["last_page"] == 3
    assert client.post(url, json={"page": 1, "at_ms": -1}).status_code == 422


def test_an_older_watch_save_keeps_the_newer_place(client, drama):
    url = f"{BASE}/{drama}/watch-position"
    client.post(url, json={"seconds": 300, "at_ms": 2000})
    assert client.post(url, json={"seconds": 20, "at_ms": 1000}).json()["seconds"] == 300
    assert client.post(url, json={"seconds": 20, "at_ms": 3000}).json()["seconds"] == 20
    assert client.post(url, json={"seconds": 20, "at_ms": 1.5}).status_code == 422


@pytest.mark.parametrize("skew_ms", [-600_000, 600_000])
def test_a_device_with_a_wrong_clock_still_saves_and_a_stale_tab_on_it_does_not(client, drama, skew_ms):
    url = f"{BASE}/{drama}/watch-position"
    now = int(time.time() * 1000)
    device = now + skew_ms
    client.post(url, json={"seconds": 300, "at_ms": now - 60_000, "sent_at_ms": now})
    stale = client.post(url, json={"seconds": 20, "at_ms": device - 120_000, "sent_at_ms": device})
    assert stale.json()["seconds"] == 300
    assert client.post(url, json={"seconds": 40, "at_ms": device, "sent_at_ms": device}).json()["seconds"] == 40


def test_a_request_held_up_on_the_way_does_not_count_as_newer(client, drama):
    url = f"{BASE}/{drama}/watch-position"
    now = int(time.time() * 1000)
    client.post(url, json={"seconds": 300, "at_ms": now - 5_000, "sent_at_ms": now - 5_000})
    late = client.post(url, json={"seconds": 20, "at_ms": now - 20_000, "sent_at_ms": now - 20_000})
    assert late.json()["seconds"] == 300


def test_progress_on_drama_without_lines_is_404(client, isolated_db):
    did = db.create_drama(title_en="Empty", source_language="zh")
    assert client.post(f"{BASE}/{did}/progress", json={"page": 1}).status_code == 404


# --- captions and media ------------------------------------------------------

def test_caption_track_is_vtt_and_absent_track_404(client, isolated_db):
    did = db.create_drama(title_en="Src only", source_language="zh")
    db.save_lines(did, _lines(3, en=""))
    r = client.get(f"{BASE}/{did}/captions/Source")
    assert r.status_code == 200
    assert r.headers["content-type"] == "text/vtt; charset=utf-8"
    assert r.text.startswith("WEBVTT") and "你好0" in r.text
    assert "content-disposition" not in r.headers
    assert client.get(f"{BASE}/{did}/captions/English").status_code == 404
    assert client.get(f"{BASE}/{did}/captions/Bilingual").status_code == 404
    assert client.get(f"{BASE}/{did}/captions/French").status_code == 422


def test_media_availability_no_paths(client, drama):
    folder = db.drama_dir(drama)
    with open(os.path.join(folder, "source.mp4"), "wb") as f:
        f.write(b"x")
    db.update_drama(drama, source_video_filename="source.mp4")
    r = client.get(f"{BASE}/{drama}/media")
    assert r.status_code == 200
    assert r.json() == {"drama_id": drama, "original": "video", "narration": False,
                        "caption_tracks": ["Source", "English", "Bilingual"],
                        "captions_overlay": True, "external_video": None}
    assert "source.mp4" not in r.text and folder not in r.text


# --- lookup and vocab ----------------------------------------------------------

@pytest.fixture
def lookup_drama(isolated_db, monkeypatch):
    from novel import dictionary
    import segment
    monkeypatch.setattr(segment, "segment_and_annotate",
                        lambda text, language, chinese_script="simplified":
                        [(w, "") for w in text.split(" ")])
    monkeypatch.setattr(dictionary, "lookup_cedict",
                        lambda w: {"word": w, "pinyin": "māo", "definitions": ["cat"]}
                        if w == "猫" else None)
    did = db.create_drama(title_en="L", source_language="zh")
    db.save_lines(did, [Line(idx=0, start=0.0, end=1.0, zh="猫 狗 鸟", en="")])
    return did


def test_lookup_without_llm_makes_no_llm_call(client, lookup_drama, monkeypatch):
    from engine_backends import engine_registry, llm_tasks
    monkeypatch.setattr(llm_tasks, "call_llm_json",
                        lambda *a, **k: pytest.fail("no LLM call without use_llm"))
    monkeypatch.setattr(engine_registry, "get_engine",
                        lambda *a, **k: pytest.fail("no engine without use_llm"))
    r = client.post(f"{BASE}/{lookup_drama}/lookup", json={"page": 1, "use_llm": False})
    assert r.status_code == 200
    assert r.json()["definitions"] == {"猫": {"reading": "māo", "definitions": ["cat"]}}
    assert r.json()["saved"] == 1
    assert [w["word"] for w in client.get(f"{BASE}/{lookup_drama}/vocab").json()["words"]] == ["猫"]


def test_lookup_with_llm_matches_by_id(client, lookup_drama, fake_engine, monkeypatch):
    from engine_backends import llm_tasks
    monkeypatch.setattr(llm_tasks, "call_llm_json", lambda *a, **k:
                        '{"2": {"reading": "niǎo", "definitions": ["bird"]}}')
    r = client.post(f"{BASE}/{lookup_drama}/lookup",
                    json={"page": 1, "use_llm": True, "engine": "ollama"})
    assert r.status_code == 200
    defs = r.json()["definitions"]
    assert defs["鸟"] == {"reading": "niǎo", "definitions": ["bird"]} and "狗" not in defs


def test_lookup_validation(client, lookup_drama):
    assert client.post(f"{BASE}/{lookup_drama}/lookup", json={"page": 0}).status_code == 422
    assert client.post(f"{BASE}/{lookup_drama}/lookup",
                       json={"page": 1, "model": "m" * 101}).status_code == 422
    assert client.post(f"{BASE}/{lookup_drama}/lookup",
                       json={"page": 1, "use_llm": "yes"}).status_code == 422


def _vocab_drama(title_en=None, title_zh=None):
    did = db.create_drama(title_en=title_en, title_zh=title_zh, source_language="zh")
    db.save_lines(did, [Line(idx=0, start=0.0, end=1.0, zh="我有一只猫", en="I have a cat")])
    db.save_vocab_lookup(did, "猫", "māo", ["cat"], "zh", 0)
    db.save_vocab_lookup(did, "有", "yǒu", ["to have"], "zh", 0)
    return did


def test_vocab_list_and_rich_queue(client, isolated_db):
    did = _vocab_drama(title_en="V")
    r = client.post(f"{BASE}/{did}/vocab/rich", json={"words": ["猫"]})
    assert r.status_code == 200 and r.json()["rich_count"] == 1
    body = client.get(f"{BASE}/{did}/vocab", params={"rich_only": True}).json()
    assert [w["word"] for w in body["words"]] == ["猫"] and body["words"][0]["export_rich"] is True
    assert client.get(f"{BASE}/{did}/vocab").json()["count"] == 2
    assert client.post(f"{BASE}/{did}/vocab/rich", json={"words": []}).status_code == 422
    assert client.post(f"{BASE}/{did}/vocab/rich",
                       json={"words": ["x"] * 501}).status_code == 422


def test_rich_queue_cross_drama_is_404(client, isolated_db):
    a = _vocab_drama(title_en="A")
    b = db.create_drama(title_en="B", source_language="zh")
    db.save_vocab_lookup(b, "狗", "gǒu", ["dog"], "zh", 0)
    r = client.post(f"{BASE}/{a}/vocab/rich", json={"words": ["狗"]})
    assert r.status_code == 404
    assert not db.list_vocab_lookups(b, rich_only=True)


def test_vocab_csv_chinese_title_gets_ascii_filename(client, isolated_db):
    did = _vocab_drama(title_zh="白鹤之恋")
    r = client.get(f"{BASE}/{did}/vocab/export.csv")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    cd = r.headers["content-disposition"]
    assert cd.startswith('attachment; filename="')
    assert "filename*=UTF-8''" + quote("白鹤之恋 - vocabulary.csv") in cd
    cd.encode("ascii")
    assert "猫 (māo)" in r.text


def test_vocab_downloads_survive_a_hostile_title(client, isolated_db):
    did = _vocab_drama(title_en='A"b\r\nX-Evil: 1\u202e\u00e9')
    r = client.get(f"{BASE}/{did}/vocab/export.csv")
    cd = r.headers["content-disposition"]
    assert r.status_code == 200 and "X-Evil" not in r.headers
    assert "\r" not in cd and "\n" not in cd and "\u202e" not in cd
    assert cd.startswith('attachment; filename="A bX-Evil 1')
    assert quote("é") in cd


def test_vocab_csv_empty_is_404(client, drama):
    assert client.get(f"{BASE}/{drama}/vocab/export.csv").status_code == 404


def test_apkg_without_genanki_is_503(client, isolated_db, monkeypatch):
    did = _vocab_drama(title_zh="白鹤")
    from novel import vocab_export

    def missing(*a, **k):
        raise ImportError("No module named genanki at /home/secret/site-packages")
    monkeypatch.setattr(vocab_export, "export_vocab_apkg", missing)
    r = client.get(f"{BASE}/{did}/vocab/export.apkg")
    assert r.status_code == 503 and _code(r) == "dependency_unavailable"
    assert "/home/secret" not in r.text
    assert "Diagnostics" in r.text and "pip install" not in r.text


def test_apkg_with_genanki(client, isolated_db):
    pytest.importorskip("genanki")
    did = _vocab_drama(title_zh="白鹤")
    r = client.get(f"{BASE}/{did}/vocab/export.apkg")
    assert r.status_code == 200 and r.content[:2] == b"PK"
    assert r.headers["content-disposition"] == (
        'attachment; filename="Anki deck.apkg"; '
        f"filename*=UTF-8''{quote('白鹤 - Anki deck.apkg')}")
    assert client.get(f"{BASE}/{did}/vocab/export.apkg",
                      params={"rich": True}).status_code == 404   # nothing queued yet
    client.post(f"{BASE}/{did}/vocab/rich", json={"words": ["猫"]})
    r = client.get(f"{BASE}/{did}/vocab/export.apkg", params={"rich": True})
    assert r.status_code == 200
    assert r.headers["content-disposition"] == \
        ('attachment; filename="Anki deck with sentences.apkg"; '
         f"filename*=UTF-8''{quote('白鹤 - Anki deck with sentences.apkg')}")


# --- story tools, wiki, Q&A --------------------------------------------------

def test_story_tools(client, drama, fake_engine, monkeypatch):
    from story import story_context
    seen = {}
    monkeypatch.setattr(story_context, "who_is_character",
                        lambda name, lines, meta, eng: seen.setdefault("n", len(lines)) and "A hero")
    r = client.post(f"{BASE}/{drama}/story/who", json={"name": "沈清疑", "up_to_line_idx": 3})
    assert r.status_code == 200 and r.json() == {"drama_id": drama, "answer": "A hero"}
    assert seen["n"] == 4
    monkeypatch.setattr(story_context, "explain_reference",
                        lambda p, lines, eng, source_language="zh": f"{p}/{len(lines)}")
    assert client.post(f"{BASE}/{drama}/story/explain",
                       json={"phrase": "一石二鸟"}).json()["answer"] == "一石二鸟/10"
    monkeypatch.setattr(story_context, "summarize_section",
                        lambda lines, eng, section_label="": f"{len(lines)} {section_label}")
    assert client.post(f"{BASE}/{drama}/story/recap",
                       json={"page": 1, "chapter_size": 10}).json()["summary"] == "10 up to page 1"
    monkeypatch.setattr(story_context, "build_relationship_map", lambda lines, eng: {
        "characters": [{"name": "A", "role": "lead", "description": "d"}], "relationships": []})
    r = client.post(f"{BASE}/{drama}/story/relationships", json={})
    assert r.status_code == 200 and r.json()["characters"][0]["name"] == "A"
    assert "A" in r.json()["mermaid"]
    # validation
    assert client.post(f"{BASE}/{drama}/story/who", json={"name": ""}).status_code == 422
    assert client.post(f"{BASE}/{drama}/story/who", json={"name": "  "}).status_code == 422
    assert client.post(f"{BASE}/{drama}/story/who",
                       json={"name": "A", "up_to_line_idx": -1}).status_code == 422


def test_engine_error_is_redacted(client, drama, fake_engine, monkeypatch):
    from story import story_context
    secret = "sk-ant-api03-" + "A" * 40

    def boom(*a, **k):
        raise RuntimeError(f"bad key {secret} at /home/user/secret/file.py")
    monkeypatch.setattr(story_context, "who_is_character", boom)
    r = client.post(f"{BASE}/{drama}/story/who", json={"name": "A"})
    assert r.status_code == 503
    assert secret not in r.text and "/home/user/secret" not in r.text


def test_no_key_is_503(client, drama, monkeypatch):
    from services import translate_service
    monkeypatch.setattr(translate_service, "resolve_api_key", lambda name, env_path=None: None)
    r = client.post(f"{BASE}/{drama}/ask", json={"question": "Q?", "engine": "claude"})
    assert r.status_code == 503


def test_wiki_update_list_export_clear(client, drama, fake_engine, monkeypatch):
    from story import universe_wiki

    def fake_extract(lines, eng, up_to, meta, existing_entries=None):
        return [{"entry_type": "character", "name": "Early", "description": "e",
                 "first_seen_line_idx": 1, "known_through_line_idx": up_to},
                {"entry_type": "place", "name": "Late", "first_seen_line_idx": 8,
                 "known_through_line_idx": up_to}]
    monkeypatch.setattr(universe_wiki, "extract_wiki_entries", fake_extract)
    r = client.post(f"{BASE}/{drama}/wiki/update", json={"up_to_line_idx": 9})
    assert r.status_code == 200 and r.json()["updated"] == 2
    shown = client.get(f"{BASE}/{drama}/wiki", params={"up_to_line_idx": 3}).json()["entries"]
    assert [e["name"] for e in shown] == ["Early"]
    assert client.get(f"{BASE}/{drama}/wiki", params={"entry_type": "spaceship"}).status_code == 422
    r = client.get(f"{BASE}/{drama}/wiki/export.md", params={"up_to_line_idx": 3})
    assert r.status_code == 200 and "Early" in r.text and "Late" not in r.text
    assert r.headers["content-type"].startswith("text/markdown")
    assert r.headers["content-disposition"] == \
        'attachment; filename="Story - universe wiki.md"; ' \
        "filename*=UTF-8''Story%20-%20universe%20wiki.md"

    # clear: no confirm -> 422 and entries kept
    for body in ({}, {"confirm": False}, {"confirm": "true"}):
        r = client.post(f"{BASE}/{drama}/wiki/clear", json=body)
        assert r.status_code == 422
        assert len(client.get(f"{BASE}/{drama}/wiki").json()["entries"]) == 2
    r = client.post(f"{BASE}/{drama}/wiki/clear", json={"confirm": True})
    assert r.status_code == 200 and r.json() == {"drama_id": drama, "cleared": True}
    assert client.get(f"{BASE}/{drama}/wiki").json()["entries"] == []


def test_ask_passes_history_and_validates(client, drama, fake_engine, monkeypatch):
    from story import qa
    got = {}

    def fake(q, lines, meta, eng, chat_history=None, usage_cb=None):
        got.update(q=q, h=chat_history)
        return "answer"
    monkeypatch.setattr(qa, "ask_about_drama", fake)
    hist = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "yo"}]
    r = client.post(f"{BASE}/{drama}/ask", json={"question": "Who?", "chat_history": hist})
    assert r.status_code == 200 and r.json()["answer"] == "answer"
    assert got == {"q": "Who?", "h": hist}
    bad = [
        {"question": "x" * 2001},
        {"question": "Q", "chat_history": [{"role": "system", "content": "x"}]},
        {"question": "Q", "chat_history": [{"role": "user", "content": "x", "extra": 1}]},
        {"question": "Q", "chat_history": [{"role": "user", "content": "x"}] * 41},
        {"question": "Q", "chat_history": [{"role": "user", "content": "x" * 20_000}] * 6},
    ]
    for body in bad:
        assert client.post(f"{BASE}/{drama}/ask", json=body).status_code == 422


# --- no paths or secrets anywhere ------------------------------------------------

def test_no_path_in_any_body_or_header(client, isolated_db, fake_engine, monkeypatch):
    did = _vocab_drama(title_en="P")
    folder = db.drama_dir(did)
    with open(os.path.join(folder, "audio.wav"), "wb") as f:
        f.write(b"x")
    db.update_drama(did, audio_filename="audio.wav")
    db.upsert_wiki_entry(did, "character", "A", description="d", first_seen_line_idx=0)
    from story import qa
    from story import story_context
    from story import universe_wiki
    monkeypatch.setattr(story_context, "who_is_character", lambda *a, **k: "x")
    monkeypatch.setattr(story_context, "explain_reference", lambda *a, **k: "x")
    monkeypatch.setattr(story_context, "summarize_section", lambda *a, **k: "x")
    monkeypatch.setattr(story_context, "build_relationship_map", lambda *a, **k: {})
    monkeypatch.setattr(universe_wiki, "extract_wiki_entries", lambda *a, **k: [])
    monkeypatch.setattr(qa, "ask_about_drama", lambda *a, **k: "x")
    from novel import dictionary
    import segment
    monkeypatch.setattr(segment, "segment_and_annotate", lambda text, language, chinese_script="": [])
    monkeypatch.setattr(dictionary, "lookup_cedict", lambda w: None)
    monkeypatch.setattr(reader_service.reader, "build_reader_html", lambda *a, **k: "<html></html>")
    needles = [folder, os.path.realpath(folder), db.LIBRARY_DIR, "audio.wav"]
    for method, path, body in ROUTES:
        if path == "/vocab/export.apkg":
            continue   # optional dependency; covered above
        if path == "/wiki/clear":
            continue   # would empty the data the other routes read
        r = _call(client, method, f"{BASE}/{did}{path}", body)
        assert r.status_code == 200, (path, r.status_code, r.text)
        blob = (r.text if not path.endswith(".apkg") else "") + str(dict(r.headers))
        for n in needles:
            assert n not in blob, (path, n)


# --- auth on: household user, CSRF ----------------------------------------------

def _remote(app):
    return TestClient(app, base_url=REMOTE, raise_server_exceptions=False)


def _session(email, perms=None):
    u = auth_service.add_user(email)
    if perms is not None:  # replace the household defaults with exactly these
        for p in auth_service.HOUSEHOLD_DEFAULT_PERMISSIONS:
            if p not in perms:
                auth_service.revoke_permission(u["id"], p)
        for p in perms:
            if p not in auth_service.HOUSEHOLD_DEFAULT_PERMISSIONS:
                auth_service.grant_permission(u["id"], p)
    return auth_service.create_session(u["id"])


def _h(session, csrf=True):
    h = {"Cookie": f"{api_auth.COOKIE_NAME}={session['session_token']}"}
    if csrf:
        h[api_auth.CSRF_HEADER] = session["csrf_token"]
    return h


@pytest.fixture
def on_client(isolated_db):
    return _remote(create_app(ApiSettings(auth_mode="on")))


def test_auth_on_401_without_session(on_client):
    for method, path, body in ROUTES:
        r = _call(on_client, method, f"{BASE}/1{path}", body)
        assert r.status_code == 401, path


def _engine_used(monkeypatch):
    """Records the engine a Reader call builds, then stops it there (409)."""
    from lib.errors import ConflictError
    from services import reader_service
    seen = []

    def stop(engine_name=None, model=None):
        seen.append(engine_name)
        raise ConflictError("stop here")
    monkeypatch.setattr(reader_service, "llm_engine", stop)
    return seen


@pytest.mark.parametrize("path,body", LLM_ROUTES)
def test_household_llm_routes_free_engines_only(on_client, drama, path, body, monkeypatch):
    s = _session("kid@example.com")
    seen = _engine_used(monkeypatch)
    # The engine gate runs after the B2 path guard, so it needs a real drama.
    real = f"{BASE}/{drama}{path}"
    # Omitted: the default (Claude) is one this account may not use, so it runs on Ollama
    # (owner decision 2026-11-24: settings for members are chosen for them).
    assert on_client.post(real, json=body, headers=_h(s)).status_code == 409
    assert seen == ["ollama"]
    assert on_client.post(real, json={**body, "engine": "claude"},
                          headers=_h(s)).status_code == 403
    url = f"{BASE}/99999{path}"
    r = on_client.post(url, json={**body, "engine": "ollama"}, headers=_h(s))
    assert r.status_code == 404   # past auth; unknown drama


@pytest.mark.parametrize("path,body", LLM_ROUTES)
def test_engines_paid_allows_claude(on_client, path, body):
    s = _session("paid@example.com", perms=list(auth_service.HOUSEHOLD_DEFAULT_PERMISSIONS)
                 + ["engines.paid"])
    r = on_client.post(f"{BASE}/99999{path}", json={**body, "engine": "claude"}, headers=_h(s))
    assert r.status_code == 404
    r = on_client.post(f"{BASE}/99999{path}", json=body, headers=_h(s))
    assert r.status_code == 404


def test_household_lookup(on_client, drama, monkeypatch):
    from services import reader_service
    seen = {}

    def lookup(drama_id, page, chapter_size, use_llm=False, engine_name=None, model=None):
        seen.update(engine=engine_name)
        return {"items": []}
    monkeypatch.setattr(reader_service, "lookup_page_definitions", lookup)
    s = _session("kid@example.com")
    url = f"{BASE}/99999/lookup"
    real = f"{BASE}/{drama}/lookup"
    assert on_client.post(url, json={"page": 1}, headers=_h(s)).status_code == 404
    # Omitted: runs on Ollama, not the Claude default this account may not use.
    on_client.post(real, json={"page": 1, "use_llm": True}, headers=_h(s))
    assert seen == {"engine": "ollama"}
    assert on_client.post(real, json={"page": 1, "use_llm": True, "engine": "claude"},
                          headers=_h(s)).status_code == 403
    assert on_client.post(url, json={"page": 1, "use_llm": True, "engine": "ollama"},
                          headers=_h(s)).status_code == 404


def test_lookup_llm_needs_jobs_start(on_client, drama):
    s = _session("editor@example.com", perms=["library.read", "lines.read", "lines.edit",
                                              "engines.paid"])
    # A missing drama is a 404 before anything else (auth B2 path guard).
    missing = f"{BASE}/99999/lookup"
    assert on_client.post(missing, json={"page": 1}, headers=_h(s)).status_code == 404
    url = f"{BASE}/{drama}/lookup"
    assert on_client.post(url, json={"page": 1, "use_llm": True, "engine": "ollama"},
                          headers=_h(s)).status_code == 403


def test_permissions_per_route(on_client, drama):
    reader_only = _session("reader@example.com", perms=["library.read"])
    lines_read = _session("lr@example.com", perms=["library.read", "lines.read"])
    # library.read reads
    for path in ("/overview", "/notes", "/media", "/vocab", "/wiki"):
        assert on_client.get(f"{BASE}/{drama}{path}", headers=_h(reader_only)).status_code == 200
    # lines.read: the page (it carries line text), captions, exports
    for path in ("/page", "/page.html", "/captions/Source", "/wiki/export.md"):
        assert on_client.get(f"{BASE}/{drama}{path}", headers=_h(reader_only)).status_code == 403
        assert on_client.get(f"{BASE}/{drama}{path}", headers=_h(lines_read)).status_code == 200
    for path in ("/vocab/export.csv", "/vocab/export.apkg"):
        assert on_client.get(f"{BASE}/{drama}{path}", headers=_h(reader_only)).status_code == 403
    # lines.edit writes
    for path, body in (("/progress", {"page": 1}), ("/notes", {"notes": "n"}),
                       ("/vocab/rich", {"words": ["x"]}), ("/wiki/clear", {"confirm": True}),
                       ("/lookup", {"page": 1})):
        assert on_client.post(f"{BASE}/{drama}{path}", json=body,
                              headers=_h(lines_read)).status_code == 403
    household = _session("kid@example.com")
    assert on_client.post(f"{BASE}/{drama}/notes", json={"notes": "n"},
                          headers=_h(household)).status_code == 200
    # jobs.start for LLM routes, even with engines.paid
    no_jobs = _session("nojobs@example.com", perms=["library.read", "lines.read", "lines.edit",
                                                    "engines.paid"])
    for path, body in LLM_ROUTES:
        assert on_client.post(f"{BASE}/{drama}{path}", json={**body, "engine": "ollama"},
                              headers=_h(no_jobs)).status_code == 403


@pytest.mark.parametrize("path,body", [(p, b) for m, p, b in ROUTES if m == "POST"])
def test_posts_need_csrf(on_client, path, body):
    s = _session("kid@example.com")
    url = f"{BASE}/99999{path}"
    payload = {**body, "engine": "ollama"} if (path, body) in LLM_ROUTES else body
    assert on_client.post(url, json=payload, headers=_h(s, csrf=False)).status_code == 403
    bad = {**_h(s, csrf=False), api_auth.CSRF_HEADER: "nope"}
    assert on_client.post(url, json=payload, headers=bad).status_code == 403
    assert on_client.post(url, json=payload, headers=_h(s)).status_code == 404


# --- security review M1: concurrency caps and per-request bounds -------------

from api.routers import reader_routes  # noqa: E402


@pytest.fixture
def qa_fake(monkeypatch):
    from story import qa
    monkeypatch.setattr(qa, "ask_about_drama", lambda *a, **k: "answer")


def test_global_cap_gives_429(client, drama, fake_engine, qa_fake):
    for _ in range(reader_routes.LLM_MAX_IN_FLIGHT):
        assert reader_routes.SLOTS.acquire(blocking=False)
    try:
        r = client.post(f"{BASE}/{drama}/ask", json={"question": "Q?"})
        assert r.status_code == 429 and _code(r) == "rate_limited"
        r = client.post(f"{BASE}/{drama}/lookup", json={"page": 1, "use_llm": True})
        assert r.status_code == 429
    finally:
        for _ in range(reader_routes.LLM_MAX_IN_FLIGHT):
            reader_routes.SLOTS.release()
    assert client.post(f"{BASE}/{drama}/ask", json={"question": "Q?"}).status_code == 200


def test_per_caller_cap_gives_429(client, drama, fake_engine, qa_fake):
    with reader_routes.ACTIVE_LOCK:
        reader_routes.ACTIVE_CALLERS.add("local")
    try:
        r = client.post(f"{BASE}/{drama}/story/who", json={"name": "A"})
        assert r.status_code == 429
    finally:
        with reader_routes.ACTIVE_LOCK:
            reader_routes.ACTIVE_CALLERS.discard("local")
    # another caller's running request doesn't block this one
    with reader_routes.ACTIVE_LOCK:
        reader_routes.ACTIVE_CALLERS.add("user:999")
    try:
        assert client.post(f"{BASE}/{drama}/ask", json={"question": "Q?"}).status_code == 200
    finally:
        with reader_routes.ACTIVE_LOCK:
            reader_routes.ACTIVE_CALLERS.discard("user:999")


def test_concurrent_request_from_same_caller_is_429(client, drama, fake_engine, monkeypatch):
    import threading
    from story import qa
    started, release = threading.Event(), threading.Event()

    def slow(*a, **k):
        started.set()
        release.wait(10)
        return "slow"
    monkeypatch.setattr(qa, "ask_about_drama", slow)
    result = {}
    t = threading.Thread(target=lambda: result.update(
        r=client.post(f"{BASE}/{drama}/ask", json={"question": "Q?"})))
    t.start()
    try:
        assert started.wait(10)
        assert client.post(f"{BASE}/{drama}/ask", json={"question": "Q?"}).status_code == 429
    finally:
        release.set()
        t.join(10)
    assert result["r"].status_code == 200
    assert not reader_routes.ACTIVE_CALLERS


def test_slot_released_after_exception(client, drama, fake_engine, monkeypatch):
    from story import qa

    def boom(*a, **k):
        raise RuntimeError("engine fell over")
    monkeypatch.setattr(qa, "ask_about_drama", boom)
    for _ in range(3):
        assert client.post(f"{BASE}/{drama}/ask", json={"question": "Q?"}).status_code == 503
    assert not reader_routes.ACTIVE_CALLERS
    got = [reader_routes.SLOTS.acquire(blocking=False)
           for _ in range(reader_routes.LLM_MAX_IN_FLIGHT)]
    for ok in got:
        if ok:
            reader_routes.SLOTS.release()
    assert all(got)   # both global slots were free again
    # unknown drama (raised inside the slot) releases it too
    assert client.post(f"{BASE}/99999/ask", json={"question": "Q?"}).status_code == 404
    assert not reader_routes.ACTIVE_CALLERS


def test_lookup_without_llm_ignores_the_cap(client, lookup_drama):
    with reader_routes.ACTIVE_LOCK:
        reader_routes.ACTIVE_CALLERS.add("local")
    try:
        assert client.post(f"{BASE}/{lookup_drama}/lookup", json={"page": 1}).status_code == 200
    finally:
        with reader_routes.ACTIVE_LOCK:
            reader_routes.ACTIVE_CALLERS.discard("local")


def test_per_user_cap_keyed_on_user_id(on_client, drama):
    a = _session("a@example.com")
    b = _session("b@example.com")
    uid_a = auth_service.resolve_session(a["session_token"])["user_id"]
    with reader_routes.ACTIVE_LOCK:
        reader_routes.ACTIVE_CALLERS.add(f"user:{uid_a}")
    try:
        body = {"question": "Q?", "engine": "ollama"}
        assert on_client.post(f"{BASE}/{drama}/ask", json=body, headers=_h(a)).status_code == 429
        assert on_client.post(f"{BASE}/99999/ask", json=body, headers=_h(b)).status_code == 404
    finally:
        with reader_routes.ACTIVE_LOCK:
            reader_routes.ACTIVE_CALLERS.discard(f"user:{uid_a}")


def test_recap_input_is_bounded_by_lines(client, isolated_db, fake_engine, monkeypatch):
    from story import story_context
    did = db.create_drama(title_en="Long", source_language="zh")
    db.save_lines(did, _lines(1000))
    seen = {}
    monkeypatch.setattr(story_context, "summarize_section",
                        lambda lines, eng, section_label="": seen.update(
                            n=len(lines), first=lines[0].idx, last=lines[-1].idx) or "s")
    r = client.post(f"{BASE}/{did}/story/recap", json={"page": 25, "chapter_size": 40})
    assert r.status_code == 200 and r.json()["truncated"] is True
    assert seen == {"n": reader_service.MAX_RECAP_LINES, "first": 560, "last": 959}
    r = client.post(f"{BASE}/{did}/story/recap", json={"page": 2, "chapter_size": 40})
    assert r.json()["truncated"] is False and seen["n"] == 40


def test_recap_input_is_bounded_by_characters(client, isolated_db, fake_engine, monkeypatch):
    from story import story_context
    did = db.create_drama(title_en="Wordy", source_language="zh")
    db.save_lines(did, [Line(idx=i, start=float(i), end=float(i + 1), zh="z", en="e" * 1000)
                        for i in range(200)])
    seen = {}
    monkeypatch.setattr(story_context, "summarize_section",
                        lambda lines, eng, section_label="": seen.update(
                            chars=sum(len(ln.en) for ln in lines), last=lines[-1].idx) or "s")
    r = client.post(f"{BASE}/{did}/story/recap", json={"page": 4, "chapter_size": 50})
    assert r.status_code == 200 and r.json()["truncated"] is True
    assert seen["chars"] <= reader_service.MAX_RECAP_CHARS and seen["last"] == 149


def test_wiki_update_is_bounded_per_call_and_resumable(client, isolated_db, fake_engine,
                                                        monkeypatch):
    from story import universe_wiki
    did = db.create_drama(title_en="Novel", source_language="zh")
    db.save_lines(did, _lines(2000))
    calls = []

    def fake_extract(lines, eng, up_to, meta, existing_entries=None):
        calls.append((len(lines), lines[0].idx, up_to))
        return [{"entry_type": "character", "name": f"C{len(calls)}",
                 "first_seen_line_idx": lines[0].idx, "known_through_line_idx": up_to}]
    monkeypatch.setattr(universe_wiki, "extract_wiki_entries", fake_extract)
    cap = reader_service.MAX_WIKI_CHUNKS_PER_CALL * reader_service.WIKI_CHUNK_LINES
    r = client.post(f"{BASE}/{did}/wiki/update", json={})
    assert r.status_code == 200
    assert r.json() == {"drama_id": did, "updated": 1, "remaining": 2000 - cap,
                        "next_line_idx": cap}
    assert calls[-1] == (cap, 0, cap - 1)
    r = client.post(f"{BASE}/{did}/wiki/update", json={"from_line_idx": cap})
    assert r.json() == {"drama_id": did, "updated": 1, "remaining": 0, "next_line_idx": None}
    assert calls[-1] == (2000 - cap, cap, 1999)
    assert len(client.get(f"{BASE}/{did}/wiki").json()["entries"]) == 2
    # past the end: nothing to read, no engine call
    r = client.post(f"{BASE}/{did}/wiki/update", json={"from_line_idx": 5000})
    assert r.json()["updated"] == 0 and len(calls) == 2
    assert client.post(f"{BASE}/{did}/wiki/update",
                       json={"from_line_idx": -1}).status_code == 422


# --- security review M2: rich .apkg audio needs media.stream, card cap -------

@pytest.fixture
def fake_sentence_deck(monkeypatch):
    from novel import vocab_export
    seen = {}

    def fake(vocab, lines, deck, out_path, audio_path=None, clip_timeout=None,
             audio_budget_seconds=None, report=None):
        seen.update(cards=len(vocab), audio_path=audio_path, clip_timeout=clip_timeout,
                    budget=audio_budget_seconds)
        with open(out_path, "wb") as f:
            f.write(b"PKfake")
    monkeypatch.setattr(vocab_export, "export_vocab_apkg_sentence", fake)
    return seen


def _rich_drama_with_audio(n_words=1):
    did = _vocab_drama(title_en="Rich")
    folder = db.drama_dir(did)
    with open(os.path.join(folder, "audio.wav"), "wb") as f:
        f.write(b"x")
    db.update_drama(did, audio_filename="audio.wav")
    for i in range(n_words):
        db.save_vocab_lookup(did, f"w{i}", None, ["d"], "zh", 0)
    for row in db.list_vocab_lookups(did):
        db.set_vocab_export_rich(did, row["word"], True)
    return did


def test_rich_apkg_audio_needs_media_stream(on_client, fake_sentence_deck):
    did = _rich_drama_with_audio()
    url = f"{BASE}/{did}/vocab/export.apkg?rich=true"
    no_media = [p for p in auth_service.HOUSEHOLD_DEFAULT_PERMISSIONS if p != "media.stream"]
    household = _session("kid@example.com", perms=no_media)
    r = on_client.get(url, headers=_h(household))
    assert r.status_code == 200 and r.headers["x-audio-omitted"] == "true"
    assert fake_sentence_deck["audio_path"] is None
    streamer = _session("stream@example.com", perms=no_media + ["media.stream"])
    r = on_client.get(url, headers=_h(streamer))
    assert r.status_code == 200 and "x-audio-omitted" not in r.headers
    assert fake_sentence_deck["audio_path"].endswith("audio.wav")
    assert fake_sentence_deck["clip_timeout"] == reader_service.RICH_CLIP_TIMEOUT_SECONDS
    assert fake_sentence_deck["budget"] == reader_service.RICH_AUDIO_BUDGET_SECONDS
    assert "audio.wav" not in r.text + str(dict(r.headers))


def test_rich_apkg_owner_gets_audio_and_no_media_no_header(client, isolated_db,
                                                           fake_sentence_deck):
    did = _rich_drama_with_audio()
    r = client.get(f"{BASE}/{did}/vocab/export.apkg", params={"rich": True})
    assert r.status_code == 200 and "x-audio-omitted" not in r.headers
    assert fake_sentence_deck["audio_path"] is not None
    plain = _vocab_drama(title_en="NoMedia")
    client.post(f"{BASE}/{plain}/vocab/rich", json={"words": ["猫"]})
    r = client.get(f"{BASE}/{plain}/vocab/export.apkg", params={"rich": True})
    assert r.status_code == 200 and "x-audio-omitted" not in r.headers


def test_rich_apkg_card_cap_and_slot(client, isolated_db, fake_sentence_deck):
    did = _rich_drama_with_audio(n_words=reader_service.MAX_RICH_CARDS + 5)
    url = f"{BASE}/{did}/vocab/export.apkg"
    r = client.get(url, params={"rich": True})
    assert r.status_code == 200
    assert fake_sentence_deck["cards"] == reader_service.MAX_RICH_CARDS
    assert r.headers["x-cards-capped"] == str(reader_service.MAX_RICH_CARDS)
    with reader_routes.ACTIVE_LOCK:
        reader_routes.ACTIVE_CALLERS.add("local")
    try:
        assert client.get(url, params={"rich": True}).status_code == 429
        # the plain deck takes no slot (200 with genanki, 503 without)
        assert client.get(url).status_code in (200, 503)
    finally:
        with reader_routes.ACTIVE_LOCK:
            reader_routes.ACTIVE_CALLERS.discard("local")


def test_extract_audio_slice_passes_timeout(monkeypatch, tmp_path):
    import subprocess
    import audio_extract
    seen = {}
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: seen.update(kw))
    audio_extract.extract_audio_slice("in.wav", 0.0, 1.0, str(tmp_path / "o.wav"), timeout=15)
    assert seen["timeout"] == 15
    audio_extract.extract_audio_slice("in.wav", 0.0, 1.0, str(tmp_path / "o.wav"))
    assert seen["timeout"] == audio_extract.SLICE_TIMEOUT_SECONDS
    audio_extract.extract_audio_slice("in.wav", 0.0, 1.0, str(tmp_path / "o.wav"), timeout=None)
    assert seen["timeout"] is None


def test_sentence_deck_passes_clip_timeout_and_respects_budget(tmp_path, monkeypatch):
    pytest.importorskip("genanki")
    from novel import vocab_export
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"x")
    seen = []

    def fake_slice(a, s, e, out, **kw):
        seen.append(kw)
        open(out, "wb").write(b"clip")
    monkeypatch.setattr(vocab_export, "_extract_audio_slice", fake_slice)
    lines = [Line(idx=0, start=0.0, end=1.0, zh="z", en="e")]
    rows = [{"id": i, "word": f"w{i}", "definitions": [], "first_seen_line_idx": 0}
            for i in range(3)]
    vocab_export.export_vocab_apkg_sentence(rows, lines, "D", str(tmp_path / "d.apkg"),
                                            audio_path=str(audio), clip_timeout=7)
    assert seen == [{"timeout": 7}] * 3
    seen.clear()
    vocab_export.export_vocab_apkg_sentence(rows, lines, "D", str(tmp_path / "e.apkg"),
                                            audio_path=str(audio), audio_budget_seconds=0)
    assert seen == []   # budget spent: text-only cards


def test_sentence_deck_reports_cards_that_lost_their_clip(tmp_path, monkeypatch):
    pytest.importorskip("genanki")
    from novel import vocab_export
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"x")

    def flaky_slice(a, s, e, out, **kw):
        if e > 1.0:
            raise RuntimeError("ffmpeg failed")
        open(out, "wb").write(b"clip")
    monkeypatch.setattr(vocab_export, "_extract_audio_slice", flaky_slice)
    lines = [Line(idx=0, start=0.0, end=1.0, zh="z", en="e"), Line(idx=1, start=1.0, end=2.0, zh="y", en="f"),
             Line(idx=2, start=None, end=None, zh="x", en="g")]
    rows = [{"id": i, "word": f"w{i}", "definitions": [], "first_seen_line_idx": i} for i in range(3)]
    report = {}
    vocab_export.export_vocab_apkg_sentence(rows, lines, "D", str(tmp_path / "d.apkg"),
                                            audio_path=str(audio), report=report)
    assert report == {"clips_missing": 1}  # the untimed line never had a clip to lose
    report = {}
    vocab_export.export_vocab_apkg_sentence(rows, lines, "D", str(tmp_path / "e.apkg"),
                                            audio_path=str(audio), audio_budget_seconds=0, report=report)
    assert report == {"clips_missing": 2}


def test_rich_apkg_header_flags_missing_clips_without_a_count(client, isolated_db, monkeypatch):
    from novel import vocab_export
    did = _rich_drama_with_audio()

    def fake(vocab, lines, deck, out_path, audio_path=None, clip_timeout=None,
             audio_budget_seconds=None, report=None):
        report["clips_missing"] = 2
        with open(out_path, "wb") as f:
            f.write(b"PKfake")
    monkeypatch.setattr(vocab_export, "export_vocab_apkg_sentence", fake)
    r = client.get(f"{BASE}/{did}/vocab/export.apkg", params={"rich": True})
    assert r.status_code == 200 and r.headers["x-clips-missing"] == "true"


class TestPageDocument:
    """The Reader's iframe loads the page from its own URL so the document
    can carry its own Content-Security-Policy; the JSON route then skips
    building the html the web app no longer reads."""

    def test_page_html_is_a_document_with_its_own_policy(self, client, drama):
        r = client.get(f"{BASE}/{drama}/page.html?page=1&theme=dark")
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/html")
        assert r.text.lstrip().lower().startswith("<!doctype html") and "你好" in r.text
        csp = r.headers["content-security-policy"]
        assert csp.startswith("default-src 'none'") and "frame-ancestors 'self'" in csp
        # Opened at its URL outside the iframe, its scripts still get no same-origin.
        assert [d.strip() for d in csp.split(";") if d.strip().startswith("sandbox")] == [
            "sandbox allow-scripts"]
        assert r.headers["x-frame-options"] == "SAMEORIGIN"
        assert r.headers["cache-control"] == "no-store"

    def test_page_html_matches_the_json_html(self, client, drama):
        as_json = client.get(f"{BASE}/{drama}/page?page=1").json()
        as_doc = client.get(f"{BASE}/{drama}/page.html?page=1").text
        assert as_json["html"] == as_doc

    def test_json_page_without_html_keeps_the_counts(self, client, drama):
        r = client.get(f"{BASE}/{drama}/page?page=1&html=false")
        assert r.status_code == 200
        body = r.json()
        assert body["html"] == "" and body["page_count"] == 1 and body["total_lines"] == 10

    def test_page_html_bad_page_is_the_same_422(self, client, drama):
        r = client.get(f"{BASE}/{drama}/page.html?page=7")
        assert r.status_code == 422 and r.json()["error"]["details"]["page_count"] == 1


# --- Ask is held to the monthly cap and logged -----------------------------------

class _PaidFake(_FakeEngine):
    name = "claude"
    model = "claude-sonnet-5-5"


def _usage_rows():
    import contextlib
    with contextlib.closing(db.get_conn()) as conn:
        return [dict(r) for r in conn.execute(
            "SELECT engine, operation, input_tokens, output_tokens, estimated_cost_usd FROM usage_log")]


def test_ask_logs_the_calls_it_makes(client, drama, monkeypatch):
    from story import qa
    from engine_backends import engine_registry
    from services import translate_service
    monkeypatch.setattr(translate_service, "resolve_api_key", lambda name, env_path=None: "k")
    monkeypatch.setattr(engine_registry, "get_engine", lambda *a, **k: _PaidFake())

    def reply(q, lines, meta, eng, chat_history=None, usage_cb=None):
        usage_cb({"input_tokens": 10_000, "output_tokens": 2_000})
        return "answer"
    monkeypatch.setattr(qa, "ask_about_drama", reply)
    assert client.post(f"{BASE}/{drama}/ask", json={"question": "Q?"}).status_code == 200
    [row] = _usage_rows()
    assert (row["engine"], row["operation"], row["input_tokens"]) == ("claude", "reader_ask", 10_000)
    assert row["estimated_cost_usd"] == pytest.approx(0.04)


def test_ask_is_refused_once_the_monthly_cap_is_spent(client, drama, monkeypatch):
    from story import qa
    from engine_backends import engine_registry
    from services import translate_run_service, translate_service
    monkeypatch.setattr(translate_service, "resolve_api_key", lambda name, env_path=None: "k")
    monkeypatch.setattr(engine_registry, "get_engine", lambda *a, **k: _PaidFake())
    monkeypatch.setattr(translate_run_service, "month_cap_usd", lambda: 1.0)
    db.log_usage(None, "claude", "claude-sonnet-5-5", "other", 1, 1, 5.0)
    monkeypatch.setattr(qa, "ask_about_drama", lambda *a, **k: pytest.fail("called past the cap"))
    r = client.post(f"{BASE}/{drama}/ask", json={"question": "Q?"})
    assert r.status_code == 400 and "cap" in r.text.lower()


def test_ask_on_a_hosted_ollama_tag_is_held_to_the_cap(client, drama, monkeypatch):
    from story import qa
    from engine_backends import engine_registry
    from services import translate_run_service, translate_service

    class Cloud(_PaidFake):
        name = "ollama"
        model = "gemma4:31b-cloud"
    monkeypatch.setattr(translate_service, "resolve_api_key", lambda name, env_path=None: "k")
    monkeypatch.setattr(engine_registry, "get_engine", lambda *a, **k: Cloud())
    monkeypatch.setattr(translate_run_service, "month_cap_usd", lambda: 1.0)
    db.log_usage(None, "claude", "claude-sonnet-5-5", "other", 1, 1, 5.0)
    monkeypatch.setattr(qa, "ask_about_drama", lambda *a, **k: pytest.fail("called past the cap"))
    r = client.post(f"{BASE}/{drama}/ask", json={"question": "Q?", "engine": "ollama"})
    assert r.status_code == 400 and "cap" in r.text.lower()


def _paid(monkeypatch, engine=None):
    from engine_backends import engine_registry
    from services import translate_service
    monkeypatch.setattr(translate_service, "resolve_api_key", lambda name, env_path=None: "k")
    monkeypatch.setattr(engine_registry, "get_engine", lambda *a, **k: engine or _PaidFake())


def test_a_failed_ask_still_writes_a_usage_row(client, drama, monkeypatch):
    from story import qa
    _paid(monkeypatch)

    def boom(*a, **k):
        raise RuntimeError("provider down")
    monkeypatch.setattr(qa, "ask_about_drama", boom)
    assert client.post(f"{BASE}/{drama}/ask", json={"question": "Q?"}).status_code == 503
    [row] = _usage_rows()
    assert row["operation"] == "reader_ask" and row["estimated_cost_usd"] == 0


def test_a_failed_ask_names_the_engine_and_why(client, drama, monkeypatch):
    from story import qa
    import requests
    _paid(monkeypatch)

    def slow(*a, **k):
        raise requests.ReadTimeout("read timed out")
    monkeypatch.setattr(qa, "ask_about_drama", slow)
    r = client.post(f"{BASE}/{drama}/ask", json={"question": "Q?"})
    # A requests error is an OSError too; it is the engine's, not a local file step's.
    assert r.status_code == 503
    assert r.json()["error"]["details"]["reason"] == "timed_out"
    assert r.json()["error"]["message"] == "Claude took too long to answer. Try again."


def test_a_free_engine_ask_is_not_held_to_a_spent_cap(client, drama, monkeypatch, free_engine):
    from story import qa
    from services import translate_run_service

    class Local(_PaidFake):
        name = free_engine
        model = "echo"
    _paid(monkeypatch, Local())
    monkeypatch.setattr(translate_run_service, "month_cap_usd", lambda: 1.0)
    db.log_usage(None, "claude", "claude-sonnet-5-5", "other", 1, 1, 5.0)
    monkeypatch.setattr(qa, "ask_about_drama", lambda *a, **k: "answer")
    r = client.post(f"{BASE}/{drama}/ask", json={"question": "Q?", "engine": free_engine})
    assert r.status_code == 200 and r.json()["answer"] == "answer"


def test_the_requested_model_reaches_the_engine_and_the_cap_check(client, drama, monkeypatch):
    from story import qa
    from engine_backends import engine_registry
    from services import translate_run_service, translate_service
    built = []

    def get_engine(name, key, model=None, **kw):
        built.append((name, model))

        class E(_PaidFake):
            pass
        E.name, E.model = name, model
        return E()
    monkeypatch.setattr(translate_service, "resolve_api_key", lambda name, env_path=None: "k")
    monkeypatch.setattr(engine_registry, "get_engine", get_engine)
    monkeypatch.setattr(translate_run_service, "month_cap_usd", lambda: 1.0)
    db.log_usage(None, "claude", "claude-sonnet-5-5", "other", 1, 1, 5.0)
    monkeypatch.setattr(qa, "ask_about_drama", lambda *a, **k: "answer")
    r = client.post(f"{BASE}/{drama}/ask", json={"question": "Q?", "engine": "ollama",
                                                 "model": "gemma4:31b-cloud"})
    assert built == [("ollama", "gemma4:31b-cloud")]
    assert r.status_code == 400


def test_a_usage_log_failure_does_not_fail_an_answer(client, drama, monkeypatch):
    from story import qa
    _paid(monkeypatch)

    def reply(q, lines, meta, eng, chat_history=None, usage_cb=None):
        usage_cb({"input_tokens": 5, "output_tokens": 5})
        return "answer"
    monkeypatch.setattr(qa, "ask_about_drama", reply)
    monkeypatch.setattr(db, "log_usage", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("disk full")))
    r = client.post(f"{BASE}/{drama}/ask", json={"question": "Q?"})
    assert r.status_code == 200 and r.json()["answer"] == "answer"
