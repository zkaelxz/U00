"""A series character's reference picture: what is cut from a page, who may set and see it, and
what happens to it when the person, the page or the library around it changes."""
import contextlib
import io
import os
import sqlite3
import threading
import time

import pytest

pytest.importorskip("PIL")
pytest.importorskip("fastapi")
pytest.importorskip("httpx")
from fastapi.testclient import TestClient
from PIL import Image, PngImagePlugin

import db
from api.api_config import ApiSettings
from api.server import create_app
from comic import cast_pictures, page_import_limits
from lib.errors import InvalidInputError, NotFoundError
from services import auth_service, cast_picture_service as svc, series_service
from tests.api_helpers import session_headers


def _page(drama_id, size=(600, 900), color=(200, 30, 30), fmt="PNG", mode="RGB", **save):
    idx = len(db.list_pages(drama_id))
    name = f"page_{idx}.{'png' if fmt == 'PNG' else 'jpg'}"
    Image.new(mode, size, color).save(
        os.path.join(db.drama_dir(drama_id), name), fmt, **save)
    return db.create_page(drama_id, idx, name, *size)


@pytest.fixture
def cast(isolated_db):
    """A series with Mira in it, and one title of that series with a red page."""
    series = db.create_series("Saga")
    mira = db.insert_series_character(series, "Mira", aliases="ミラ", gender="she/her")
    title = db.create_drama(title_en="Volume 1", source_language="ja", media_type="manga", series_id=series)
    return {"series": series, "mira": mira, "title": title, "page": _page(title)}


def _set(cast, box=(10, 20, 100, 200), principal=None, **over):
    ids = {**cast, **over}
    return svc.set_picture(principal, ids["series"], ids["mira"], ids["title"], ids["page"], box)


def _opened(cast):
    return Image.open(io.BytesIO(svc.read_picture(cast["series"], cast["mira"])[0]))


class TestCut:
    def test_the_box_is_kept_as_a_small_jpeg(self, cast):
        entry = _set(cast, (0, 0, 600, 900))
        image, version = svc.read_picture(cast["series"], cast["mira"])
        with Image.open(io.BytesIO(image)) as im:
            assert (im.format, im.mode, im.size) == ("JPEG", "RGB", (256, 384))
            red, green, _blue = im.getpixel((5, 5))
            assert red > 180 and green < 60
        assert entry["picture_version"] == version == cast_pictures.version_of(image)
        assert cast_pictures.is_usable(image)

    def test_a_small_box_is_never_blown_up(self, cast):
        _set(cast, (0, 0, 40, 50))
        assert _opened(cast).size == (40, 50)

    def test_a_see_through_page_is_cut_on_white(self, cast):
        page = _page(cast["title"], mode="RGBA", color=(0, 0, 0, 0))
        _set(cast, page=page)
        assert min(_opened(cast).getpixel((5, 5))) > 245

    def test_a_16_bit_grey_page_keeps_its_shades(self, cast):
        _set(cast, page=_page(cast["title"], mode="I;16", color=0x6000))
        assert all(abs(shade - 0x60) <= 2 for shade in _opened(cast).getpixel((5, 5)))

    @pytest.mark.parametrize("fmt", ["PNG", "JPEG"])
    def test_nothing_the_page_file_carried_comes_along(self, cast, fmt):
        exif = Image.Exif()
        exif[0x010E] = "secret-note"
        info = PngImagePlugin.PngInfo()
        info.add_text("comment", "secret-note")
        note = {"pnginfo": info} if fmt == "PNG" else {"comment": b"secret-note"}
        page = _page(cast["title"], fmt=fmt, exif=exif, **note)
        name = db.get_page(page)["filename"]
        with Image.open(os.path.join(db.drama_dir(cast["title"]), name)) as im:
            assert im.info["comment"] and im.getexif()   # so the page really carries them
        _set(cast, page=page)
        assert b"secret-note" not in svc.read_picture(cast["series"], cast["mira"])[0]

    def test_a_page_over_the_import_limit_is_refused(self, cast, monkeypatch):
        """A page that came with a restored library never went through the import rules."""
        monkeypatch.setattr(page_import_limits, "MAX_IMAGE_PIXELS", 600 * 900)
        _set(cast)
        monkeypatch.setattr(page_import_limits, "MAX_IMAGE_PIXELS", 600 * 900 - 1)
        with pytest.raises(InvalidInputError, match="too large"):
            _set(cast)

    def test_a_stored_value_over_the_limit_is_not_read(self, cast):
        """A restored library can hold anything there, and it is read again for every page."""
        _set(cast)
        size = len(svc.read_picture(cast["series"], cast["mira"])[0])
        assert db.get_series_character_picture(cast["series"], cast["mira"], size)
        assert db.get_series_character_picture(cast["series"], cast["mira"], size - 1) is None

    def test_a_burst_of_requests_cuts_one_page_at_a_time(self, cast, monkeypatch):
        real, running, most = cast_pictures.cut, [], []

        def cut(*args):
            running.append(1)
            most.append(len(running))
            time.sleep(0.02)
            running.pop()
            return real(*args)
        monkeypatch.setattr(cast_pictures, "cut", cut)
        asks = [threading.Thread(target=_set, args=(cast,)) for _ in range(4)]
        for ask in asks:
            ask.start()
        for ask in asks:
            ask.join(10)
        assert most == [1, 1, 1, 1]

    @pytest.mark.parametrize("box", [(0, 0, 31, 200), (590, 0, 40, 40), (0, 880, 40, 40)])
    def test_a_box_too_small_or_off_the_page_is_refused_and_keeps_the_old_picture(self, cast, box):
        before = _set(cast)["picture_version"]
        with pytest.raises(InvalidInputError):
            _set(cast, box)
        assert db.series_character_picture_versions(cast["series"]) == {cast["mira"]: before}

    def test_a_damaged_page_says_so_without_its_path(self, cast):
        path = os.path.join(db.drama_dir(cast["title"]), "page_0.png")
        with open(path, "wb") as fh:
            fh.write(b"\x89PNG\r\n\x1a\nnot really")
        with pytest.raises(InvalidInputError) as err:
            _set(cast)
        assert "could not be read" in str(err.value) and "page_0" not in str(err.value)


class TestWhoAndWhere:
    def test_a_second_picture_replaces_the_first(self, cast):
        first = _set(cast)["picture_version"]
        blue = _page(cast["title"], color=(20, 20, 220))
        second = _set(cast, page=blue)["picture_version"]
        assert second != first
        assert db.series_character_picture_versions(cast["series"]) == {cast["mira"]: second}

    def test_a_page_of_another_series_is_refused(self, cast):
        other = db.create_drama(title_en="Elsewhere", series_id=db.create_series("Other"))
        with pytest.raises(InvalidInputError, match="this series"):
            _set(cast, title=other, page=_page(other))

    def test_a_page_of_another_title_is_not_found(self, cast):
        sibling = db.create_drama(title_en="Volume 2", series_id=cast["series"])
        with pytest.raises(NotFoundError):
            _set(cast, page=_page(sibling))

    def test_a_person_of_another_series_is_not_found(self, cast):
        stranger = db.insert_series_character(db.create_series("Other"), "Kenji")
        with pytest.raises(NotFoundError):
            _set(cast, mira=stranger)

    def test_a_title_the_caller_cannot_see_is_not_found(self, cast):
        """The title is named in the body, which the route's own check of the series doesn't cover.
        "Pick a page from a title in this series." would tell a stranger that it exists."""
        owner, other = (auth_service.add_user(f"{n}@example.com")["id"] for n in ("owner", "other"))
        hidden = db.create_drama(title_en="Mine", owner_user_id=owner, is_private=1)
        with pytest.raises(NotFoundError):
            _set(cast, principal={"user_id": other, "is_admin": False}, title=hidden, page=_page(hidden))

    def test_the_picture_outlives_its_page_and_title(self, cast):
        version = _set(cast)["picture_version"]
        db.delete_drama(cast["title"])
        assert svc.read_picture(cast["series"], cast["mira"])[1] == version

    def test_removing_leaves_the_person(self, cast):
        _set(cast)
        assert svc.remove_picture(cast["series"], cast["mira"])["picture_version"] == ""
        with pytest.raises(NotFoundError):
            svc.read_picture(cast["series"], cast["mira"])
        assert [c["character_name"] for c in db.list_series_characters(cast["series"])] == ["Mira"]

    @pytest.mark.parametrize("gone", ["person", "series"])
    def test_it_goes_with_its_person_or_series(self, cast, gone):
        _set(cast)
        if gone == "person":
            db.delete_series_character(cast["mira"])
        else:
            series_service.delete_series(None, cast["series"], confirm=True, confirm_text="DELETE")
        with contextlib.closing(db.get_conn()) as conn:
            assert conn.execute("SELECT COUNT(*) FROM series_character_pictures").fetchone()[0] == 0


def _crafted(**over):
    out = io.BytesIO()
    options = {"size": (40, 60), "format": "JPEG", **over}
    Image.new("RGB", options["size"], "red").save(out, options["format"])
    return out.getvalue()


@pytest.mark.parametrize("image", [
    b"", b"<svg onload=alert(1)>", "text", None, _crafted(format="PNG"), _crafted(size=(385, 40)),
    _crafted() + b"\0" * cast_pictures.MAX_BYTES], ids=[
    "empty", "markup", "text", "missing", "png", "too-big", "too-heavy"])
def test_stored_bytes_that_are_not_a_cut_picture_are_not_served(cast, image):
    """A restored library can hold anything in this column."""
    assert not cast_pictures.is_usable(image)
    if isinstance(image, bytes):
        db.save_series_character_picture(cast["series"], cast["mira"], image, "v")
        with pytest.raises(NotFoundError):
            svc.read_picture(cast["series"], cast["mira"])


def test_a_library_from_before_the_pictures_gets_the_table(cast):
    with contextlib.closing(sqlite3.connect(db.DB_PATH)) as conn:
        conn.execute("DROP TABLE series_character_pictures")
        conn.commit()
    db.init_db()
    assert db.series_character_picture_versions(cast["series"]) == {}
    assert _set(cast)["picture_version"]


class TestRoutes:
    @staticmethod
    def _url(cast):
        return f"/api/characters/series/{cast['series']}/characters/{cast['mira']}/picture"

    def _body(self, cast, **over):
        return {"drama_id": cast["title"], "page_id": cast["page"], "x": 5, "y": 5, "w": 80, "h": 90, **over}

    def test_set_list_show_and_remove(self, client, cast):
        url = self._url(cast)
        assert client.get(url).status_code == 404
        set_ = client.post(url, json=self._body(cast))
        assert set_.status_code == 200, set_.text
        version = set_.json()["picture_version"]
        assert db.drama_dir(cast["title"]) not in set_.text and "page_0" not in set_.text
        listed = client.get(f"/api/characters/series/{cast['series']}/characters").json()
        assert [p["picture_version"] for p in listed] == [version]
        shown = client.get(url)
        assert shown.headers["content-type"] == "image/jpeg" and cast_pictures.is_usable(shown.content)
        assert shown.headers["x-content-type-options"] == "nosniff"
        assert shown.headers["cache-control"] == "private, no-cache"
        again = client.get(url, headers={"If-None-Match": shown.headers["etag"]})
        assert (again.status_code, again.content) == (304, b"")
        assert client.delete(url).json()["picture_version"] == ""
        assert client.get(url, headers={"If-None-Match": shown.headers["etag"]}).status_code == 404

    @pytest.mark.parametrize("over", [{"x": -1}, {"w": 0}, {"page_id": True}, {"path": "/etc/passwd"},
                                      {"w": 100_001}, {"y": 1.5}])
    def test_a_malformed_box_is_refused(self, client, cast, over):
        assert client.post(self._url(cast), json=self._body(cast, **over)).status_code == 422

    @pytest.mark.parametrize("method, permission", [("GET", "media.stream"), ("POST", "lines.edit")])
    def test_each_route_needs_its_permission(self, cast, method, permission):
        remote = TestClient(create_app(ApiSettings(auth_mode="on")), base_url="https://baihe.example.com",
                            raise_server_exceptions=False)
        _set(cast)
        ask = {"method": method, "url": self._url(cast)}
        if method == "POST":
            ask["json"] = self._body(cast)
        assert remote.request(**ask).status_code == 401
        user = auth_service.add_user("member@example.com")["id"]
        for name in auth_service.HOUSEHOLD_DEFAULT_PERMISSIONS:
            auth_service.revoke_permission(user, name)
        for name in {"library.read", "lines.read", "lines.edit", "media.stream"} - {permission}:
            auth_service.grant_permission(user, name)
        headers = session_headers(auth_service.create_session(user, "pytest", "203.0.113.9"))
        assert remote.request(**ask, headers=headers).status_code == 403
        assert svc.read_picture(cast["series"], cast["mira"])
        auth_service.grant_permission(user, permission)
        assert remote.request(**ask, headers=headers).status_code == 200

    def test_removing_is_for_the_pc_only(self, cast):
        remote = TestClient(create_app(ApiSettings(auth_mode="on")), base_url="https://baihe.example.com",
                            raise_server_exceptions=False)
        _set(cast)
        user = auth_service.add_user("member@example.com")["id"]
        auth_service.grant_permission(user, "lines.edit")
        headers = session_headers(auth_service.create_session(user, "pytest", "203.0.113.9"))
        assert remote.delete(self._url(cast), headers=headers).status_code == 403
        assert svc.read_picture(cast["series"], cast["mira"])

    def test_a_private_series_shows_and_changes_nothing_for_someone_else(self, cast):
        remote = TestClient(create_app(ApiSettings(auth_mode="on")), base_url="https://baihe.example.com",
                            raise_server_exceptions=False)
        _set(cast)
        owner, other = (auth_service.add_user(f"{n}@example.com")["id"] for n in ("owner", "other"))
        assert db.set_item_owner("series", cast["series"], owner, None)
        assert db.set_item_private("series", cast["series"], True, allow_others_dramas=True)
        for name in ("media.stream", "lines.edit"):
            auth_service.grant_permission(other, name)
        headers = session_headers(auth_service.create_session(other, "pytest", "203.0.113.9"))
        url = self._url(cast)
        assert remote.get(url, headers=headers).status_code == 404
        assert remote.post(url, headers=headers, json=self._body(cast)).status_code == 404
        assert svc.read_picture(cast["series"], cast["mira"])
