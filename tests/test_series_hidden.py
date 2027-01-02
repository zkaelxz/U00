"""A series switched to "hidden from the Library": its titles leave the Library's own lists,
counts and shelves, but pickers, search and the series page still see them."""

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

import db
from api.api_config import ApiSettings
from api.server import create_app
from tests.api_helpers import loopback_client


@pytest.fixture
def client(isolated_db):
    return loopback_client(create_app(ApiSettings(auth_mode="off", serve_frontend=False)))


@pytest.fixture
def world(isolated_db):
    tests = db.create_series("Tests")
    real = db.create_series("Real")
    hidden_title = db.create_drama(title_en="Bench clip", series_id=tests)
    shown_title = db.create_drama(title_en="Real story", series_id=real)
    loose_title = db.create_drama(title_en="Loose story")
    for d in (hidden_title, shown_title):
        db.save_progress(d, percent_complete=40.0, last_line_idx=1)
    return {"tests": tests, "real": real, "hidden": hidden_title, "shown": shown_title, "loose": loose_title}


def _ids(resp):
    return {i["id"] for i in resp.json()["items"]}


def test_switch_hides_from_main_view_only(client, world):
    r = client.post(f"/api/series/{world['tests']}/hidden", json={"hidden": True})
    assert r.status_code == 200 and r.json() == {"series_id": world["tests"], "hidden": True}
    main = client.get("/api/library/dramas", params={"view": "main"})
    assert _ids(main) == {world["shown"], world["loose"]}
    assert main.json()["hidden_count"] == 1
    # Pickers ask with no view and keep seeing every title.
    assert world["hidden"] in _ids(client.get("/api/library/dramas"))
    assert _ids(client.get("/api/library/dramas", params={"view": "hidden"})) == {world["hidden"]}
    # A typed search still finds a hidden title.
    assert world["hidden"] in _ids(client.get("/api/library/dramas", params={"view": "main", "search": "Bench"}))


def test_shelves_counts_and_filters_leave_hidden_out(client, world):
    client.post(f"/api/series/{world['tests']}/hidden", json={"hidden": True})
    assert client.get("/api/library/stats").json()["total_dramas"] == 2
    assert {i["id"] for i in client.get("/api/library/recent").json()["items"]} == {world["shown"], world["loose"]}
    assert [i["drama_id"] for i in client.get("/api/library/continue").json()["items"]] == [world["shown"]]


def test_switch_back_restores_everything(client, world):
    client.post(f"/api/series/{world['tests']}/hidden", json={"hidden": True})
    client.post(f"/api/series/{world['tests']}/hidden", json={"hidden": False})
    assert world["hidden"] in _ids(client.get("/api/library/dramas", params={"view": "main"}))
    assert client.get("/api/library/stats").json()["total_dramas"] == 3


def test_series_page_and_lists_still_show_it_with_the_flag(client, world):
    client.post(f"/api/series/{world['tests']}/hidden", json={"hidden": True})
    page = client.get(f"/api/series/{world['tests']}").json()
    assert page["hidden_from_library"] is True and [t["id"] for t in page["titles"]] == [world["hidden"]]
    listed = {s["name"]: s["hidden_from_library"] for s in client.get("/api/series").json()["items"]}
    assert listed == {"Tests": True, "Real": False}
    lib = {s["name"]: s["hidden_from_library"] for s in
           client.get("/api/library/series", params={"include_single": True}).json()["items"]}
    assert lib["Tests"] is True


def test_bad_requests(client, world):
    assert client.post("/api/series/9999/hidden", json={"hidden": True}).status_code == 404
    assert client.post(f"/api/series/{world['tests']}/hidden", json={"hidden": "yes"}).status_code == 422
    assert client.get("/api/library/dramas", params={"view": "bogus"}).status_code == 422


def test_old_library_gains_the_column_with_everything_visible(isolated_db):
    import contextlib
    sid = db.create_series("Old")
    db.create_drama(title_en="Old title", series_id=sid)
    with contextlib.closing(db.get_conn()) as conn:
        conn.execute("ALTER TABLE series DROP COLUMN hidden_from_library")
        conn.commit()
    db.init_db()
    assert [d["title_en"] for d in db.list_dramas(hidden_series="exclude")] == ["Old title"]
