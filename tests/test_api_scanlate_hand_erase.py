"""POST /api/scanlate/dramas/{id}/pages/{page}/erase (Remove brush): saving, undo, and the painting itself."""

import numpy as np
import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
pytest.importorskip("PIL")
cv2 = pytest.importorskip("cv2")

import db
from scanlate import scanlate_hand_erase
from services import scanlate_render_service as render_svc
from tests.test_api_comic_region_edit import _page, _undo, client  # noqa: F401


@pytest.fixture
def renders(monkeypatch):
    seen = []
    monkeypatch.setattr(render_svc, "start_render", lambda d, p=None: seen.append(p) or {"job_id": "x"})
    return seen


def _erase(client, did, pid, rev, strokes):
    return client.post(f"/api/scanlate/dramas/{did}/pages/{pid}/erase",
                       json={"expected_rev": rev, "strokes": strokes})


def _rev(pid):
    return int(db.get_page(pid).get("rev") or 0)


STROKE = {"r": 6, "p": [[20, 30], [60, 30]]}


def test_strokes_are_saved_the_page_rerenders_and_undo_takes_them_back(client, renders):
    did, pid, _ids = _page()
    r = _erase(client, did, pid, _rev(pid), [STROKE])
    assert r.status_code == 200, r.text
    assert db.load_erase_marks(db.get_page(pid)) == [STROKE] and renders == [pid]
    assert r.json()["undo_depth"] >= 1
    u = _undo(client, did, pid, r.json()["rev"])
    assert u.status_code == 200, u.text
    assert db.load_erase_marks(db.get_page(pid)) == []


def test_strokes_add_up_and_undo_takes_only_the_last_batch(client, renders):
    did, pid, _ids = _page()
    _erase(client, did, pid, _rev(pid), [STROKE])
    second = {"r": 3, "p": [[5, 5]]}
    r = _erase(client, did, pid, _rev(pid), [second])
    assert db.load_erase_marks(db.get_page(pid)) == [STROKE, second]
    assert _undo(client, did, pid, r.json()["rev"]).status_code == 200
    assert db.load_erase_marks(db.get_page(pid)) == [STROKE]


def test_points_off_the_page_are_pulled_inside(client, renders):
    did, pid, _ids = _page()  # the test page is 200 x 120
    assert _erase(client, did, pid, _rev(pid), [{"r": 4, "p": [[-10, 500], [900, -3]]}]).status_code == 200
    assert db.load_erase_marks(db.get_page(pid))[0]["p"] == [[0, 119], [199, 0]]


def test_stale_rev_is_409_and_nothing_is_saved(client, renders):
    did, pid, _ids = _page()
    assert _erase(client, did, pid, _rev(pid) + 3, [STROKE]).status_code == 409
    assert db.load_erase_marks(db.get_page(pid)) == [] and renders == []


@pytest.mark.parametrize("stroke", [
    {"r": 0, "p": [[1, 1]]}, {"r": 201, "p": [[1, 1]]}, {"r": 5, "p": []},
    {"r": 5, "p": [[1]]}, {"r": 5, "p": [[1, 2, 3]]}, {"r": 5, "p": [[1, 1]] * 401}])
def test_bad_strokes_are_422(client, renders, stroke):
    did, pid, _ids = _page()
    assert _erase(client, did, pid, _rev(pid), [stroke]).status_code == 422
    assert db.load_erase_marks(db.get_page(pid)) == []


def test_too_many_strokes_are_refused(client, renders, monkeypatch):
    monkeypatch.setattr(scanlate_hand_erase, "MAX_STROKES_PER_PAGE", 2)
    did, pid, _ids = _page()
    assert _erase(client, did, pid, _rev(pid), [STROKE, STROKE]).status_code == 200
    assert _erase(client, did, pid, _rev(pid), [STROKE]).status_code == 422
    assert len(db.load_erase_marks(db.get_page(pid))) == 2


def test_undo_refuses_to_overwrite_a_write_made_after_the_strokes(client, renders):
    did, pid, (r1, _r2) = _page()
    _erase(client, did, pid, _rev(pid), [STROKE])
    # save_bubbles reissues every id without bumping rev, which breaks the undo chain
    db.save_bubbles(pid, db.load_bubbles(pid))
    u = _undo(client, did, pid, _rev(pid))
    assert u.status_code == 409
    assert db.load_erase_marks(db.get_page(pid)) == [STROKE]


def test_a_malformed_stored_value_counts_as_no_strokes():
    assert db.load_erase_marks({"erase_marks": "{not json"}) == []
    assert db.load_erase_marks({"erase_marks": '[{"r": 0, "p": [[1, 1]]}, 5]'}) == []
    assert db.load_erase_marks({}) == []


def test_paint_out_clears_the_brushed_mark_and_leaves_the_rest(monkeypatch):
    # No model weights in the test run, so this is the OpenCV path.
    from scanlate import scanlate_inpaint
    monkeypatch.setattr(scanlate_inpaint, "_resolve_inpaint_backend", lambda backend: "cv")
    page = np.full((120, 200, 3), 255, np.uint8)
    cv2.putText(page, "X", (20, 60), cv2.FONT_HERSHEY_SIMPLEX, 1.5, (0, 0, 0), 3)
    cv2.rectangle(page, (150, 80), (180, 110), (0, 0, 0), -1)   # untouched mark elsewhere
    assert (page[30:70, 15:60] < 128).any()
    assert scanlate_hand_erase.paint_out(page, [{"r": 24, "p": [[34, 44]]}]) is False
    assert not (page[30:70, 15:60] < 128).any()
    assert (page[80:110, 150:180] < 128).all()


def test_stroke_mask_covers_the_line_between_points_by_the_radius():
    mask = scanlate_hand_erase.stroke_mask((50, 100, 3), [{"r": 3, "p": [[10, 25], [90, 25]]}])
    assert mask[25, 50] == 255 and mask[28, 50] == 255 and mask[35, 50] == 0 and mask[25, 95] == 0


def test_render_all_includes_a_page_that_has_only_strokes(client, renders):
    did, pid, _ids = _page()
    db.save_bubbles(pid, [])
    db.add_erase_marks(pid, [STROKE], _rev(pid), 300)
    assert render_svc._pages_with_work(did) == {pid}


def test_a_restore_stroke_is_saved_marked_and_an_erase_stays_unmarked(client, renders):
    did, pid, _ids = _page()
    restore = {"r": 5, "p": [[10, 10]], "m": "restore"}
    assert _erase(client, did, pid, _rev(pid), [STROKE, restore]).status_code == 200
    assert db.load_erase_marks(db.get_page(pid)) == [STROKE, restore]
    assert _erase(client, did, pid, _rev(pid), [{"r": 5, "p": [[1, 1]], "m": "paint"}]).status_code == 422


def test_restore_puts_the_original_back_and_order_decides(monkeypatch):
    from scanlate import scanlate_inpaint
    monkeypatch.setattr(scanlate_inpaint, "_resolve_inpaint_backend", lambda backend: "cv")
    original = np.full((120, 200, 3), 255, np.uint8)
    cv2.rectangle(original, (20, 30), (60, 70), (0, 0, 0), -1)
    erase = {"r": 40, "p": [[40, 50]]}
    restore = {"r": 10, "p": [[40, 50]], "m": "restore"}

    page = original.copy()
    scanlate_hand_erase.apply_strokes(page, [erase, restore], original.copy())
    assert (page[50, 40] == 0).all() and (page[35, 25] == 255).all()   # restored inside, still erased round it

    page = original.copy()
    scanlate_hand_erase.apply_strokes(page, [restore, erase], original.copy())
    assert (page[50, 40] == 255).all()                                  # a later erase wins

    page = original.copy()
    scanlate_hand_erase.apply_strokes(page, [restore], None)           # nothing to restore from: left alone
    assert (page == original).all()


def test_a_clean_while_the_title_job_runs_says_no_render_started(client, monkeypatch):
    from jobs import job_launch
    did, pid, _ids = _page()
    monkeypatch.setattr(job_launch, "start_job", lambda *a, **k: False)
    r = _erase(client, did, pid, _rev(pid), [STROKE])
    assert r.status_code == 200 and r.json()["render_started"] is False
    assert db.load_erase_marks(db.get_page(pid)) == [STROKE]


def test_a_page_whose_last_box_was_deleted_is_rendered_back_to_the_original(client):
    did, pid, ids = _page()
    db.update_page(pid, rendered_filename="pages/gone.png")
    db.save_bubbles(pid, [])
    assert pid in render_svc._pages_with_work(did)


def test_export_draws_a_page_that_has_only_brush_strokes_and_drops_a_stale_picture(client, monkeypatch):
    import zipfile
    from PIL import Image
    from scanlate import scanlate_inpaint
    from services import artifact_service
    monkeypatch.setattr(scanlate_inpaint, "_resolve_inpaint_backend", lambda backend: "cv")
    did, pid, _ids = _page()
    db.save_bubbles(pid, [])
    path = db.get_page(pid)["filename"]
    src = Image.open(f"{db.drama_dir(did)}/{path}").convert("RGB")
    src.paste((0, 0, 0), (50, 50, 70, 70))
    src.save(f"{db.drama_dir(did)}/{path}")
    db.add_erase_marks(pid, [{"r": 20, "p": [[60, 60]]}], _rev(pid), 300)
    render_svc._export_job("scanlate_%d" % did, did, ["zip"], True)
    z = zipfile.ZipFile(artifact_service.output_path(did, "scanlate_zip", "typeset_pages.zip"))
    import io
    exported = Image.open(io.BytesIO(z.read(z.namelist()[0]))).convert("L")
    assert exported.getpixel((60, 60)) > 200   # the brushed mark is gone from the export too


def test_checked_mark_sets_clears_and_leaves_the_rev_alone(client, renders):
    did, pid, _ids = _page()
    rev = _rev(pid)
    url = f"/api/scanlate/dramas/{did}/pages/{pid}/checked"
    assert client.post(url, json={"checked": True}).json() == {"page_id": pid, "checked": True}
    assert db.get_page(pid).get("checked") == 1 and _rev(pid) == rev
    assert client.get(f"/api/scanlate/dramas/{did}/pages").json()["pages"][0]["checked"] is True
    assert client.post(url, json={"checked": False}).json()["checked"] is False
    assert client.post(f"/api/scanlate/dramas/{did}/pages/{pid + 99}/checked", json={"checked": True}).status_code == 404
