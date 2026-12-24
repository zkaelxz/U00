"""Finding a series on the other sources before a move: ranking, how much is opened to compare,
which sources are asked, who may search, and the move reading what the search found. Fake
adapters on a scripted transport; no network, made-up titles only."""
import json
import os
import threading
import zipfile

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

import background_jobs
import db
from api.api_config import ApiSettings
from api.server import create_app
from lib import acting
from lib.errors import ConflictError, NotFoundError, RateLimitedError
from services import auth_service, jobs_service, sources_registry_service, title_alias_service
from services import sources_migrate_search_service as migrate
from services import sources_move_service as moves
from services import sources_save_service as saves
from services import sources_search_service as search
from sources import registry, store
from sources.base import SourceAdapter
from sources.http import PacingPolicy
from sources.http_transport import Response
from sources.models import ChapterInfo, ContentHidden, FailureReason, SearchResult, SeriesInfo
from tests.job_helpers import wait_for_job
from tests.sources_helpers import html, png

HOST = "https://fake.invalid"
SECRET = "sk-abcdefghijklmnopqrstuvwxyz0123456789"
TITLE, ZH, AUTHOR = "Paper Lantern Street", "纸灯笼街", "Alex Example"
OWNER = {"user_id": None, "is_admin": True, "is_local_owner": True}


def _chapters(last):
    return [f"Chapter {n}" for n in range(1, last + 1)]


def _site(name, hits=(), chapters=(), authors=(), languages=("en",), kind="get_pages", list_pages=1, answer=None,
          searching=None, listing=None, alt_titles=()):
    """A source whose search finds `hits` (titles, with ids s1, s2...). Each series costs a request for its page
    and `list_pages` for its `chapters`. `answer(url)` replaces a page; `searching` and `listing` run in the site's
    own search and chapter list."""
    sent, asked, browser = [], [], []

    def transport(method, url, headers, data, timeout):
        sent.append(url)
        return (answer(url) if answer else None) or html("<html>ok</html>", url=url)

    class Site(SourceAdapter):
        def __init__(self, client=None, **kw):
            kw.setdefault("transport", transport)
            kw["policy"] = PacingPolicy(min_delay=0.0, max_delay=0.0, max_retries=0, session_break_min_requests=0)
            super().__init__(client, **kw)

        def search(self, query, page=1):
            asked.append(query)
            if searching:
                searching(self)
            return [SearchResult(name, f"s{i}", title, f"{HOST}/{name}/s{i}?sig={SECRET}",
                                 f"{HOST}/{name}/s{i}.jpg?sig={SECRET}") for i, title in enumerate(hits, 1)]

        def get_series(self, series_id):
            browser.append(self.allow_browser)
            url = f"{HOST}/{name}/{series_id}"
            self.client.get(url)
            return SeriesInfo(name, series_id, hits[int(series_id[1:]) - 1], url, authors=list(authors),
                              alt_titles=list(alt_titles))

        def get_chapters(self, series_id):
            if listing:
                listing(self)
            for page in range(list_pages):
                self.client.get(f"{HOST}/{name}/{series_id}/list/{page}")
            return [ChapterInfo(name, series_id, f"c{i}", title, f"{HOST}/c/{i}") for i, title in enumerate(chapters, 1)]

    Site.name, Site.display_name, Site.languages = name, name.title(), list(languages)
    Site.sent, Site.asked, Site.browser = sent, asked, browser
    setattr(Site, kind, lambda self, chapter: [])
    return Site


@pytest.fixture
def sites(isolated_db, monkeypatch):
    classes = {}
    monkeypatch.setattr(registry, "adapter_classes", lambda: {c.name: c for c in classes.values()})

    def add(name, *args, **kwargs):
        classes[name] = _site(name, *args, **kwargs)
        return classes[name]

    add("old", [TITLE], _chapters(20))
    yield add
    for jid in list(background_jobs.list_all_jobs()):
        if jid.startswith("sources_"):
            wait_for_job(jid, missing_ok=True)
            background_jobs.clear_job(jid)


@pytest.fixture
def client(sites):
    return TestClient(create_app(ApiSettings()), raise_server_exceptions=False, headers={"X-Baihe-Local": "1"})


def _track(title=TITLE, chapters=20, drama_id=None, **kw):
    store.track_series("old", "o1", title, "", drama_id, [
        ChapterInfo("old", "o1", f"o{i}", t, "") for i, t in enumerate(_chapters(chapters), 1)], **kw)


def _find(principal=None, **kw):
    """Searches for the tracked series, or what `kw` says, and returns the finished result."""
    args = {"kind": "tracked", "source": "old", "series_id": "o1", **kw}
    token = acting.bind_request()       # who a request's job belongs to
    try:
        acting.note_acting_principal(principal)
        assert migrate.start_migrate_search(**args, principal=principal) == {"job_id": "sources_migrate_search"}
    finally:
        acting.unbind_request(token)
    wait_for_job("sources_migrate_search")
    return search.get_job_result("sources_migrate_search", principal=principal)["result"]


def _by_site(result):
    return {c["source"]: c for c in result["candidates"]}


def _member(name="a"):
    return {"user_id": auth_service.add_user(f"{name}@example.com")["id"], "is_admin": False, "is_local_owner": False}


# --- ranking ---------------------------------------------------------------

def test_the_best_matches_are_compared_and_ranked(sites):
    sites("weak", ["Glass Harbor", "Paper Lantern Alley"], _chapters(3))
    sites("spinoff", [TITLE + ": The Night Market"], _chapters(20))
    sites("same", [TITLE], _chapters(25))
    _track()
    result = _find()
    assert [(c["source"], c["tier"], c["verified"]) for c in result["candidates"]] == [
        ("same", "strong", True), ("spinoff", "possible", True), ("weak", "weak", True)]
    best, _, last = result["candidates"]
    assert best["reasons"] == ["Same title", "20 of 20 chapters match"] and best["flags"] == []
    assert last["title"] == "Paper Lantern Alley" and "Only 3 of your 20 chapters match" in last["flags"]
    assert (result["asked"], result["errors"], result["cancelled"]) == (3, {}, False)


def test_an_equal_match_on_a_site_in_trouble_comes_second(sites):
    from sources import health
    sites("shaky", [TITLE], _chapters(20))
    sites("sound", [TITLE], _chapters(20))
    health.record_failure("shaky", "TIMEOUT", "slow")
    _track()
    assert health.light("shaky") != health.light("sound")
    assert [c["source"] for c in _find()["candidates"]] == ["sound", "shaky"]


def test_the_exact_name_is_opened_before_similar_ones_on_healthier_sites(sites):
    from sources import health
    for n in range(5):
        sites(f"sound{n}", ["Paper Lanterns Street"], _chapters(20))
    sites("shaky", [TITLE], _chapters(20))
    health.record_failure("shaky", "TIMEOUT", "slow")
    _track()
    best, *rest = _find()["candidates"]
    assert (best["source"], best["tier"], best["verified"]) == ("shaky", "strong", True)
    assert [c["tier"] for c in rest] == ["possible"] * 5


def test_the_library_title_supplies_names_author_and_language(sites):
    zh = sites("zh", [ZH], _chapters(20), [AUTHOR], languages=("zh",))
    en = sites("en", [TITLE], _chapters(20), ["Kim Placeholder"])
    did = db.create_drama(title_zh=ZH, title_en=TITLE, author="", author_romanized=AUTHOR, media_type="manhua")
    _track(title="o1", drama_id=did)     # followed without a title of its own
    found = _by_site(_find())
    assert (zh.asked, en.asked) == ([ZH], [TITLE])
    assert found["zh"]["reasons"] == ["Same title", "same author", "20 of 20 chapters match"]
    assert found["en"]["flags"] == ["Lists the author as Kim Placeholder, not Alex Example"]


def test_a_name_the_library_knows_reaches_sites_in_the_other_language(sites):
    zh = sites("zh", [ZH], _chapters(20), languages=("zh",))
    for zh_name, en_name in ((ZH + "之夜市", TITLE + ": The Night Market"), (ZH, TITLE), (ZH + "前传", TITLE + " Zero")):
        db.create_drama(title_zh=zh_name, title_en=en_name, media_type="manhua")
    _track("[Raw] " + TITLE)
    assert _by_site(_find())["zh"]["tier"] == "strong" and zh.asked == [ZH]
    assert title_alias_service.stored_aliases(TITLE, exact=True) == [ZH]      # not a spin-off's


def test_a_title_in_two_languages_is_asked_for_in_each(sites):
    zh, en = sites("zh", [ZH], _chapters(20), languages=("zh",)), sites("en", [f"{TITLE} | {ZH}"], _chapters(20))
    _track(f"{TITLE} / {ZH}")
    assert {c["tier"] for c in _find()["candidates"]} == {"strong"}
    assert (zh.asked, en.asked) == ([ZH], [TITLE])


def test_a_subtitle_after_a_slash_does_not_make_it_the_series_without_one(sites):
    zh, en = sites("zh", [ZH], _chapters(20), languages=("zh",)), sites("en", [TITLE], _chapters(20))
    db.create_drama(title_zh=ZH, title_en=TITLE, media_type="manhua")
    _track(TITLE + " / Side Story")
    assert _by_site(_find())["en"]["tier"] == "possible" and en.asked == [TITLE]
    # The other language's name in the Library is the series without the subtitle.
    assert ZH not in zh.asked


def test_a_title_full_of_slashes_costs_only_a_few_lookups(sites, monkeypatch):
    sites("new", [TITLE])
    lookups = []
    monkeypatch.setattr(title_alias_service, "stored_aliases", lambda name, *a, **kw: lookups.append(name) or [])
    _track()
    _find(query=" / ".join(["灯", "Lamp"] * 15))
    assert len(lookups) < 6


def test_a_list_its_site_says_is_incomplete_says_so(sites):
    sites("new", [TITLE], _chapters(15)).chapter_notice = f"Some volumes could not be loaded. {SECRET}"
    _track()
    flags = _find()["candidates"][0]["flags"]
    assert flags[0] == "Only 15 of your 20 chapters match" and flags[-1].startswith("Some volumes could not be loaded.")
    assert SECRET not in "".join(flags)


def test_a_chapter_the_old_site_uploaded_again_counts_once(sites):
    sites("new", [TITLE], _chapters(20))
    registry.adapter_classes()["old"].chapter_ids_change = True
    _track()
    store.record_other_copies("old", "o1", [ChapterInfo("old", "o1", "again", "Chapter 1", "")])
    assert "20 of 20 chapters match" in _by_site(_find())["new"]["reasons"]


def test_another_name_on_the_series_page_counts(sites):
    sites("new", ["Paper Lantern Alley"], _chapters(20), alt_titles=["Glass Harbor", TITLE])
    _track()
    (found,) = _find()["candidates"]
    assert (found["tier"], found["reasons"][0]) == ("strong", "Same title")


def test_a_typed_name_is_asked_for_as_typed(sites):
    site = sites("new", ["Kamidoro Dori 2"], _chapters(20))
    _track()
    assert _find()["candidates"] == []
    (found,) = _find(query=" Kamidoro Dori 2 ")["candidates"]
    assert site.asked == [TITLE, "Kamidoro Dori 2"] and found["tier"] == "strong"


# --- how much is opened ----------------------------------------------------

@pytest.mark.parametrize("list_pages", [0, 1])
def test_only_five_matches_are_opened_however_cheap_they_are(sites, list_pages):
    site = sites("new", [TITLE] * 8, _chapters(20), list_pages=list_pages)
    _track()
    result = _find()
    assert [c["verified"] for c in result["candidates"]] == [True] * 5 + [False] * 3
    assert [c["tier"] for c in result["candidates"]] == ["strong"] * 5 + ["possible"] * 3
    assert not any(c["needs_open"] for c in result["candidates"]) and len(site.sent) == 5 * (1 + list_pages)


def test_a_poor_name_is_shown_but_not_opened(sites):
    site = sites("new", ["The Lantern Keeper"], _chapters(20))
    _track()
    (found,) = _find()["candidates"]
    assert (found["tier"], found["verified"], found["needs_open"]) == ("weak", False, False) and site.sent == []


def test_a_long_list_is_left_to_the_person_and_does_not_use_up_the_rest(sites):
    long = sites("long", [TITLE, TITLE, TITLE, TITLE], _chapters(20), list_pages=30)
    _track()
    found = _find()["candidates"]
    assert len(long.sent) == 10
    assert [(c["verified"], c["needs_open"], c["tier"], c["error"]) for c in found] == [
        (False, True, "possible", None)] * 3 + [(False, False, "possible", None)]


def test_a_retry_counts_as_a_request(sites, monkeypatch):
    site = sites("new", [TITLE], _chapters(20), answer=lambda url: html("busy", 503, url=url))
    build = site.__init__

    def patient(self, client=None, **kw):
        build(self, client, **kw)
        self.client.policy = PacingPolicy(min_delay=0.0, max_delay=0.0, max_retries=9, backoff_base=0.0,
                                          session_break_min_requests=0)
    monkeypatch.setattr(site, "__init__", patient)
    _track()
    assert _find()["candidates"][0]["needs_open"] is True
    assert len(site.sent) == 4


def test_a_site_that_takes_too_long_to_read_is_left_to_the_person(sites, monkeypatch):
    from sources import series_match
    monkeypatch.setattr(series_match, "VERIFY_SECONDS_EACH", 0.05)
    sites("slow", [TITLE], _chapters(20), listing=lambda a: a.client._sleep_cancellable(60))
    _track()
    (found,) = _find()["candidates"]
    assert (found["verified"], found["needs_open"]) == (False, True)


def test_a_list_too_long_to_compare_is_left_to_the_person(sites, monkeypatch):
    from sources import series_match
    monkeypatch.setattr(series_match, "MAX_CHAPTERS", 20)
    sites("fits", [TITLE], _chapters(20))
    sites("too_long", [TITLE], _chapters(21))
    _track()
    found = _by_site(_find())
    assert {s: (c["verified"], c["needs_open"], c["tier"]) for s, c in found.items()} == {
        "fits": (True, False, "strong"), "too_long": (False, True, "possible")}


def test_a_stored_list_too_long_to_compare_opens_nothing(sites, monkeypatch):
    from sources import series_match
    monkeypatch.setattr(series_match, "MAX_CHAPTERS", 20)
    site = sites("new", [TITLE], _chapters(20))
    _track(chapters=21)
    (found,) = _find()["candidates"]
    assert (found["verified"], found["needs_open"]) == (False, True) and site.sent == []


def _hidden(adapter):
    raise ContentHidden("Behind the switch.", FailureReason.PURCHASE_REQUIRED)


@pytest.mark.parametrize("site,reason,needs_open", [
    ({"answer": lambda url: html("<title>Just a moment...</title>", 403, {"cf-mitigated": "challenge"}, url)},
     "CLOUDFLARE_CHALLENGE", True),
    ({"answer": lambda url: html('<input type="password">', 401, url=url)}, "AUTHENTICATION_REQUIRED", True),
    ({"listing": _hidden}, "PURCHASE_REQUIRED", True),
    ({"answer": lambda url: html("busy", 500, url=url)}, "SERVER_ERROR", False),
])
def test_a_page_that_cannot_be_read_says_why_and_whether_a_person_can(sites, site, reason, needs_open):
    sites("new", [TITLE], _chapters(20), **site)
    _track()
    (found,) = _find()["candidates"]
    assert (found["verified"], found["tier"], found["needs_open"]) == (False, "possible", needs_open)
    assert found["error"]["details"]["reason"] == reason


def test_no_match_is_opened_with_a_browser_even_at_the_pc(client, sites):
    site = sites("new", [TITLE], _chapters(20))
    _track()
    body = {"kind": "tracked", "source": "old", "series_id": "o1"}
    assert client.post("/api/sources/tracked/migrate/search", json=body).json() == {"job_id": "sources_migrate_search"}
    wait_for_job("sources_migrate_search")
    assert client.get("/api/sources/jobs/sources_migrate_search/result").json()["result"]["candidates"][0]["verified"]
    assert site.browser == [False]


# --- which sources are asked -----------------------------------------------

def test_sources_that_cannot_help_are_not_asked(sites):
    new = sites("new", [TITLE], _chapters(20))
    others = [sites("off", [TITLE]), sites("marked", [TITLE]), sites("novels", [TITLE], kind="get_chapter_text"),
              sites("audio", [TITLE], kind="get_audio_url")]
    registry.set_enabled("off", False)
    sources_registry_service.set_extension_only("marked", True)
    _track()
    result = _find()
    assert [c["source"] for c in result["candidates"]] == ["new"] and result["asked"] == 1
    assert new.asked and not any(o.asked or o.sent for o in others)


def test_the_series_own_site_is_never_contacted_unless_it_is_named(sites):
    old = registry.adapter_classes()["old"]
    sites("new", [TITLE], _chapters(20))
    _track()
    _find()
    assert old.asked == [] and old.sent == []
    store.track_series("old", "s1", TITLE, "", None)
    assert _find(series_id="s1", sources=["old"])["candidates"] == [] and old.asked == [TITLE]


@pytest.mark.parametrize("media_type,asked", [("manhua", "comics"), ("novel", "novels")])
def test_a_linked_title_decides_the_kind_of_source(sites, media_type, asked):
    sites("comics", [TITLE], _chapters(20))
    sites("novels", [TITLE], _chapters(20), kind="get_chapter_text")
    sites("audio", [TITLE], _chapters(20), kind="get_audio_url")
    _track(drama_id=db.create_drama(title_en=TITLE, media_type=media_type))
    assert [c["source"] for c in _find()["candidates"]] == [asked]


def test_a_removed_source_does_not_stop_its_series_from_being_found(sites):
    sites("new", [TITLE], _chapters(20), kind="get_chapter_text")
    store.track_series("gone", "g1", TITLE, "", None)
    # Nothing says any more whether it was a comic or a novel, so both are asked.
    assert set(_by_site(_find(source="gone", series_id="g1"))) == {"new", "old"}


def test_a_search_no_source_can_answer_is_refused(client, sites):
    _track()
    r = client.post("/api/sources/tracked/migrate/search", json={"kind": "tracked", "source": "old", "series_id": "o1"})
    assert r.status_code == 400 and "None of your sources" in r.json()["error"]["message"]


# --- tracked and saved series ----------------------------------------------

def test_a_series_someone_tracks_is_shown_but_not_opened(sites):
    site = sites("new", [TITLE], _chapters(20))
    store.track_series("new", "s1", TITLE, "", None)
    _track()
    (found,) = _find()["candidates"]
    assert (found["already_tracked"], found["verified"]) == (True, False) and site.sent == []


def test_a_member_is_not_told_that_someone_else_tracks_a_match(sites):
    sites("new", [TITLE, TITLE], _chapters(20))
    a, b = _member("a"), _member("b")
    _track(follower_id=a["user_id"])
    store.track_series("new", "s1", TITLE, "", None, follower_id=b["user_id"])
    store.track_series("new", "s2", TITLE, "", None, follower_id=a["user_id"])
    tracked = lambda principal: {c["series_id"]: (c["already_tracked"], c["verified"]) for c in _find(principal)["candidates"]}  # noqa: E731
    assert tracked(a) == {"s1": (False, True), "s2": (True, False)}
    assert tracked(OWNER) == {"s1": (True, False), "s2": (True, False)}


@pytest.fixture
def folder(tmp_path, monkeypatch):
    root = str(tmp_path / "saves")
    monkeypatch.setattr(saves, "default_root", lambda: root)

    def save(series_dir, titles, source_dir="Old"):
        for n, title in enumerate(titles, 1):
            path = os.path.join(root, source_dir, series_dir, f"{n:04d} {title}.cbz")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with zipfile.ZipFile(path, "w") as zf:
                zf.writestr("001.png", png(20, 30))
        return {"kind": "saved", "source": source_dir, "series_id": series_dir}
    return save


def test_a_saved_series_is_found_by_its_folder_and_its_files(sites, folder):
    # A file name can't hold the site's "?", so the site's titles are compared as they would be saved.
    titles = ["Prologue - Who is there", "Chapter 2", "Chapter 3"]
    sites("new", [TITLE], ["Prologue - Who is there?", "Chapter 2", "Chapter 3"])
    novels = sites("novels", [TITLE], titles, kind="get_chapter_text")
    saved = folder(f"{TITLE} [o1]", titles)
    store.track_series("new", "s1", TITLE, "", None)     # no obstacle for a folder
    (found,) = _find(**saved)["candidates"]
    assert found["reasons"] == ["Same title", "3 of 3 chapters match"] and not found["already_tracked"]
    assert registry.adapter_classes()["old"].asked == novels.asked == []
    move = (saved["source"], saved["series_id"], "new", "s1")
    assert moves.preview_saved_move(*move)["match_ratio"] == 1.0
    moves.move_saved(*move)
    assert _find(**saved)["candidates"] == []             # it saves there by now


# --- the move reads what the search found ----------------------------------

def test_a_compared_match_can_be_moved_to_without_opening_it(client, sites):
    site = sites("new", [TITLE], _chapters(22))
    _track()
    _find()
    sent = len(site.sent)
    body = {"source": "old", "series_id": "o1", "new_source": "new", "new_series_id": "s1"}
    preview = client.post("/api/sources/tracked/move/preview", json=body).json()
    assert len(preview["matched"]) == 20 and [c["title"] for c in preview["new"]] == ["Chapter 21", "Chapter 22"]
    assert client.post("/api/sources/tracked/move", json=body).status_code == 200
    assert [r["source"] for r in store.list_tracked_series()] == ["new"] and len(site.sent) == sent


def test_a_match_that_was_not_compared_has_to_be_opened_first(sites):
    sites("new", [TITLE], _chapters(20), answer=lambda url: html("gone", 500, url=url))
    _track()
    _find()
    with pytest.raises(ConflictError) as e:
        moves.preview_move("old", "o1", "new", "s1")
    assert e.value.details == {"reason": "SERIES_NOT_LOADED"}


def test_one_persons_search_is_not_anothers(sites):
    sites("new", [TITLE], _chapters(20))
    a, b = _member("a"), _member("b")
    _track(follower_id=a["user_id"])
    assert _find(a)["candidates"][0]["verified"]
    assert search.get_job_result("sources_migrate_search", principal=b) == {
        "job_id": "", "status": "idle", "progress": 0.0, "message": "", "result": None}
    # The PC owner sees the search, so they can move with it too.
    assert moves.preview_move("old", "o1", "new", "s1", OWNER)["match_ratio"] == 1.0
    store.unfollow_series("old", "o1", a["user_id"])
    _track(follower_id=b["user_id"])
    with pytest.raises(ConflictError):
        moves.preview_move("old", "o1", "new", "s1", b)


# --- who may search --------------------------------------------------------

def test_only_someone_who_may_move_the_series_can_search_for_it(sites, folder):
    sites("new", [TITLE], _chapters(20))
    a, b = _member("a"), _member("b")
    _track(follower_id=a["user_id"])
    with pytest.raises(NotFoundError):
        _find(b)                                  # not theirs
    store.follow_series("old", "o1", b["user_id"])
    with pytest.raises(ConflictError):
        _find(a)                                  # others track it too
    store.track_series("old", "p1", TITLE, "", db.create_drama(title_en="Hidden", media_type="manhua", is_private=1),
                       follower_id=a["user_id"], linked_by_user_id=a["user_id"])
    with pytest.raises(NotFoundError):
        _find(a, series_id="p1")                  # it feeds a title they can't see
    saved = folder(f"{TITLE} [o1]", _chapters(3))
    saves.record_saved_by(saved["source"], saved["series_id"], a["user_id"])
    with pytest.raises(NotFoundError):
        _find(b, **saved)
    assert background_jobs.get_status("sources_migrate_search") is None
    assert _find(a, **saved)["candidates"]


@pytest.mark.parametrize("change,status", [
    ({"query": "https://evil.invalid/x"}, 422), ({"query": "www.evil.invalid"}, 422), ({"query": "x" * 201}, 422),
    ({"series_id": "//evil.invalid/x"}, 422), ({"series_id": "o2"}, 404), ({"url": HOST}, 422), ({"kind": "other"}, 422),
    ({"sources": []}, 422), ({"sources": ["nope"]}, 404), ({"sources": ["off"]}, 400), ({"sources": ["marked"]}, 400),
])
def test_what_cannot_be_searched_for_is_refused_before_anything_is_asked(client, sites, change, status):
    made = [sites(n, [TITLE]) for n in ("new", "off", "marked")]
    registry.set_enabled("off", False)
    sources_registry_service.set_extension_only("marked", True)
    _track()
    body = {"kind": "tracked", "source": "old", "series_id": "o1", **change}
    assert client.post("/api/sources/tracked/migrate/search", json=body).status_code == status
    assert background_jobs.get_status("sources_migrate_search") is None and not any(s.asked for s in made)


def test_a_series_without_a_name_needs_one_typed(client, sites):
    sites("new", [TITLE], _chapters(20))
    _track(title="o1")
    body = {"kind": "tracked", "source": "old", "series_id": "o1"}
    r = client.post("/api/sources/tracked/migrate/search", json=body)
    assert r.status_code == 422 and "Type one" in r.json()["error"]["message"]
    assert _find(query=TITLE)["candidates"]


# --- the job ---------------------------------------------------------------

def _cancel_when(event):
    assert event.wait(10)
    jobs_service.cancel_job("sources_migrate_search")


def test_a_cancelled_search_keeps_what_came_back(sites):
    stuck = threading.Event()

    def wait(adapter):
        stuck.set()
        adapter.client._sleep_cancellable(60)

    quick = sites("quick", [TITLE], _chapters(20))
    sites("slow", [TITLE], searching=wait)
    _track()
    migrate.start_migrate_search("tracked", "old", "o1")
    _cancel_when(stuck)
    wait_for_job("sources_migrate_search")
    result = search.get_job_result("sources_migrate_search")["result"]
    assert result["cancelled"] and result["errors"] == {} and quick.sent == []
    assert [(c["source"], c["verified"], c["needs_open"]) for c in result["candidates"]] == [("quick", False, False)]


def test_a_search_cancelled_while_comparing_lists_every_match(sites):
    stuck = threading.Event()

    def wait(adapter):
        stuck.set()
        adapter.client._sleep_cancellable(60)

    sites("a_quick", [TITLE], _chapters(20))
    sites("b_slow", [TITLE], _chapters(20), listing=wait)
    _track()
    migrate.start_migrate_search("tracked", "old", "o1")
    _cancel_when(stuck)
    wait_for_job("sources_migrate_search")
    result = search.get_job_result("sources_migrate_search")["result"]
    found = _by_site(result)
    assert result["cancelled"] and set(found) == {"a_quick", "b_slow"}
    assert (found["b_slow"]["verified"], found["b_slow"]["needs_open"]) == (False, False)


def test_one_search_at_a_time_and_its_progress_in_words(sites, monkeypatch):
    said, go = [], threading.Event()
    report = background_jobs.update_progress
    monkeypatch.setattr(background_jobs, "update_progress",
                        lambda job_id, frac, text="": (said.append((frac, text)), report(job_id, frac, text)))
    sites("new", [TITLE, TITLE], _chapters(20), searching=lambda a: go.wait(10))
    _track()
    migrate.start_migrate_search("tracked", "old", "o1")
    with pytest.raises(ConflictError) as e:
        migrate.start_migrate_search("tracked", "old", "o1")
    assert e.value.details == {"job_id": "sources_migrate_search"}
    go.set()
    wait_for_job("sources_migrate_search")
    assert [text for _, text in said] == ["Asked 0 of 1 sites", "Asked 1 of 1 sites", "Checking match 1 of 2",
                                          "Checking match 2 of 2"]
    assert [f for f, _ in said] == sorted(f for f, _ in said)


def test_a_poll_says_which_series_the_search_is_for(sites, folder):
    go = threading.Event()
    sites("new", [TITLE], _chapters(20), searching=lambda a: go.wait(10))
    _track()
    for start in ({"kind": "tracked", "source": "old", "series_id": "o1"}, folder(f"{TITLE} [o1]", _chapters(3))):
        go.clear()
        migrate.start_migrate_search(**start)
        polls = [search.get_job_result("sources_migrate_search")]
        go.set()
        wait_for_job("sources_migrate_search")
        polls.append(search.get_job_result("sources_migrate_search"))
        assert [(p["status"], p["source"], p["series_id"]) for p in polls] == [
            (status, start["source"], start["series_id"]) for status in ("running", "done")]


def test_the_answer_holds_no_secret_address_path_or_chapter_list(client, sites):
    library = db.LIBRARY_DIR
    sites("new", [f"{TITLE} {SECRET} {library}/x?token={SECRET}"], _chapters(20), [f"C:\\Users\\alex {SECRET}"])
    sites("down", [TITLE], answer=lambda url: Response(500, {}, f"{SECRET} {library}".encode(), url))
    _track()
    _find()
    raw = client.get("/api/sources/jobs/sources_migrate_search/result").text
    assert SECRET not in raw and library not in raw and "Users" not in raw and "opened" not in raw
    found = _by_site(json.loads(raw)["result"])["new"]
    assert (found["url"], found["cover_url"]) == (f"{HOST}/new/s1", f"{HOST}/new/s1.jpg")
    assert "chapters" not in found


# --- pairing two lists the caller has --------------------------------------

def test_two_lists_are_paired_by_chapter_number(client):
    body = {"old": ["第1话", "第2话", "番外", "第4话"], "new": ["Chapter 4", "Chapter 1", "Chapter 3"]}
    r = client.post("/api/sources/chapters/match", json=body)
    assert r.json() == {"pairs": [[0, 1], [3, 0]], "old_only": [1, 2], "new_only": [2]}


@pytest.mark.parametrize("body", [
    {"old": ["x"] * 5001, "new": []}, {"old": [], "new": ["x" * 301]}, {"old": []}, {"old": [], "new": [], "url": HOST},
    {"old": ["x" * 300] * 600, "new": ["x" * 300] * 600}])
def test_oversized_or_unknown_input_to_the_pairing_is_refused(client, body):
    assert client.post("/api/sources/chapters/match", json=body).status_code == 422


def test_one_person_cannot_keep_the_pc_busy_pairing(sites, monkeypatch):
    monkeypatch.setattr(moves, "_match_rate", auth_service.SlidingWindowRateLimiter(2, 60))
    a, b = _member("a"), _member("b")
    for _ in range(2):
        moves.match_titles(["Chapter 1"], ["Chapter 1"], a)
    with pytest.raises(RateLimitedError):
        moves.match_titles(["Chapter 1"], ["Chapter 1"], a)
    assert moves.match_titles(["Chapter 1"], ["Chapter 1"], b)["pairs"] == [(0, 0)]
