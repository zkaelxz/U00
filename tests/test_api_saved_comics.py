"""Saved manga: the save folder (PC only), Open folder, reading saved CBZ
chapters in the app (/api/saved-comics), the tracked series "save new
chapters as CBZ" switch, and the chapter check saving them.
Fake adapters, no network; files go to temp folders."""
import io
import os
import zipfile

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from services import saved_comics_service as library
from services import sources_save_service as saves
from sources import registry, store
from services import chapter_check_service
from sources.models import ChapterInfo, FailureReason, SourceError
from tests.sources_helpers import png
from tests.test_api_sources_import import _chapters, _make, client, fakes  # noqa: F401

LOCAL = {"X-Baihe-Local": "1"}


@pytest.fixture
def root(tmp_path, monkeypatch):
    path = str(tmp_path / "default")
    monkeypatch.setattr(saves, "default_root", lambda: path)
    return path


def _cbz(path, names):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        for i, name in enumerate(names):
            zf.writestr(name, png(20 + i, 30, seed=i) if name.endswith(".png") else b"x")


def _library(root):
    series = os.path.join(root, "MangaK", "Test Camp")
    _cbz(os.path.join(series, "0002 Chapter 2.cbz"), ["001.png", "002.png"])
    _cbz(os.path.join(series, "0010 Chapter 10.cbz"), ["010.png", "2.png", "1.png",
                                                       "ComicInfo.xml", "__MACOSX/1.png",
                                                       ".hidden.png", "@eaDir/1.png/SYNOPHOTO_THUMB_M.png"])
    _cbz(os.path.join(series, "0001 Chapter 1.cbz"), ["001.png"])
    return series


def _q(**kw):
    return {"source": "MangaK", "series": "Test Camp", **kw}


# ---------------------------------------------------------------------------
# The save folder
# ---------------------------------------------------------------------------

def test_folder_defaults_then_picked_then_reset(client, root, tmp_path):
    r = client.get("/api/saved-comics/folder")
    assert r.json() == {"folder": root, "custom": False, "picked_missing": False}
    picked = tmp_path / "Manga"
    picked.mkdir()
    r = client.post("/api/saved-comics/folder", json={"folder": f"  {picked}  "})
    assert r.status_code == 200
    assert r.json() == {"folder": os.path.realpath(picked), "custom": True,
                        "picked_missing": False}
    assert saves.save_root() == os.path.realpath(picked)
    r = client.post("/api/saved-comics/folder", json={"folder": ""})
    assert r.json()["custom"] is False and saves.save_root() == root


def test_folder_must_be_an_existing_full_path(client, root, tmp_path):
    for bad in ("relative/path", str(tmp_path / "missing"), "C:\x01x"):
        r = client.post("/api/saved-comics/folder", json={"folder": bad})
        assert r.status_code == 422, bad
    assert client.post("/api/saved-comics/folder",
                       json={"folder": "/" + "x" * 1001}).status_code == 422
    assert client.get("/api/saved-comics/folder").json()["custom"] is False


@pytest.fixture
def unplugged(client, root, tmp_path):
    """The folder the owner picked, on a drive that is not there now."""
    picked = tmp_path / "USB"
    picked.mkdir()
    client.post("/api/saved-comics/folder", json={"folder": str(picked)})
    picked.rmdir()
    return os.path.realpath(picked)


def test_a_picked_folder_that_vanished_is_still_the_save_folder(client, root, unplugged):
    assert client.get("/api/saved-comics/folder").json() == {
        "folder": unplugged, "custom": True, "picked_missing": True}
    assert client.post("/api/saved-comics/folder/open", headers=LOCAL).status_code == 409
    assert not os.path.exists(unplugged) and not os.path.exists(root)
    assert client.post("/api/saved-comics/folder", json={"folder": ""}).json() == {
        "folder": root, "custom": False, "picked_missing": False}


def test_a_save_is_refused_while_the_picked_folder_is_missing(client, fakes, root, unplugged):
    fakes["comicx"] = _make("comicx", comic=True)
    body = {"series_id": "s1", "chapter_ids": ["c1"]}
    r = client.post("/api/sources/comicx/save", json=body)
    assert r.status_code == 409 and "save folder" in r.text and unplugged not in r.text
    assert fakes["comicx"].calls == [] and not os.path.exists(root) and not os.path.exists(unplugged)
    os.mkdir(unplugged)
    assert client.post("/api/sources/comicx/save", json=body).status_code == 200


def test_the_check_keeps_chapters_for_when_the_picked_folder_is_back(client, fakes, root, unplugged, monkeypatch):
    fakes["comicx"] = _make("comicx", comic=True)
    monkeypatch.setattr(registry, "is_enabled", lambda name: True)
    _track("comicx")
    store.set_tracked_save("comicx", "s1", True)

    def check():
        return chapter_check_service.run_check_cycle(adapter_factory=lambda n: fakes["comicx"]())

    summary = check()
    assert summary["saved"] == [] and "save folder" in summary["errors"]["Series T"]
    assert unplugged not in str(summary)
    # No page was asked for, and it is not the site that failed.
    assert fakes["comicx"].calls == [] and store.failing_saves() == {}
    assert store.save_pending_ids(store.list_tracked_series()[0]) == ["c2", "c10"]
    assert not os.path.exists(root) and not os.path.exists(unplugged)
    os.mkdir(unplugged)
    summary = check()
    assert summary["saved"] == ["Series T"] and summary["errors"] == {}
    assert sorted(os.listdir(os.path.join(unplugged, "Comicx", "Series T [s1]"))) == [
        "0002 第2章.cbz", "0003 第10章.cbz"]
    assert store.save_pending_ids(store.list_tracked_series()[0]) == []


@pytest.mark.parametrize("when", ["between chapters", "during a chapter"])
def test_a_folder_that_goes_missing_stops_the_save(client, fakes, root, unplugged, when):
    """An empty mount point is left where a network folder was: making the missing folders there
    would save the chapters where nobody looks for them."""
    import shutil
    from tests.test_api_sources_import import _result
    os.mkdir(unplugged)
    fake = fakes["comicx"] = _make("comicx", comic=True)
    pages, download = fake.get_pages, fake.download_page

    def get_pages(self, ch):
        if when == "between chapters" and ch.chapter_id == "c2":
            shutil.rmtree(unplugged)
        return pages(self, ch)

    def download_page(self, page):
        if when == "during a chapter" and page.chapter_id == "c2":
            shutil.rmtree(unplugged, ignore_errors=True)
        return download(self, page)

    fake.get_pages, fake.download_page = get_pages, download_page
    client.post("/api/sources/comicx/save", json={"series_id": "s1", "chapter_ids": ["c1", "c2", "c10"]})
    r, body = _result(client, "sources_save")
    assert [c["outcome"] for c in body["result"]["chapters"]] == ["saved", "failed", "not_attempted"]
    assert "save folder" in body["result"]["chapters"][1]["error"] and unplugged not in r.text
    assert fake.calls == ["c1", "c2"] and not os.path.exists(unplugged) and not os.path.exists(root)


def test_open_folder_creates_and_opens_it(client, root, monkeypatch):
    opened = []
    monkeypatch.setattr(saves, "_launch", opened.append)
    r = client.post("/api/saved-comics/folder/open", headers=LOCAL)
    assert r.status_code == 200 and r.json() == {"opened": True}
    assert opened == [root] and os.path.isdir(root)

    def broken(folder):
        raise OSError("no xdg-open")
    monkeypatch.setattr(saves, "_launch", broken)
    assert client.post("/api/saved-comics/folder/open", headers=LOCAL).status_code == 400


def test_folder_routes_are_pc_only_and_reading_needs_permissions():
    from api.auth import iter_route_declarations
    from api.api_config import ApiSettings
    from api.server import create_app
    decls = {(path, tuple(sorted(methods))): d
             for _r, path, methods, d in iter_route_declarations(create_app(ApiSettings()))
             if path.startswith("/api/saved-comics")}
    assert decls[("/api/saved-comics/folder", ("GET",))] == [("local_only", None)]
    assert decls[("/api/saved-comics/folder", ("POST",))] == [("local_only", None)]
    assert decls[("/api/saved-comics/folder/open", ("POST",))] == [("local_only", None)]
    assert decls[("/api/saved-comics/series", ("GET",))] == [("permission", "library.read")]
    assert decls[("/api/saved-comics/page", ("GET",))] == [("permission", "media.stream")]


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------

def test_series_and_chapters_in_natural_order(client, root):
    _library(root)
    os.makedirs(os.path.join(root, "MangaK", "Empty"))
    r = client.get("/api/saved-comics/series")
    assert r.status_code == 200 and root not in r.text
    [series] = r.json()
    assert (series["source"], series["series"], series["chapter_count"]) == ("MangaK", "Test Camp", 3)
    r = client.get("/api/saved-comics/chapters", params=_q())
    assert [(c["chapter"], c["title"], c["number"]) for c in r.json()["chapters"]] == [
        ("0001 Chapter 1", "Chapter 1", 1), ("0002 Chapter 2", "Chapter 2", 2),
        ("0010 Chapter 10", "Chapter 10", 10)]


def test_what_a_nas_adds_and_hidden_folders_are_not_listed(client, root):
    series = _library(root)
    for junk in ("@eaDir", "#recycle", "@Recycle", "#snapshot", ".@__thumb", ".hidden"):
        _cbz(os.path.join(root, junk, "Deleted", "0001 Old.cbz"), ["001.png"])
        _cbz(os.path.join(root, "MangaK", junk, "0001 Old.cbz"), ["001.png"])
    _cbz(os.path.join(series, "._0001 Chapter 1.cbz"), ["001.png"])
    listed = client.get("/api/saved-comics/series").json()
    assert [(s["source"], s["series"], s["chapter_count"]) for s in listed] == [("MangaK", "Test Camp", 3)]


def test_no_saves_yet_is_an_empty_library(client, root):
    assert client.get("/api/saved-comics/series").json() == []


def test_pages_skip_non_images_and_link_the_chapters_around(client, root):
    _library(root)
    r = client.get("/api/saved-comics/pages", params=_q(chapter="0010 Chapter 10"))
    body = r.json()
    assert r.status_code == 200 and root not in r.text
    assert [p["page"] for p in body["pages"]] == [1, 2, 3]
    # natural order: 1.png, 2.png, 010.png
    assert [p["width"] for p in body["pages"]] == [22, 21, 20]
    assert body["prev_chapter"] == "0002 Chapter 2" and body["next_chapter"] is None
    first = client.get("/api/saved-comics/pages", params=_q(chapter="0001 Chapter 1")).json()
    assert first["prev_chapter"] is None and first["next_chapter"] == "0002 Chapter 2"


def test_page_image_with_etag(client, root):
    _library(root)
    params = _q(chapter="0002 Chapter 2", page=2)
    r = client.get("/api/saved-comics/page", params=params)
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert r.headers["x-content-type-options"] == "nosniff"
    from PIL import Image
    assert Image.open(io.BytesIO(r.content)).size == (21, 30)
    again = client.get("/api/saved-comics/page", params=params,
                       headers={"If-None-Match": r.headers["etag"]})
    assert again.status_code == 304 and again.content == b""
    assert client.get("/api/saved-comics/page",
                      params=_q(chapter="0002 Chapter 2", page=3)).status_code == 404
    assert client.get("/api/saved-comics/page",
                      params=_q(chapter="0002 Chapter 2", page=0)).status_code == 422


def test_a_damaged_file_is_not_found(client, root):
    series = os.path.join(root, "MangaK", "Test Camp")
    os.makedirs(series)
    with open(os.path.join(series, "0001 Broken.cbz"), "wb") as fh:
        fh.write(b"not a zip")
    r = client.get("/api/saved-comics/pages", params=_q(chapter="0001 Broken"))
    assert r.status_code == 404 and root not in r.text


@pytest.mark.parametrize("params", [
    {"source": "..", "series": "Test Camp", "chapter": "0001 Chapter 1"},
    {"source": "MangaK", "series": "../MangaK/Test Camp", "chapter": "0001 Chapter 1"},
    {"source": "MangaK", "series": "Test Camp", "chapter": "../../secret"},
    {"source": "MangaK", "series": "Test Camp", "chapter": "a\\b"},
    {"source": "MangaK", "series": "Test Camp", "chapter": ".hidden"},
    {"source": "MangaK", "series": "Test Camp", "chapter": "x\x00y"},
    {"source": "D:Users", "series": "anna", "chapter": "0001 Chapter 1"},
    {"source": "MangaK", "series": "C:..", "chapter": "0001 Chapter 1"},
])
def test_names_that_are_not_one_plain_component_are_refused(client, root, params):
    _library(root)
    r = client.get("/api/saved-comics/pages", params=params)
    assert r.status_code in (404, 422) and root not in r.text
    r = client.get("/api/saved-comics/page", params={**params, "page": 1})
    assert r.status_code in (404, 422)


def test_a_path_on_another_drive_counts_as_outside_not_as_an_error(monkeypatch):
    from services import saved_comics_service as svc

    def other_drive(paths):
        raise ValueError("Paths don't have the same drive")

    monkeypatch.setattr(svc.os.path, "commonpath", other_drive)
    assert svc._inside("/saved", "/saved/x") is False


def test_a_link_out_of_the_save_folder_is_refused(client, root, tmp_path):
    outside = tmp_path / "outside"
    _cbz(str(outside / "0001 Secret.cbz"), ["001.png"])
    os.makedirs(os.path.join(root, "MangaK"))
    try:
        os.symlink(str(outside), os.path.join(root, "MangaK", "Linked"))
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not available")
    r = client.get("/api/saved-comics/pages",
                   params={"source": "MangaK", "series": "Linked", "chapter": "0001 Secret"})
    assert r.status_code == 404


def test_too_many_pages_is_refused(client, root, monkeypatch):
    _library(root)
    monkeypatch.setattr(library, "MAX_PAGES", 1)
    r = client.get("/api/saved-comics/pages", params=_q(chapter="0002 Chapter 2"))
    assert r.status_code == 422


# ---------------------------------------------------------------------------
# Tracked series: save new chapters as CBZ
# ---------------------------------------------------------------------------

def _track(name):
    known = [c for c in _chapters(name, "s1") if c.chapter_id == "c1"]
    store.track_series(name, "s1", "Series T", "", None, known_chapters=known)


def test_tracked_save_switch(client, fakes, root):
    fakes["comicx"] = _make("comicx", comic=True)
    fakes["novelx"] = _make("novelx")
    body = {"source": "comicx", "series_id": "s1", "save_cbz": True}
    assert client.post("/api/sources/tracked/save-cbz", json=body).status_code == 404
    _track("comicx")
    _track("novelx")
    r = client.post("/api/sources/tracked/save-cbz", json=body)
    assert r.status_code == 200
    assert {(t["source"], t["save_cbz"]) for t in r.json()} == {("comicx", True), ("novelx", False)}
    r = client.post("/api/sources/tracked/save-cbz", json={**body, "save_cbz": False})
    assert all(t["save_cbz"] is False for t in r.json())
    assert client.post("/api/sources/tracked/save-cbz",
                       json={**body, "source": "novelx"}).status_code == 400
    assert client.post("/api/sources/tracked/save-cbz",
                       json={**body, "source": "nope"}).status_code == 404
    assert client.post("/api/sources/tracked/save-cbz",
                       json={**body, "save_cbz": "yes"}).status_code == 422


def test_check_saves_new_chapters_of_series_that_ask_for_it(fakes, root, monkeypatch):
    fakes["comicx"] = _make("comicx", comic=True)
    monkeypatch.setattr(registry, "is_enabled", lambda name: True)
    _track("comicx")
    summary = chapter_check_service.run_check_cycle(adapter_factory=lambda n: fakes["comicx"]())
    assert summary["new"] == 2 and summary["saved"] == [] and not os.path.exists(root)
    # new chapters again, now with saving on
    store.set_tracked_save("comicx", "s1", True)
    with store.connect() as conn:
        conn.execute("DELETE FROM known_chapters WHERE chapter_id != 'c1'")
    summary = chapter_check_service.run_check_cycle(adapter_factory=lambda n: fakes["comicx"]())
    assert summary["new"] == 2 and summary["saved"] == ["Series T"] and summary["errors"] == {}
    folder = os.path.join(root, "Comicx", "Series T [s1]")
    assert sorted(os.listdir(folder)) == ["0002 第2章.cbz", "0003 第10章.cbz"]


def test_a_failed_save_is_reported_and_the_chapters_stay_announced(fakes, root, monkeypatch):
    err = SourceError("site down", FailureReason.SERVER_ERROR)
    fakes["comicx"] = _make("comicx", comic=True, fail={"c2": err})
    monkeypatch.setattr(registry, "is_enabled", lambda name: True)
    _track("comicx")
    store.set_tracked_save("comicx", "s1", True)
    summary = chapter_check_service.run_check_cycle(adapter_factory=lambda n: fakes["comicx"]())
    assert summary["new"] == 2 and summary["saved"] == ["Series T"]
    assert summary["errors"]["Series T"].startswith("Saving as CBZ: 1 chapter(s) not saved")
    assert store.known_chapter_ids("comicx", "s1") == {"c1", "c2", "c10"}


def test_a_failed_auto_save_is_retried_on_the_next_check(fakes, root, monkeypatch):
    fail = {"c2": SourceError("site down", FailureReason.SERVER_ERROR)}
    fakes["comicx"] = _make("comicx", comic=True, fail=fail)
    monkeypatch.setattr(registry, "is_enabled", lambda name: True)
    _track("comicx")
    store.set_tracked_save("comicx", "s1", True)
    chapter_check_service.run_check_cycle(adapter_factory=lambda n: fakes["comicx"]())
    folder = os.path.join(root, "Comicx", "Series T [s1]")
    assert os.listdir(folder) == ["0003 第10章.cbz"]
    assert store.save_pending_ids(store.list_tracked_series()[0]) == ["c2"]
    # No new chapters now, but the one that failed is saved this time.
    fail.clear()
    summary = chapter_check_service.run_check_cycle(adapter_factory=lambda n: fakes["comicx"]())
    assert summary["new"] == 0 and summary["saved"] == ["Series T"] and summary["errors"] == {}
    assert sorted(os.listdir(folder)) == ["0002 第2章.cbz", "0003 第10章.cbz"]
    assert store.save_pending_ids(store.list_tracked_series()[0]) == []
    # Nothing owed: a later check fetches no pages.
    fakes["comicx"].calls.clear()
    chapter_check_service.run_check_cycle(adapter_factory=lambda n: fakes["comicx"]())
    assert fakes["comicx"].calls == []


def test_turning_auto_save_off_drops_the_retries(fakes, root):
    fakes["comicx"] = _make("comicx", comic=True)
    _track("comicx")
    store.set_tracked_save("comicx", "s1", True)
    with store.connect() as conn:
        store.put_save_pending(conn, "comicx", "s1", ["c2", "c2", "c10"])
    assert store.save_pending_ids(store.list_tracked_series()[0]) == ["c2", "c10"]
    store.set_tracked_save("comicx", "s1", False)
    assert store.save_pending_ids(store.list_tracked_series()[0]) == []


def test_a_page_that_is_not_an_image_is_never_saved(client, fakes, root):
    Fake = _make("comicx", comic=True)
    Fake.download_page = lambda self, page: (b"<html>Too many requests</html>", ".webp")
    fakes["comicx"] = Fake
    client.post("/api/sources/comicx/save", json={"series_id": "s1", "chapter_ids": ["c1"]})
    from tests.test_api_sources_import import _result
    _, body = _result(client, "sources_save")
    [row] = body["result"]["chapters"]
    assert row["outcome"] == "failed" and "isn't an image" in row["error"]
    assert not os.path.exists(root) or not any(f for _, _, fs in os.walk(root) for f in fs)


def test_image_ext_reads_the_signature():
    assert saves.image_ext(png(4, 4)) == ".png"
    assert saves.image_ext(b"\xff\xd8\xff\xe0rest") == ".jpg"
    assert saves.image_ext(b"RIFF\x00\x00\x00\x00WEBPVP8 ") == ".webp"
    assert saves.image_ext(b"GIF89a....") == ".gif"
    assert saves.image_ext(b"\x00\x00\x00\x1cftypavif") == ".avif"
    for bad in (b"<!DOCTYPE html>", b"", b"RIFF\x00\x00\x00\x00WAVE", None):
        assert saves.image_ext(bad) == ""


# ---------------------------------------------------------------------------
# Who sees a saved series
# ---------------------------------------------------------------------------

MEMBER_A = {"user_id": 1, "is_admin": False, "is_local_owner": False}
MEMBER_B = {"user_id": 2, "is_admin": False, "is_local_owner": False}
PC_OWNER = {"user_id": None, "is_admin": True, "is_local_owner": True}
REMOTE_ADMIN = {"user_id": 3, "is_admin": True, "is_local_owner": False}
PC_ADMIN = {**REMOTE_ADMIN, "admin_override": True}


def test_a_member_sees_and_reads_only_the_series_they_saved(fakes, root):
    from lib.errors import NotFoundError
    _library(root)    # "Test Camp": saved before saves were recorded
    for series in ("A Series", "B Series"):
        _cbz(os.path.join(root, "MangaK", series, "0001 One.cbz"), ["001.png"])
    saves.record_saved_by("MangaK", "A Series", 1)
    saves.record_saved_by("MangaK", "B Series", 2)
    saves.record_saved_by("MangaK", "B Series", 2)

    def names(principal):
        return {s["series"] for s in library.list_series(principal)}
    assert names(MEMBER_A) == {"A Series"}
    assert names(MEMBER_B) == {"B Series"}
    assert names(REMOTE_ADMIN) == set()
    assert names(PC_OWNER) == names(PC_ADMIN) == names(None) == {
        "Test Camp", "A Series", "B Series"}

    for series, chapter in (("B Series", "0001 One"), ("Test Camp", "0001 Chapter 1")):
        for read in (lambda: library.list_chapters(MEMBER_A, "MangaK", series),
                     lambda: library.chapter_pages(MEMBER_A, "MangaK", series, chapter),
                     lambda: library.page_image(MEMBER_A, "MangaK", series, chapter, 1)):
            with pytest.raises(NotFoundError) as err:
                read()
            assert err.value.message == "No such saved series."   # as if it weren't there
        assert library.page_image(PC_OWNER, "MangaK", series, chapter, 1)[1] == "image/png"
    assert library.page_image(MEMBER_A, "MangaK", "A Series", "0001 One", 1)[1] == "image/png"
    assert [c["chapter"] for c in library.list_chapters(MEMBER_A, "MangaK", "A Series")[
        "chapters"]] == ["0001 One"]


def test_a_save_records_who_it_was_for_once_a_chapter_is_there(fakes, root, monkeypatch):
    fakes["comicx"] = _make("comicx", comic=True,
                            fail={"c2": SourceError("site down", FailureReason.SERVER_ERROR)})
    folder = ("Comicx", "Series T [s1]")
    saves.save_series_chapters(fakes["comicx"](), "comicx", "s1", ["c2"], root=root,
                               owner_user_id=7)
    assert saves.series_saved_by(7) == set()       # nothing was saved
    saves.save_series_chapters(fakes["comicx"](), "comicx", "s1", ["c1"], root=root,
                               owner_user_id=5)
    assert saves.series_saved_by(5) == {folder}
    # Asking for a chapter someone else already saved counts too.
    rows, _ = saves.save_series_chapters(fakes["comicx"](), "comicx", "s1", ["c1"], root=root,
                                         owner_user_id=6)
    assert rows[0]["outcome"] == "skipped" and saves.series_saved_by(6) == {folder}
    saves.save_series_chapters(fakes["comicx"](), "comicx", "s1", ["c10"], root=root)
    with store.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM saved_series_owners").fetchone()[0] == 2


def _save_listing(fakes, root, titles):
    """Saves every chapter of a site whose list is `titles`; the outcomes by title."""
    fake = fakes["comicx"] = _make("comicx", comic=True)
    fake.get_chapters = lambda self, sid: [
        ChapterInfo("comicx", sid, f"id{i}", t, f"https://fake.invalid/{i}")
        for i, t in enumerate(titles)]
    rows, _ = saves.save_series_chapters(fake(), "comicx", "s1",
                                         [f"id{i}" for i in range(len(titles))], root=root)
    return [r["outcome"] for r in rows]


def _saved_files(root):
    return sorted(os.listdir(os.path.join(root, "Comicx", "Series T [s1]")))


def test_a_chapter_inserted_mid_list_does_not_save_the_later_ones_again(fakes, root):
    # "?" can't be in a file name, so the saved name differs from the site's title.
    assert _save_listing(fakes, root, ["Chapter 10", "Chapter 11", "Epilogue?"]) == ["saved"] * 3
    assert _save_listing(fakes, root, ["Chapter 10", "Chapter 10.5", "第11话", "Epilogue?"]) == [
        "skipped", "saved", "skipped", "skipped"]
    assert _saved_files(root) == ["0001 Chapter 10.cbz", "0002 Chapter 10.5.cbz",
                                  "0002 Chapter 11.cbz", "0003 Epilogue.cbz"]


def test_a_new_chapter_with_a_saved_ones_number_is_saved(fakes, root):
    # The site put one in the middle and gave every later chapter the next number.
    assert _save_listing(fakes, root, ["Chapter 4", "Chapter 5: Rain", "Chapter 6: Sun"]) == ["saved"] * 3
    assert _save_listing(fakes, root, ["Chapter 4", "Chapter 5: Snow", "Chapter 6: Rain", "Chapter 7: Sun"]) == [
        "skipped", "saved", "saved", "saved"]
    # The later ones have files under their new numbers now, so once is enough.
    assert _save_listing(fakes, root, ["Chapter 4", "Chapter 5: Snow", "Chapter 6: Rain", "Chapter 7: Sun"]) == [
        "skipped"] * 4


@pytest.mark.parametrize("saved, listed, outcomes", [
    # Another name for the same chapter: translated, corrected or left out.
    (["Chapter 5: Rain"], ["第5话 雨"], ["skipped"]),
    (["Chapter 5: Rain"], ["Chapter 5", "Chapter 6: Sun"], ["skipped", "saved"]),
    # The last chapter so far lost its "End", and the real last one has it now.
    (["Chapter 40 End"], ["Chapter 40", "Chapter 80 End"], ["skipped", "saved"]),
    # Only the newest chapter is called that, until its real name is known.
    (["Chapter 9: Wind", "Chapter 10 RAW"], ["Chapter 9: Wind", "Chapter 10: Rain", "Chapter 11 RAW"],
     ["skipped", "saved", "saved"]),
    # A name two chapters share says nothing.
    (["Chapter 5: Rain"], ["Chapter 5: Snow", "Chapter 6: Rain", "Chapter 7: Rain"], ["skipped", "saved", "saved"]),
    # Both are listed with their own number.
    (["Chapter 5: Rain"], ["Chapter 5: Rain", "Chapter 5: Snow"], ["skipped", "saved"]),
    # No name at all to go by.
    (["Chapter 5", "Chapter 6"], ["Chapter 5", "Chapter 6", "Chapter 7"], ["skipped", "skipped", "saved"]),
])
def test_a_saved_chapter_with_another_name_now(fakes, root, saved, listed, outcomes):
    _save_listing(fakes, root, saved)
    assert _save_listing(fakes, root, listed) == outcomes


def test_a_chapter_number_listed_twice_is_still_saved_twice(fakes, root):
    assert _save_listing(fakes, root, ["Chapter 1"]) == ["saved"]
    # A second season's Chapter 1 arrives first in the list: neither can be told from the file.
    assert _save_listing(fakes, root, ["Season 2", "Chapter 1", "Chapter 1"]) == ["saved"] * 3
    # Twice in the folder: the one the site still lists goes by its exact file name.
    assert _save_listing(fakes, root, ["A", "B", "C", "Chapter 1"]) == ["saved"] * 4
    assert _save_listing(fakes, root, ["A", "B", "C", "Chapter 1"]) == ["skipped"] * 4


@pytest.mark.parametrize("first, second", [
    ("第5話①", "第5話②"), ("第5話 前編", "第5話 後編"), ("第5話(1)", "第5話(2)"), ("第5話 旅立ち①", "第5話 旅立ち②"),
    ("第5話 旅立ち 前編", "第5話 旅立ち 後編"), ("第5話 前編 旅立ち", "第5話 後編 帰郷"),
    ("第5话（一）", "第5话（二）"), ("第5话 上 夜雨", "第5话 下 夜雨"),
    ("5화 (상)", "5화 (하)"), ("5화 전편", "5화 후편"), ("Chapter 5a", "Chapter 5b"),
    ("Chapter 5: Rain (1/2)", "Chapter 5: Rain (2/2)"), ("Chapter 5 Part One", "Chapter 5 Part Two"),
    # The whole chapter is not one half of it, and one half is not the whole.
    ("第5話 旅立ち①", "第5話 旅立ち"), ("第5話", "第5話 後編"),
])
def test_one_part_of_a_split_chapter_is_not_taken_for_another(fakes, root, first, second):
    # A site that keeps only its newest chapters free lists the second part without the first.
    assert _save_listing(fakes, root, [first]) == ["saved"]
    assert _save_listing(fakes, root, [second]) == ["saved"]
    assert _save_listing(fakes, root, ["第4.5話", first, second]) == ["saved", "skipped", "skipped"]


def test_a_file_that_can_be_either_part_of_a_chapter_is_taken_for_neither(fakes, root):
    # The site gave its first part the part's name once the second one was out.
    assert _save_listing(fakes, root, ["第5話"]) == ["saved"]
    assert _save_listing(fakes, root, ["第5話 旅立ち①", "第5話 旅立ち②"]) == ["saved"] * 2
    assert _save_listing(fakes, root, ["第4話", "第5話 旅立ち①", "第5話 旅立ち②"]) == ["saved", "skipped", "skipped"]


def test_a_second_part_is_not_taken_for_a_file_that_names_no_part(fakes, root):
    assert _save_listing(fakes, root, ["第5話", "第5話 旅立ち①"]) == ["saved"] * 2
    assert _save_listing(fakes, root, ["第5話 旅立ち②"]) == ["saved"]


def test_a_saved_file_without_pictures_does_not_count_as_the_chapter(fakes, root):
    _cbz(os.path.join(root, "Comicx", "Series T [s1]", "0009 Chapter 1.cbz"), ["ComicInfo.xml"])
    assert _save_listing(fakes, root, ["Chapter 1"]) == ["saved"]


def test_the_chapter_check_saves_for_whoever_turned_saving_on(fakes, root, monkeypatch):
    fakes["comicx"] = _make("comicx", comic=True)
    monkeypatch.setattr(registry, "is_enabled", lambda name: True)
    _track("comicx")
    store.set_tracked_save("comicx", "s1", True, by_user_id=4)
    chapter_check_service.run_check_cycle(adapter_factory=lambda n: fakes["comicx"]())
    assert saves.series_saved_by(4) == {("Comicx", "Series T [s1]")}
    assert {s["series"] for s in library.list_series(
        {"user_id": 4, "is_admin": False, "is_local_owner": False})} == {"Series T [s1]"}


def test_an_old_sources_db_gains_the_saved_by_column_and_table(fakes):
    import sqlite3
    store.connect().close()
    with sqlite3.connect(store.db_path()) as conn:
        conn.execute("DROP TABLE saved_series_owners")
        conn.execute("ALTER TABLE tracked_series DROP COLUMN save_cbz_by_user_id")
    store._initialised.clear()   # the next process start: migrations run again
    for _ in range(2):
        with store.connect() as conn:
            cols = [r["name"] for r in conn.execute("PRAGMA table_info(tracked_series)")]
        assert cols.count("save_cbz_by_user_id") == 1
    saves.record_saved_by("Site", "S", 9)
    assert saves.series_saved_by(9) == {("Site", "S")}
