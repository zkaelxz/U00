"""Reading a title's chapter count and status from its source link."""
import db
from services import source_progress_service as svc
from sources import registry
from sources.models import SeriesInfo, SourceError


class _Adapter:
    def __init__(self, status="ongoing", chapters=12):
        self._status, self._chapters = status, chapters

    def parse_url(self, url):
        return ("series", "s1")

    def get_series(self, series_id):
        return SeriesInfo(source="x", series_id=series_id, title="T", status=self._status)

    def get_chapters(self, series_id):
        return list(range(self._chapters))


def _title(isolated_db, **fields):
    return db.create_drama(title_en="T", source_language="ja", media_type="manga",
                           source_url="https://reader.example.com/s/1", **fields)


def test_fills_count_and_status_from_a_site_reader(isolated_db, monkeypatch):
    monkeypatch.setattr(registry, "find_for_url", lambda url: _Adapter())
    did = _title(isolated_db)
    out = svc.refresh(did)
    assert out["outcome"] == "updated" and out["chapter_count"] == 12 and out["publication_status"] == "ongoing"
    assert db.get_drama(did)["chapter_count"] == 12


def test_a_count_never_goes_down_and_a_second_read_changes_nothing(isolated_db, monkeypatch):
    monkeypatch.setattr(registry, "find_for_url", lambda url: _Adapter(chapters=5))
    did = _title(isolated_db)
    db.update_drama(did, chapter_count=40, publication_status="ongoing")
    assert svc.refresh(did)["outcome"] == "unchanged"
    assert db.get_drama(did)["chapter_count"] == 40


def test_completed_is_written_and_unknown_status_is_left_alone(isolated_db, monkeypatch):
    did = _title(isolated_db)
    monkeypatch.setattr(registry, "find_for_url", lambda url: _Adapter(status="completed"))
    assert svc.refresh(did)["publication_status"] == "completed"
    monkeypatch.setattr(registry, "find_for_url", lambda url: _Adapter(status="unknown", chapters=1))
    assert svc.refresh(did)["publication_status"] == "completed"


def test_no_reader_or_no_link_is_unsupported_and_a_failed_read_is_unreachable(isolated_db, monkeypatch):
    monkeypatch.setattr(registry, "find_for_url", lambda url: None)
    assert svc.refresh(_title(isolated_db))["outcome"] == "unsupported"
    bare = db.create_drama(title_en="B", source_language="ja", media_type="manga")
    assert svc.refresh(bare)["outcome"] == "unsupported"

    class Broken(_Adapter):
        def get_series(self, series_id):
            raise SourceError.__new__(SourceError)

    monkeypatch.setattr(registry, "find_for_url", lambda url: Broken())
    assert svc.refresh(_title(isolated_db))["outcome"] == "unreachable"


def test_comic_walker_status_comes_from_the_page_data(isolated_db, monkeypatch):
    import json

    from services import cover_art_service
    page = '<script id="__NEXT_DATA__" type="application/json">' + json.dumps({"props": {"pageProps": {
        "dehydratedState": {"queries": [{"state": {"data": {"work": {"serializationStatus": "completed"}}}}]}}}}) + "</script>"

    class Client:
        def get(self, url, classify_body=True):
            return type("R", (), {"text": page})()

    monkeypatch.setattr(cover_art_service, "paced_client", lambda link: Client())
    did = db.create_drama(title_en="C", source_language="ja", media_type="manga",
                          source_url="https://comic-walker.com/detail/KC_000001_S")
    out = svc.refresh(did)
    assert out["publication_status"] == "completed" and out["chapter_count"] is None
