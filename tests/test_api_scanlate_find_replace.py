"""Chapter-wide find and replace of a comic's English: preview, apply with a count guard, undo."""

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
pytest.importorskip("PIL")

import db
from services import scanlate_render_service as render_svc
from tests.test_api_comic_region_edit import _page, client  # noqa: F401


@pytest.fixture
def renders(monkeypatch):
    seen = []
    monkeypatch.setattr(render_svc, "start_render", lambda d, page_ids=None: seen.append(page_ids) or {"job_id": "x"})
    return seen


def _post(client, did, path, body):
    return client.post(f"/api/scanlate/dramas/{did}/replace-text{path}", json=body)


def _texts(pid):
    return [b["translated_text"] for b in db.load_bubbles(pid)]


REQ = {"find": "hello", "replace": "Hi"}


def test_preview_counts_and_writes_nothing(client, renders):
    did, pid, _ids = _page()          # boxes say "Hello" and "Bye"
    r = _post(client, did, "/preview", REQ)
    assert r.status_code == 200 and r.json()["matches"] == 1 and r.json()["pages"] == 1
    assert r.json()["samples"][0]["after"] == "Hi" and _texts(pid) == ["Hello", "Bye"] and renders == []


def test_case_and_whole_word_options(client, renders):
    did, pid, _ids = _page()
    assert _post(client, did, "/preview", {**REQ, "case_sensitive": True}).json()["matches"] == 0
    assert _post(client, did, "/preview", {"find": "ell", "replace": "x", "whole_word": True}).json()["matches"] == 0
    assert _post(client, did, "/preview", {"find": "ell", "replace": "x"}).json()["matches"] == 1


def test_the_replacement_is_plain_text(client, renders):
    did, pid, _ids = _page()
    r = _post(client, did, "", {**REQ, "replace": r"\1 \n", "expected_matches": 1})
    assert r.status_code == 200
    assert _texts(pid)[0] == r"\1 \n"


def test_apply_changes_the_boxes_redraws_them_and_undo_puts_them_back(client, renders):
    did, pid, _ids = _page()
    r = _post(client, did, "", {**REQ, "expected_matches": 1})
    assert r.status_code == 200 and r.json()["render_started"] is True and renders == [[pid]]
    assert _texts(pid) == ["Hi", "Bye"]
    changed = r.json()["changed"]
    u = _post(client, did, "/undo", {"changes": changed})
    assert u.json()["restored"] == 1 and _texts(pid) == ["Hello", "Bye"]


def test_undo_leaves_a_box_edited_since(client, renders):
    did, pid, ids = _page()
    changed = _post(client, did, "", {**REQ, "expected_matches": 1}).json()["changed"]
    db.edit_region(pid, ids[0], {"translated_text": "Hey you"}, int(db.get_page(pid)["rev"]))
    u = _post(client, did, "/undo", {"changes": changed}).json()
    assert u["restored"] == 0 and u["skipped"] == 1 and _texts(pid)[0] == "Hey you"


def test_apply_is_refused_when_the_match_count_moved(client, renders):
    did, pid, _ids = _page()
    r = _post(client, did, "", {**REQ, "expected_matches": 3})
    assert r.status_code == 409 and _texts(pid) == ["Hello", "Bye"]


def test_undo_ignores_boxes_of_another_title(client, renders):
    did, pid, ids = _page()
    other, opid, oids = _page()
    change = {"page_id": opid, "region_id": oids[0], "before": "Nope", "after": "Hello"}
    assert _post(client, did, "/undo", {"changes": [change]}).json()["restored"] == 0
    assert _texts(opid)[0] == "Hello"
