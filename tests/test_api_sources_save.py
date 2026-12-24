"""Saving a comic series' chapters as CBZ files
(POST /api/sources/{name}/save, services/sources_save_service.py).
Fake adapters, no network; files go to a temp folder."""
import os
import threading
import zipfile

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from services import sources_save_service as save
from sources.models import FailureReason, SourceError
from tests.test_api_sources_import import _make, _result, client, fakes  # noqa: F401
from tests.job_helpers import wait_for_job

JOB = "sources_save"


@pytest.fixture
def root(tmp_path, monkeypatch):
    path = str(tmp_path / "saved")
    monkeypatch.setattr(save, "default_root", lambda: path)
    return path


def _start(client, name, ids, series="s1"):
    return client.post(f"/api/sources/{name}/save", json={"series_id": series, "chapter_ids": ids})


def _files(root):
    out = []
    for d, _, names in os.walk(root):
        out += [os.path.relpath(os.path.join(d, n), root) for n in names]
    return sorted(out)


def test_saves_chosen_chapters_as_cbz_in_reading_order(client, fakes, root):
    fakes["comicx"] = _make("comicx", comic=True)
    r = _start(client, "comicx", ["c10", "c1"])
    assert r.status_code == 200 and r.json()["job_id"] == JOB
    r, body = _result(client, JOB)
    res = body["result"]
    assert res["kind"] == "chapter_save" and res["saved_count"] == 2
    assert [c["chapter_id"] for c in res["chapters"]] == ["c1", "c10"]
    assert root not in r.text
    assert _files(root) == [os.path.join("Comicx", "Series T [s1]", "0001 第1章.cbz"),
                            os.path.join("Comicx", "Series T [s1]", "0003 第10章.cbz")]
    with zipfile.ZipFile(os.path.join(root, "Comicx", "Series T [s1]", "0001 第1章.cbz")) as zf:
        assert zf.namelist() == ["001.png", "002.png", "ComicInfo.xml"]
        info = zf.read("ComicInfo.xml").decode()
        assert "<Series>Series T</Series>" in info and "<Number>1</Number>" in info
        assert "<Notes>Comicx series s1</Notes>" in info
        assert zf.read("001.png").startswith(b"\x89PNG")


def test_saving_again_skips_existing_files(client, fakes, root):
    calls = []
    fakes["comicx"] = _make("comicx", comic=True, calls=calls)
    _start(client, "comicx", ["c1"])
    wait_for_job(JOB, missing_ok=True)
    _start(client, "comicx", ["c1", "c2"])
    _, body = _result(client, JOB)
    outcomes = {c["chapter_id"]: c["outcome"] for c in body["result"]["chapters"]}
    assert outcomes == {"c1": "skipped", "c2": "saved"}
    assert calls == ["c1", "c2"]


def test_a_disk_error_shows_the_reason_but_never_the_file_path(client, fakes, root, monkeypatch):
    fakes["comicx"] = _make("comicx", comic=True)

    def boom(path, *a, **k):
        raise PermissionError(13, "Access is denied", path)

    monkeypatch.setattr(save, "write_cbz", boom)
    _start(client, "comicx", ["c1"])
    r, body = _result(client, JOB)
    row = body["result"]["chapters"][0]
    assert row["outcome"] == "failed" and "Access is denied" in row["error"]
    assert "Series T" not in r.text and root not in r.text and ".cbz" not in row["error"]


def test_a_chapter_with_too_many_pages_is_not_saved(client, fakes, root, monkeypatch):
    fakes["comicx"] = _make("comicx", comic=True)
    monkeypatch.setattr(save, "MAX_CHAPTER_PAGES", 1)
    _start(client, "comicx", ["c1"])
    _, body = _result(client, JOB)
    row = body["result"]["chapters"][0]
    assert row["outcome"] == "failed" and "too many pages" in row["error"]
    assert _files(root) == []


def test_a_chapter_over_the_total_size_cap_is_not_saved(client, fakes, root, monkeypatch):
    """Pages are held in memory until the CBZ is written: a chapter whose pages
    add up past the cap fails before anything is written."""
    from tests.sources_helpers import png
    fakes["comicx"] = _make("comicx", comic=True)
    # The fake chapter's two pages, one byte over the cap.
    monkeypatch.setattr(save, "MAX_CHAPTER_BYTES", len(png(20, 30, seed=0)) + len(png(20, 30, seed=1)) - 1)
    _start(client, "comicx", ["c1"])
    _, body = _result(client, JOB)
    row = body["result"]["chapters"][0]
    assert row["outcome"] == "failed" and "too large to save" in row["error"]
    assert _files(root) == []


def test_a_chapter_that_never_reached_the_disk_is_not_saved(client, fakes, root, monkeypatch):
    """Renamed anyway, a power cut leaves an empty file under the chapter's name."""
    import errno
    fakes["comicx"] = _make("comicx", comic=True)
    fsync, flushed = os.fsync, []

    def failing(fd):
        flushed.append(os.fstat(fd).st_size)
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(os, "fsync", failing)
    _start(client, "comicx", ["c1"])
    _, body = _result(client, JOB)
    monkeypatch.setattr(os, "fsync", fsync)
    assert body["result"]["chapters"][0]["outcome"] == "failed"
    assert _files(root) == []
    _start(client, "comicx", ["c1"])
    _, body = _result(client, JOB)
    assert body["result"]["chapters"][0]["outcome"] == "saved"
    # The whole file was flushed, not a part of it.
    assert flushed == [os.path.getsize(_cbz_path(root))]


def test_failed_chapter_leaves_no_partial_file(client, fakes, root):
    err = SourceError("site down", FailureReason.SERVER_ERROR)
    fakes["comicx"] = _make("comicx", comic=True, fail={"c2": err})
    _start(client, "comicx", ["c1", "c2", "c10"])
    _, body = _result(client, JOB)
    res = body["result"]
    assert [c["outcome"] for c in res["chapters"]] == ["saved", "failed", "saved"]
    assert res["partial"] is True
    assert not any(f.endswith(".part") for f in _files(root))
    assert len(_files(root)) == 2


def test_unknown_chapter_ids_are_not_found(client, fakes, root):
    fakes["comicx"] = _make("comicx", comic=True)
    _start(client, "comicx", ["c1", "gone"])
    _, body = _result(client, JOB)
    assert body["result"]["chapters"][-1] == {"chapter_id": "gone", "title": "",
                                              "outcome": "not_found"}


def test_cancel_stops_and_lists_the_rest_as_not_attempted(client, fakes, root):
    gate = threading.Event()
    fakes["comicx"] = _make("comicx", comic=True, gate=gate)
    _start(client, "comicx", ["c1", "c2"])
    import background_jobs
    background_jobs.request_cancel(JOB)
    gate.set()
    _, body = _result(client, JOB)
    res = body["result"]
    assert res["cancelled"] is True
    assert {c["outcome"] for c in res["chapters"]} == {"not_attempted"}
    assert _files(root) == []


def test_text_sources_and_bad_ids_are_refused(client, fakes, root):
    fakes["novelx"] = _make("novelx")
    fakes["comicx"] = _make("comicx", comic=True)
    assert _start(client, "novelx", ["c1"]).status_code == 400
    assert _start(client, "comicx", ["../x"]).status_code == 422
    assert _start(client, "comicx", ["c1"], series="//evil").status_code == 422
    assert _start(client, "nope", ["c1"]).status_code == 404


def test_one_save_at_a_time(client, fakes, root):
    gate = threading.Event()
    fakes["comicx"] = _make("comicx", comic=True, gate=gate)
    assert _start(client, "comicx", ["c1"]).status_code == 200
    assert _start(client, "comicx", ["c2"]).status_code == 409
    gate.set()
    wait_for_job(JOB, missing_ok=True)


class TestNames:
    def test_site_text_becomes_a_safe_file_name(self):
        assert save.safe_name('a/b\\c:d*?"<>|e', "x") == "a b c d e"
        assert save.safe_name("..", "x") == "x"
        assert save.safe_name("  ", "x") == "x"
        assert save.safe_name("CON", "x") == "CON_"
        assert save.safe_name("CON.Air", "x") == "CON_.Air"
        assert save.safe_name("aux. Chapter 1", "x") == "aux_. Chapter 1"
        assert save.safe_name("LPT\u00b9", "x") == "LPT\u00b9_"
        assert save.safe_name("Console", "x") == "Console"
        assert save.safe_name("Chapter 1...", "x") == "Chapter 1"
        assert len(save.safe_name("y" * 500, "x")) == save.MAX_NAME

    def test_series_with_the_same_cleaned_title_get_separate_folders(self, tmp_path):
        a = save.chapter_path(str(tmp_path), "S", "Who? Me", "id-1", 1, "Chapter 1")
        b = save.chapter_path(str(tmp_path), "S", "Who: Me", "id-2", 1, "Chapter 1")
        assert os.path.dirname(a) != os.path.dirname(b)
        assert os.path.basename(os.path.dirname(a)) == "Who Me [id-1]"

    def test_paths_stay_inside_the_save_folder(self, tmp_path):
        path = save.chapter_path(str(tmp_path), "../..", "../../etc", "../x", 7, "../passwd")
        assert os.path.commonpath([str(tmp_path), path]) == str(tmp_path)
        assert os.path.basename(path) == "0007 passwd.cbz"


def _cbz_path(root):
    return os.path.join(root, "Comicx", "Series T [s1]", "0001 第1章.cbz")


def test_a_chapter_with_no_pages_fails_and_writes_nothing(client, fakes, root):
    fakes["comicx"] = _make("comicx", comic=True)
    fakes["comicx"].get_pages = lambda self, ch: []
    _start(client, "comicx", ["c1"])
    _, body = _result(client, JOB)
    row = body["result"]["chapters"][0]
    assert row["outcome"] == "failed" and "no pages" in row["error"]
    assert body["result"]["saved_count"] == 0
    assert _files(root) == []


def test_an_empty_leftover_cbz_is_replaced_on_the_next_save(client, fakes, root):
    fakes["comicx"] = _make("comicx", comic=True)
    os.makedirs(os.path.dirname(_cbz_path(root)))
    with zipfile.ZipFile(_cbz_path(root), "w") as zf:
        zf.writestr("ComicInfo.xml", "<ComicInfo/>")
    _start(client, "comicx", ["c1"])
    _, body = _result(client, JOB)
    assert body["result"]["chapters"][0]["outcome"] == "saved"
    with zipfile.ZipFile(_cbz_path(root)) as zf:
        assert zf.namelist() == ["001.png", "002.png", "ComicInfo.xml"]


def test_an_unreadable_leftover_file_is_replaced_and_a_good_one_kept(client, fakes, root):
    fakes["comicx"] = _make("comicx", comic=True)
    os.makedirs(os.path.dirname(_cbz_path(root)))
    with open(_cbz_path(root), "wb") as f:
        f.write(b"not a zip")
    _start(client, "comicx", ["c1"])
    _, body = _result(client, JOB)
    assert body["result"]["chapters"][0]["outcome"] == "saved"
    _start(client, "comicx", ["c1"])
    _, body = _result(client, JOB)
    assert body["result"]["chapters"][0]["outcome"] == "skipped"
