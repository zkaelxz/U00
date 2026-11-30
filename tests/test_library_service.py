"""
Tests for services/library_service.py -- the Library list/detail queries
shared by the Streamlit Library tab and the FastAPI `/api/library`
routes. No Streamlit or FastAPI needed: this is the UI-independent layer.
"""

import pytest

from services import library_service
from lib.errors import InvalidInputError, NotFoundError, ServiceError


def _make(db, **fields):
    return db.create_drama(**fields)


class TestListLibraryDramas:
    def test_no_filters_returns_everything_newest_first(self, isolated_db):
        a = _make(isolated_db, title_en="A")
        b = _make(isolated_db, title_en="B")
        ids = [d["id"] for d in library_service.list_library_dramas()]
        assert set(ids) == {a, b}
        assert ids == [d["id"] for d in isolated_db.list_dramas()]

    def test_reading_state_filters_by_this_accounts_percent(self, isolated_db):
        a = _make(isolated_db, title_en="Not started")
        b = _make(isolated_db, title_en="Partway")
        c = _make(isolated_db, title_en="Done")
        isolated_db.save_progress(b, percent_complete=40.0)
        isolated_db.save_progress(c, percent_complete=99.0)

        def ids(state):
            return [d["id"] for d in library_service.list_library_dramas(reading_state=state)]
        assert ids("not_started") == [a]
        assert ids("reading") == [b]
        assert ids("finished") == [c]
        assert set(ids("")) == {a, b, c}
        assert [d["id"] for d in library_service.list_library_dramas(reading_state="reading", with_progress=False)] == [b]
        with pytest.raises(InvalidInputError):
            library_service.list_library_dramas(reading_state="half")

    def test_each_row_carries_its_line_progress(self, isolated_db):
        from core import Line
        a = _make(isolated_db, title_en="A")
        b = _make(isolated_db, title_en="B")
        isolated_db.save_lines(a, [Line(idx=0, start=0, end=1, zh="一", en="one"),
                                   Line(idx=1, start=1, end=2, zh="二", en="")])
        rows = {d["id"]: d for d in library_service.list_library_dramas()}
        assert (rows[a]["line_count"], rows[a]["translated_count"]) == (2, 1)
        assert (rows[b]["line_count"], rows[b]["translated_count"]) == (0, 0)

    def test_each_row_carries_its_comic_page_progress(self, isolated_db):
        a = _make(isolated_db, title_en="A")
        b = _make(isolated_db, title_en="B")
        p1 = isolated_db.create_page(a, 0, "1.png", 10, 10)
        p2 = isolated_db.create_page(a, 1, "2.png", 10, 10)
        isolated_db.save_bubbles(p1, [{"idx": 0, "x": 0, "y": 0, "w": 5, "h": 5,
                                       "source_text": "一", "translated_text": "one"}])
        isolated_db.save_bubbles(p2, [{"idx": 0, "x": 0, "y": 0, "w": 5, "h": 5,
                                       "source_text": "二", "translated_text": ""}])
        rows = {d["id"]: d for d in library_service.list_library_dramas()}
        assert (rows[a]["page_count"], rows[a]["pages_translated"]) == (2, 1)
        assert (rows[b]["page_count"], rows[b]["pages_translated"]) == (0, 0)

    def test_rows_carry_undismissed_new_chapters_of_the_linked_series(self, isolated_db):
        from sources import store
        from sources.models import ChapterInfo
        a = _make(isolated_db, title_en="A")
        b = _make(isolated_db, title_en="B")
        store.track_series("s", "1", "Linked", drama_id=a)
        store.track_series("s", "2", "Unlinked")
        store.record_new_chapters("s", "1", [ChapterInfo("s", "1", "c1", "1"),
                                             ChapterInfo("s", "1", "c2", "2")])
        store.record_new_chapters("s", "2", [ChapterInfo("s", "2", "c9", "9")])
        store.dismiss_notification(store.list_notifications()[-1]["id"])
        rows = {d["id"]: d["new_chapters"] for d in library_service.list_library_dramas()}
        assert rows == {a: 1, b: 0}

    def test_rows_say_which_titles_follow_a_source_series(self, isolated_db):
        from sources import store
        a = _make(isolated_db, title_en="A")
        b = _make(isolated_db, title_en="B")
        store.track_series("s", "1", "Linked", drama_id=a)
        store.track_series("s", "2", "Unlinked")
        rows = {d["id"]: d["followed"] for d in library_service.list_library_dramas()}
        assert rows == {a: True, b: False}

    def test_name_only_listing_skips_the_line_scan(self, isolated_db, monkeypatch):
        from core import Line
        a = _make(isolated_db, title_en="A")
        isolated_db.save_lines(a, [Line(idx=0, start=0, end=1, zh="一", en="one")])

        def scanned():
            raise AssertionError("the whole-table line count ran")
        monkeypatch.setattr(isolated_db, "line_progress_by_drama", scanned)
        row = library_service.list_library_dramas(with_progress=False)[0]
        assert row["title_en"] == "A" and "line_count" not in row

    def test_blank_english_is_not_counted_as_translated(self, isolated_db):
        # Review lists a whitespace-only translation as untranslated; the card must agree.
        from core import Line
        a = _make(isolated_db, title_en="A")
        isolated_db.save_lines(a, [Line(idx=0, start=0, end=1, zh="一", en="  "),
                                   Line(idx=1, start=1, end=2, zh="二", en="two")])
        row = library_service.list_library_dramas()[0]
        assert (row["line_count"], row["translated_count"]) == (2, 1)

    def test_the_line_count_reads_only_its_covering_index(self, isolated_db):
        # Without it SQLite reads every line row, word timings included, on each Library visit.
        import contextlib
        import sqlite3
        from db import dramas
        with contextlib.closing(isolated_db.get_conn()) as conn:
            plan = " ".join(r[-1] for r in conn.execute("EXPLAIN QUERY PLAN " + dramas.LINE_PROGRESS_SQL))
        assert "COVERING INDEX idx_lines_drama_en" in plan, (plan, sqlite3.sqlite_version)

    def test_sql_filters_pass_through(self, isolated_db):
        _make(isolated_db, title_en="Moon", status="translated", source_language="ja")
        _make(isolated_db, title_en="Sun", status="aligned", source_language="zh")
        assert [d["title_en"] for d in
                library_service.list_library_dramas(status="translated")] == ["Moon"]
        assert [d["title_en"] for d in
                library_service.list_library_dramas(source_language="zh")] == ["Sun"]
        assert [d["title_en"] for d in
                library_service.list_library_dramas(search="oo")] == ["Moon"]

    def test_quick_filter_is_case_insensitive_like_the_tab(self, isolated_db):
        fav = _make(isolated_db, title_en="Fav", custom_tags="favorite")
        _make(isolated_db, title_en="Other", custom_tags="On Hold")
        ids = [d["id"] for d in library_service.list_library_dramas(quick_filter="Favorite")]
        assert ids == [fav]

    def test_unknown_quick_filter_is_rejected_not_silently_empty(self, isolated_db):
        with pytest.raises(InvalidInputError) as exc:
            library_service.list_library_dramas(quick_filter="Favourites")
        assert exc.value.details["allowed"] == list(isolated_db.ORGANIZATIONAL_TAGS)
        assert isinstance(exc.value, ServiceError)

    def test_custom_tags_require_every_tag_exact_match(self, isolated_db):
        both = _make(isolated_db, title_en="Both", custom_tags="bl, wuxia")
        _make(isolated_db, title_en="One", custom_tags="bl")
        _make(isolated_db, title_en="Case", custom_tags="BL, wuxia")
        ids = [d["id"] for d in
               library_service.list_library_dramas(custom_tags=["bl", "wuxia"])]
        assert ids == [both]

    def test_quick_filter_and_tags_combine(self, isolated_db):
        hit = _make(isolated_db, title_en="Hit", custom_tags="Favorite, bl")
        _make(isolated_db, title_en="Miss", custom_tags="bl")
        ids = [d["id"] for d in library_service.list_library_dramas(
            quick_filter="Favorite", custom_tags=["bl"])]
        assert ids == [hit]


class TestGetLibraryDrama:
    def test_returns_the_row(self, isolated_db):
        did = _make(isolated_db, title_en="X")
        assert library_service.get_library_drama(did)["title_en"] == "X"

    def test_missing_raises_not_found(self, isolated_db):
        with pytest.raises(NotFoundError):
            library_service.get_library_drama(12345)

    @pytest.mark.parametrize("bad", [0, -3, True, "1", None])
    def test_bad_id_raises_invalid_input(self, isolated_db, bad):
        with pytest.raises(InvalidInputError):
            library_service.get_library_drama(bad)


def test_split_custom_tags_trims_and_drops_empties():
    assert library_service.split_custom_tags({"custom_tags": " a, ,b ,"}) == ["a", "b"]
    assert library_service.split_custom_tags({"custom_tags": None}) == []
    assert library_service.split_custom_tags({}) == []


def test_service_layer_never_imports_a_ui_framework():
    """The whole point of services/: callable from Streamlit, FastAPI and
    cli.py alike. A streamlit or fastapi import here would couple it back
    to one of them."""
    import os
    import re
    root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "services")
    offenders = []
    for fname in os.listdir(root):
        if fname.endswith(".py"):
            text = open(os.path.join(root, fname), encoding="utf-8").read()
            if re.search(r"^\s*(import|from)\s+(streamlit|fastapi|starlette|common)\b",
                         text, re.M):
                offenders.append(fname)
    assert offenders == []


class TestListSeriesWithDramas:
    def _build(self, db, n_series):
        for i in range(n_series):
            sid = db.create_series(f"S{i}")
            for j in range(2):
                db.create_drama(title_en=f"S{i}-{j}", series_id=sid, episode_number=2 - j)
            db.insert_series_character(sid, f"C{i}")
            db.upsert_glossary_term(sid, f"term{i}", "T")
            db.upsert_glossary_term(sid, f"other{i}", "T")

    def _count_queries(self, db, monkeypatch):
        seen = []
        real = db.get_conn

        def traced():
            conn = real()
            conn.set_trace_callback(seen.append)
            return conn
        monkeypatch.setattr(db, "get_conn", traced)
        library_service.list_series_with_dramas()
        return len([q for q in seen if q.lstrip().upper().startswith("SELECT")])

    def test_output_has_counts_and_episode_order(self, isolated_db):
        self._build(isolated_db, 2)
        out = library_service.list_series_with_dramas()
        assert [s["name"] for s in out] == [s["name"] for s in isolated_db.list_series()]
        for s in out:
            assert s["character_count"] == 1 and s["glossary_term_count"] == 2
            assert [d["title_en"] for d in s["dramas"]] == [
                f"{s['name']}-1", f"{s['name']}-0"]

    def test_query_count_does_not_grow_with_series(self, isolated_db, monkeypatch):
        self._build(isolated_db, 2)
        # The first call also reads the PC-profile PIN, which is then cached for
        # the process; without this warm-up the count depends on test order.
        library_service.list_series_with_dramas()
        few = self._count_queries(isolated_db, monkeypatch)
        for i in range(2, 8):
            sid = isolated_db.create_series(f"S{i}")
            isolated_db.create_drama(title_en=f"S{i}-0", series_id=sid)
            isolated_db.create_drama(title_en=f"S{i}-1", series_id=sid)
        many = self._count_queries(isolated_db, monkeypatch)
        assert few > 0 and many == few


class TestVoiceBankListForCaller:
    """A voice saved from a member's private title must not show that title's
    name or a line from it to members who can't see the title."""

    @staticmethod
    def _entry(db, tmp_path, name, source):
        clip = tmp_path / f"{name}.wav"
        clip.write_bytes(b"RIFF")
        return db.save_voice_bank_entry(name, str(clip), ref_text=f"{name} says hi",
                                        source_drama=source, source_speaker="Hero")

    def test_source_and_transcript_follow_title_visibility(self, isolated_db, tmp_path):
        db = isolated_db
        a = db.auth_create_user("a@example.com")
        b = db.auth_create_user("b@example.com")
        member_b = {"user_id": b, "is_admin": False, "is_local_owner": False}
        admin = {"user_id": None, "is_admin": True, "is_local_owner": True}
        db.create_drama(title_en="Secret", owner_user_id=a, is_private=1)
        db.create_drama(title_en="Open", owner_user_id=a, is_private=0)
        # The same name on a shared and a private title: the private one wins.
        db.create_drama(title_en="Twin", owner_user_id=a, is_private=0)
        db.create_drama(title_en="Twin", owner_user_id=a, is_private=1)
        for name, source in (("s", "Secret"), ("o", "Open"), ("t", "Twin"),
                             ("gone", "Deleted title"), ("none", None)):
            self._entry(db, tmp_path, name, source)

        def view(principal):
            return {e["name"]: e for e in library_service.list_voice_bank(principal=principal)}

        seen = view(member_b)
        for hidden in ("s", "t", "gone"):
            assert (seen[hidden]["source_drama"], seen[hidden]["ref_text"]) == (None, None)
            assert seen[hidden]["source_hidden"] is True
            assert seen[hidden]["source_speaker"] == "Hero" and seen[hidden]["clip_available"]
        assert seen["o"]["source_drama"] == "Open" and seen["o"]["ref_text"] == "o says hi"
        assert seen["none"]["ref_text"] == "none says hi" and not seen["none"]["source_hidden"]
        owner_a = view({"user_id": a, "is_admin": False, "is_local_owner": False})
        assert owner_a["s"]["source_drama"] == "Secret" and owner_a["t"]["ref_text"] == "t says hi"
        assert all(not e["source_hidden"] for e in view(admin).values())
        assert view(admin)["gone"]["source_drama"] == "Deleted title"

    def test_write_answers_hide_the_source_too(self, isolated_db, tmp_path):
        db = isolated_db
        a = db.auth_create_user("a@example.com")
        guest = {"user_id": None, "is_admin": False, "is_local_owner": False}
        db.create_drama(title_en="Secret", owner_user_id=a, is_private=1)
        entry = self._entry(db, tmp_path, "s", "Secret")
        renamed = library_service.rename_voice_bank_entry(entry, "s2", guest)
        assert (renamed["source_drama"], renamed["ref_text"], renamed["source_hidden"]) == (None, None, True)
        edited = library_service.update_voice_bank_details(entry, "n", "new words", None, guest)
        assert edited["ref_text"] is None and edited["source_hidden"]
        assert library_service.rename_voice_bank_entry(entry, "s3")["source_drama"] == "Secret"


class TestPrivateVoices:
    """A private voice is for admins: members don't get it in the list, the
    picker, the clip or an apply, and it answers like a missing entry."""

    MEMBER = {"user_id": 5, "is_admin": False, "is_local_owner": False}
    ADMIN = {"user_id": 1, "is_admin": True, "is_local_owner": False}

    @staticmethod
    def _entry(db, tmp_path, name):
        clip = tmp_path / f"{name}.wav"
        clip.write_bytes(b"RIFF")
        return db.save_voice_bank_entry(name, str(clip))

    def test_member_never_sees_a_private_voice(self, isolated_db, tmp_path):
        from lib.errors import NotFoundError
        from services import characters_service, voice_bank_audio_service
        db = isolated_db
        shared = self._entry(db, tmp_path, "shared")
        secret = self._entry(db, tmp_path, "secret")
        library_service.set_voice_bank_private(secret, True, self.ADMIN)

        names = lambda rows: sorted(e["name"] for e in rows)  # noqa: E731
        assert names(library_service.list_voice_bank(self.MEMBER)) == ["shared"]
        assert names(characters_service.list_voice_bank(self.MEMBER)) == ["shared"]
        assert names(library_service.list_voice_bank(self.ADMIN)) == ["secret", "shared"]
        assert names(library_service.list_voice_bank(None)) == ["secret", "shared"]
        assert {e["name"]: e["is_private"] for e in library_service.list_voice_bank(self.ADMIN)} == {
            "shared": False, "secret": True}

        assert voice_bank_audio_service.clip_for_entry(shared, self.MEMBER)
        with pytest.raises(NotFoundError):
            voice_bank_audio_service.clip_for_entry(secret, self.MEMBER)
        assert voice_bank_audio_service.clip_for_entry(secret, self.ADMIN)

        drama = db.create_drama(title_en="T")
        db.upsert_character(drama, "SPEAKER_00")
        with pytest.raises(NotFoundError, match="voice bank entry"):
            characters_service.apply_voice_bank_entry(drama, "SPEAKER_00", secret, self.MEMBER)
        assert characters_service.apply_voice_bank_entry(drama, "SPEAKER_00", secret, self.ADMIN)

    def test_switch_back_to_shared(self, isolated_db, tmp_path):
        entry = self._entry(isolated_db, tmp_path, "v")
        library_service.set_voice_bank_private(entry, True)
        assert library_service.set_voice_bank_private(entry, False)["is_private"] is False
        assert [e["name"] for e in library_service.list_voice_bank(self.MEMBER)] == ["v"]


class TestSearchLines:
    def test_a_capped_answer_says_more_exist_and_starts_at_the_newest_title(self, isolated_db):
        from core import Line
        ids = []
        for n in range(3):
            did = _make(isolated_db, title_en=f"T{n}")
            isolated_db.save_lines(did, [Line(idx=i, start=i, end=i + 1, zh="字", en=f"cat {i}")
                                         for i in range(20)])
            ids.append(did)
        out = library_service.search_lines("cat", limit=50)
        assert out["count"] == 50 and out["more"] is True
        assert [h["drama_id"] for h in out["items"][:20]] == [ids[2]] * 20
        assert [h["idx"] for h in out["items"][:3]] == [0, 1, 2]
        assert ids[0] in {h["drama_id"] for h in out["items"]}
        whole = library_service.search_lines("cat", limit=60)
        assert whole["count"] == 60 and whole["more"] is False


    def test_the_search_can_stop_at_its_cap_without_sorting_every_match(self, isolated_db, monkeypatch):
        # Ordered by an inner column, SQLite must find and sort every match before the first 51.
        import contextlib
        real, seen = isolated_db.get_conn, []

        def traced():
            conn = real()
            conn.set_trace_callback(seen.append)
            return conn
        monkeypatch.setattr(isolated_db, "get_conn", traced)
        library_service.search_lines("cat", limit=50)
        [sql] = [s for s in seen if "CROSS JOIN lines l" in s]
        with contextlib.closing(real()) as conn:
            plan = [r[-1] for r in conn.execute("EXPLAIN QUERY PLAN " + sql)]
        assert "USE TEMP B-TREE FOR ORDER BY" not in plan, plan
