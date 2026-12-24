"""Tests for services/drama_service.py (Migration Slice 35)."""
import pytest

import db
from services import drama_service as ds
from lib.errors import ConflictError, InvalidInputError, NotFoundError


def _count():
    return len(db.list_dramas())


def test_create_basic(isolated_db):
    d = ds.create_drama(source_language="ja", title_en="T", media_type="anime")
    assert d["title_en"] == "T" and d["source_language"] == "ja"
    assert d["media_type"] == "anime" and d["preset_defaults"] is None


def test_create_novel_starts_in_narration_mode(isolated_db):
    novel = ds.create_drama(source_language="zh", title_en="N", media_type="novel")
    audio = ds.create_drama(source_language="zh", title_en="A")
    assert db.get_drama(novel["id"])["content_mode"] == "novel_narration"
    assert db.get_drama(audio["id"])["content_mode"] == "audio_drama"


@pytest.mark.parametrize("lang", [None, "", "en", "ZH"])
def test_create_bad_language(isolated_db, lang):
    with pytest.raises(InvalidInputError):
        ds.create_drama(source_language=lang)
    assert _count() == 0


def test_create_bad_media_type(isolated_db):
    with pytest.raises(InvalidInputError):
        ds.create_drama(source_language="zh", media_type="podcast")


def test_create_unknown_series_and_preset(isolated_db):
    with pytest.raises(NotFoundError):
        ds.create_drama(source_language="zh", series_id=99)
    with pytest.raises(NotFoundError):
        ds.create_drama(source_language="zh", preset_id=99)
    assert _count() == 0


def test_series_id_and_new_name_rejected(isolated_db):
    sid = db.get_or_create_series("S")
    with pytest.raises(InvalidInputError):
        ds.create_drama(source_language="zh", series_id=sid, new_series_name="X")
    assert _count() == 0


def test_blank_new_series_name_rejected(isolated_db):
    with pytest.raises(InvalidInputError):
        ds.create_drama(source_language="zh", new_series_name="   ")
    assert _count() == 0 and db.list_series() == []


def test_new_series_created_and_assigned(isolated_db):
    d = ds.create_drama(source_language="zh", new_series_name=" Saga ")
    series = db.list_series()
    assert [s["name"] for s in series] == ["Saga"]
    assert d["series_id"] == series[0]["id"]


def test_existing_series_assigned(isolated_db):
    sid = db.get_or_create_series("S")
    assert ds.create_drama(source_language="zh", series_id=sid)["series_id"] == sid


def test_preset_applied(isolated_db):
    pid = db.save_preset("P", translation_engine="gemini", engine_model="m",
                         style_preset="casual", locale="en-GB",
                         default_female_pronouns=True, include_genre_notes=False)
    d = ds.create_drama(source_language="ko", preset_id=pid)
    assert d["translation_engine"] == "gemini"
    assert d["preset_defaults"] == {
        "style_preset": "casual", "locale": "en-GB",
        "default_female_pronouns": True, "include_genre_notes": False,
        "engine_model": "m"}


def test_preset_without_engine_leaves_default(isolated_db):
    pid = db.save_preset("P", style_preset="casual", engine_model="m")
    d = ds.create_drama(source_language="zh", preset_id=pid)
    assert d["translation_engine"] == db.get_drama(d["id"])["translation_engine"]
    assert d["preset_defaults"]["style_preset"] == "casual"
    # The tab applies a preset's model only to the preset's own engine.
    assert d["preset_defaults"]["engine_model"] is None


@pytest.mark.parametrize("key", ["status", "content_mode", "source_language",
                                 "audio_filename", "translation_engine",
                                 "personal_notes", "id; DROP TABLE dramas"])
def test_non_whitelisted_key_rejected(isolated_db, key):
    did = db.create_drama(title_en="A", source_language="zh")
    before = db.get_drama(did)
    with pytest.raises(InvalidInputError) as e:
        ds.update_drama_metadata(did, **{key: "evil-value"})
    assert "evil-value" not in str(e.value)
    assert db.get_drama(did) == before
    assert _count() == 1


def test_partial_update_touches_only_passed(isolated_db):
    did = db.create_drama(title_en="A", author="Au", source_language="zh")
    db.update_drama(did, updated_at="2000-01-01T00:00:00")
    before = db.get_drama(did)
    d = ds.update_drama_metadata(did, studio="Studio", publication_status="ongoing",
                                 chapter_count=5, episode_number=2, media_type="novel")
    assert d["studio"] == "Studio" and d["publication_status"] == "ongoing"
    assert d["chapter_count"] == 5 and d["episode_number"] == 2
    assert d["title_en"] == "A" and d["author"] == "Au"
    assert d["updated_at"] != before["updated_at"]


def test_none_means_not_passed_and_empty_call_is_noop(isolated_db):
    did = db.create_drama(title_en="A", source_language="zh")
    before = db.get_drama(did)
    before.pop("source_url_full")    # never handed out by the service
    assert ds.update_drama_metadata(did, title_en=None) == before
    assert ds.update_drama_metadata(did) == before


def test_clear_text_field_with_empty_string(isolated_db):
    did = db.create_drama(title_en="A", author="Au", source_language="zh")
    d = ds.update_drama_metadata(did, author="")
    assert d["author"] == "" and d["title_en"] == "A"


def test_zero_clears_int(isolated_db):
    did = db.create_drama(source_language="zh", chapter_count=4)
    assert ds.update_drama_metadata(did, chapter_count=0)["chapter_count"] is None


def test_update_unknown_drama(isolated_db):
    with pytest.raises(NotFoundError):
        ds.update_drama_metadata(42, title_en="x")
    assert _count() == 0


@pytest.mark.parametrize("field", ["chapter_count", "episode_number"])
@pytest.mark.parametrize("bad", ["3", 1.5, -1, True])
def test_int_type_errors(isolated_db, field, bad):
    did = db.create_drama(source_language="zh")
    with pytest.raises(InvalidInputError):
        ds.update_drama_metadata(did, **{field: bad})


def test_text_type_error_and_bad_enums(isolated_db):
    did = db.create_drama(source_language="zh")
    with pytest.raises(InvalidInputError):
        ds.update_drama_metadata(did, title_en=5)
    with pytest.raises(InvalidInputError):
        ds.update_drama_metadata(did, publication_status="dead")
    with pytest.raises(InvalidInputError):
        ds.update_drama_metadata(did, media_type="nope")


def test_update_series_id(isolated_db):
    did = db.create_drama(source_language="zh")
    with pytest.raises(NotFoundError):
        ds.update_drama_metadata(did, series_id=77)
    sid = db.get_or_create_series("S")
    assert ds.update_drama_metadata(did, series_id=sid)["series_id"] == sid


def test_detail_has_no_filesystem_path(isolated_db):
    d = ds.create_drama(source_language="zh", title_en="A")
    d = ds.update_drama_metadata(d["id"], summary="s")
    for v in d.values():
        if isinstance(v, str):
            assert db.LIBRARY_DIR not in v


# --- Hardening H1 -----------------------------------------------------------

BIG = 10**30
HOSTILE = "evil\n" + "x" * 5000 + "\u202e\u2603"


@pytest.mark.parametrize("kw", [{"series_id": BIG}, {"preset_id": BIG}])
def test_h1_create_oversized_ids(isolated_db, kw):
    with pytest.raises(InvalidInputError):
        ds.create_drama(source_language="zh", **kw)
    assert _count() == 0


@pytest.mark.parametrize("field", ["chapter_count", "episode_number", "series_id"])
def test_h1_update_oversized_ints(isolated_db, field):
    did = ds.create_drama(source_language="zh")["id"]
    with pytest.raises(InvalidInputError):
        ds.update_drama_metadata(did, **{field: BIG})


def test_h1_update_oversized_drama_id(isolated_db):
    with pytest.raises(InvalidInputError):
        ds.update_drama_metadata(BIG, title_en="x")


def test_h1_text_caps_and_no_echo(isolated_db):
    with pytest.raises(InvalidInputError) as e:
        ds.create_drama(source_language="zh", title_en=HOSTILE)
    assert "evil" not in str(e.value)
    did = ds.create_drama(source_language="zh")["id"]
    for field, value in (("summary", "a" * 5001), ("project_instructions", "a" * 5001),
                         ("author", "a" * 301), ("source_url", "http://" + "a" * 2001),
                         ("custom_tags", "a" * 2001)):
        with pytest.raises(InvalidInputError):
            ds.update_drama_metadata(did, **{field: value})
    ds.update_drama_metadata(did, summary="a" * 5000, author="a" * 300)


@pytest.mark.parametrize("url", ["javascript:alert(1)", "file:///etc/passwd", "ftp://x"])
def test_h1_source_url_scheme(isolated_db, url):
    did = ds.create_drama(source_language="zh")["id"]
    with pytest.raises(InvalidInputError) as e:
        ds.update_drama_metadata(did, source_url=url)
    assert url not in str(e.value)
    assert ds.update_drama_metadata(did, source_url="https://ok.example/a")["source_url"]
    assert ds.update_drama_metadata(did, source_url="")["source_url"] in ("", None)


def test_h1_titles_stripped_and_blank_titles_allowed(isolated_db):
    d = ds.create_drama(source_language="zh", title_en="  Hi  ", title_zh="\u4f60 ")
    assert d["title_en"] == "Hi" and d["title_zh"] == "\u4f60"
    assert ds.create_drama(source_language="zh")["id"]  # the tab allows both blank
    assert ds.update_drama_metadata(d["id"], title_en=" B ")["title_en"] == "B"


@pytest.mark.parametrize("cleared", [{"title_en": "   "}, {"title_en": "", "title_zh": "\t"}])
def test_metadata_update_cannot_leave_a_titled_drama_without_a_title(isolated_db, cleared):
    d = ds.create_drama(source_language="zh", title_en="T")
    with pytest.raises(InvalidInputError):
        ds.update_drama_metadata(d["id"], **cleared)
    assert db.get_drama(d["id"])["title_en"] == "T"


def test_metadata_update_may_clear_one_title_while_the_other_stays(isolated_db):
    d = ds.create_drama(source_language="zh", title_en="T", title_zh="\u4f60")
    assert ds.update_drama_metadata(d["id"], title_en=" ")["title_en"] == ""


def test_metadata_update_without_a_title_still_works_on_an_untitled_drama(isolated_db):
    d = ds.create_drama(source_language="zh")
    assert ds.update_drama_metadata(d["id"], author="A")["author"] == "A"


def test_h1_unknown_field_message_never_echoes_key(isolated_db):
    did = ds.create_drama(source_language="zh")["id"]
    with pytest.raises(InvalidInputError) as e:
        ds.update_drama_metadata(did, secret_key_name="x")
    assert "secret_key_name" not in str(e.value)


def test_h1_failed_create_leaves_no_stray_series(isolated_db):
    with pytest.raises(InvalidInputError):
        ds.create_drama(source_language="zh", new_series_name="S", title_en="a" * 301)
    with pytest.raises(NotFoundError):
        ds.create_drama(source_language="zh", new_series_name="S", preset_id=999)
    assert db.list_series() == []
    d = ds.create_drama(source_language="zh", new_series_name="S")
    assert d["series_id"] == db.list_series()[0]["id"]

# ---- Slice 36: delete ----------------------------------------------------
import os
import time

import background_jobs
from jobs import job_table
from lib.errors import ConflictError


def _drama_with_files():
    did = db.create_drama(title_en="Doomed", source_language="zh")
    refs = os.path.join(db.drama_dir(did), "voice_refs")
    os.makedirs(refs)
    with open(os.path.join(refs, "x"), "wb") as f:
        f.write(b"clip")
    return did, db.drama_dir(did)


def _intact(did, folder):
    return db.get_drama(did) is not None and os.path.isfile(os.path.join(folder, "voice_refs", "x"))


def test_delete_unknown_is_not_found_even_without_confirm(isolated_db):
    with pytest.raises(NotFoundError):
        ds.delete_drama(999)


@pytest.mark.parametrize("confirm,text", [(False, "DELETE"), (True, ""), (True, "delete"),
                                          (True, "DELETE "), (1, "DELETE"), (None, "DELETE")])
def test_delete_bad_confirmation(isolated_db, confirm, text):
    did, folder = _drama_with_files()
    with pytest.raises(InvalidInputError):
        ds.delete_drama(did, confirm=confirm, confirm_text=text)
    assert _intact(did, folder)


def test_delete_ok(isolated_db):
    did, folder = _drama_with_files()
    assert ds.delete_drama(did, confirm=True, confirm_text="DELETE") == {
        "deleted": True, "drama_id": did}
    assert db.get_drama(did) is None and not os.path.exists(folder)


def test_delete_blocked_by_in_process_job(isolated_db, monkeypatch):
    did, folder = _drama_with_files()
    monkeypatch.setattr(background_jobs, "any_job_running_for_drama", lambda _id: True)
    with pytest.raises(ConflictError):
        ds.delete_drama(did, confirm=True, confirm_text="DELETE")
    assert _intact(did, folder)


def test_delete_blocked_by_fresh_job_record(isolated_db):
    did, folder = _drama_with_files()
    db.save_job_record(f"transcribe_{did}", "running")
    with pytest.raises(ConflictError):
        ds.delete_drama(did, confirm=True, confirm_text="DELETE")
    assert _intact(did, folder)


def test_delete_stale_job_record_does_not_block(isolated_db, monkeypatch):
    did, folder = _drama_with_files()
    db.save_job_record(f"transcribe_{did}", "running")
    real = time.time()
    monkeypatch.setattr(ds.time, "time", lambda: real + job_table.STALE_JOB_SECONDS + 60)
    ds.delete_drama(did, confirm=True, confirm_text="DELETE")
    assert db.get_drama(did) is None


def test_delete_other_dramas_job_record_does_not_block(isolated_db):
    did, _ = _drama_with_files()
    other = db.create_drama(title_en="Other", source_language="zh")
    db.save_job_record(f"transcribe_{other}", "running")
    db.save_job_record(f"transcribe_{did}", "done")
    ds.delete_drama(did, confirm=True, confirm_text="DELETE")
    assert db.get_drama(did) is None and db.get_drama(other) is not None


def test_delete_folder_removal_fails_still_succeeds_with_warning(isolated_db, monkeypatch):
    did, folder = _drama_with_files()

    def boom(path, *a, **k):
        raise OSError(f"in use: {path}")
    monkeypatch.setattr(ds.shutil, "rmtree", boom)
    res = ds.delete_drama(did, confirm=True, confirm_text="DELETE")
    assert res["deleted"] is True and res["drama_id"] == did
    assert res["warning"] and folder not in res["warning"]
    assert db.get_drama(did) is None


def test_delete_db_failure_restores_folder(isolated_db, monkeypatch):
    did, folder = _drama_with_files()

    def boom(_id):
        raise RuntimeError("db down")
    monkeypatch.setattr(ds.db, "delete_drama", boom)
    from lib.errors import ServiceError
    with pytest.raises(ServiceError) as ei:
        ds.delete_drama(did, confirm=True, confirm_text="DELETE")
    assert folder not in str(ei.value)
    assert _intact(did, folder)


def test_delete_rename_failure_leaves_everything(isolated_db, monkeypatch):
    did, folder = _drama_with_files()

    def boom(*a, **k):
        raise OSError("locked")
    monkeypatch.setattr(ds.os, "rename", boom)
    from lib.errors import ConflictError
    with pytest.raises(ConflictError):
        ds.delete_drama(did, confirm=True, confirm_text="DELETE")
    assert _intact(did, folder)


# --- Auth slice B1: series assignment goes through ownership_service ---

def _user(email):
    uid = db.auth_create_user(email)
    return uid, {"user_id": uid, "is_admin": False, "is_local_owner": False}


def test_create_and_move_respect_series_visibility(isolated_db):
    from lib.errors import ConflictError
    a_id, a = _user("a@example.com")
    b_id, b = _user("b@example.com")
    secret = db.get_or_create_series("Secret", owner_user_id=a_id, is_private=True)
    with pytest.raises(NotFoundError):
        ds.create_drama(source_language="zh", title_zh="x", series_id=secret, principal=b)
    with pytest.raises(ConflictError, match="That series name is taken"):
        ds.create_drama(source_language="zh", title_zh="x", new_series_name="Secret",
                        principal=b)
    assert len(db.list_dramas()) == 0                       # refused before any write
    did = ds.create_drama(source_language="zh", title_zh="x", series_id=secret,
                          principal=a)["id"]
    assert db.get_drama(did)["series_id"] == secret
    # A tries to hide B's shared drama in A's private series: refused, untouched.
    b_drama = db.create_drama(title_zh="b", owner_user_id=b_id)
    with pytest.raises(ConflictError):
        ds.update_drama_metadata(b_drama, principal=a, series_id=secret, title_en="t")
    assert db.get_drama(b_drama)["series_id"] is None
    assert db.get_drama(b_drama)["title_en"] in (None, "")
    with pytest.raises(NotFoundError):
        ds.update_drama_metadata(b_drama, principal=b, series_id=secret)
    # Auth off (principal None) acts as the admin, who may file anyone's title
    # in a private series (owner, 2026-11-16).
    ds.update_drama_metadata(b_drama, series_id=secret)
    assert db.get_drama(b_drama)["series_id"] == secret


def test_move_clears_the_dramas_own_private_flag(isolated_db):
    b_id, b = _user("b@example.com")
    sid = db.get_or_create_series("Open", owner_user_id=b_id)
    did = db.create_drama(title_zh="x", owner_user_id=b_id, is_private=1)
    ds.update_drama_metadata(did, principal=b, series_id=sid, confirm_share=True)
    assert db.get_item_ownership("drama", did)["is_private"] == 0


def test_new_series_refused_after_precheck_creates_nothing(isolated_db, monkeypatch):
    # Security review LOW-A: the name can be taken (or made private) between
    # the pre-check and the series step; the new drama must be undone.
    from services import ownership_service
    from lib.errors import ConflictError

    def refuse(principal, name):
        raise ConflictError("That series name is taken")

    monkeypatch.setattr(ownership_service, "get_or_create_series_for", refuse)
    with pytest.raises(ConflictError):
        ds.create_drama(source_language="zh", title_zh="x", new_series_name="Race")
    assert db.list_dramas() == []


# --- Parity P11/X09: "+ New series" on update, and taking a drama out of its series ---

def test_update_new_series_name_creates_and_assigns(isolated_db):
    did = ds.create_drama(source_language="zh")["id"]
    d = ds.update_drama_metadata(did, new_series_name="  Saga ", title_en="T")
    assert [s["name"] for s in db.list_series()] == ["Saga"]
    assert d["series_id"] == db.list_series()[0]["id"] and d["title_en"] == "T"
    # an existing name is reused, not duplicated
    other = ds.create_drama(source_language="zh")["id"]
    assert ds.update_drama_metadata(other, new_series_name="Saga")["series_id"] == d["series_id"]
    assert len(db.list_series()) == 1


@pytest.mark.parametrize("kw", [{"new_series_name": "   "},
                                {"new_series_name": "x" * 301},
                                {"new_series_name": "X", "series_id": 1}])
def test_update_new_series_name_rejected(isolated_db, kw):
    db.get_or_create_series("S")
    did = ds.create_drama(source_language="zh")["id"]
    with pytest.raises(InvalidInputError):
        ds.update_drama_metadata(did, title_en="changed", **kw)
    assert db.list_series()[0]["name"] == "S" and len(db.list_series()) == 1
    assert db.get_drama(did)["title_en"] in (None, "")


def test_update_new_series_refused_leaves_no_stray_series(isolated_db):
    from services import ownership_service
    from lib.errors import ConflictError
    a_id, a = _user("a@example.com")
    b_id, _b = _user("b@example.com")
    b_drama = db.create_drama(title_zh="b", owner_user_id=b_id)
    # A doesn't share by default, so A's new series would be private and
    # can't take B's drama: refused before the series is created.
    ownership_service.set_share_by_default(a, False)
    assert ownership_service.new_item_defaults(a)["is_private"] == 1
    with pytest.raises(ConflictError):
        ds.update_drama_metadata(b_drama, principal=a, new_series_name="Mine")
    assert db.list_series() == [] and db.get_drama(b_drama)["series_id"] is None
    # A name taken by a series A can't see is refused, not joined.
    db.get_or_create_series("Hidden", owner_user_id=b_id, is_private=True)
    own = db.create_drama(title_zh="a", owner_user_id=a_id)
    with pytest.raises(ConflictError, match="taken"):
        ds.update_drama_metadata(own, principal=a, new_series_name="Hidden")
    assert db.get_drama(own)["series_id"] is None


def test_update_series_id_zero_unassigns(isolated_db):
    sid = db.get_or_create_series("S")
    did = ds.create_drama(source_language="zh", series_id=sid)["id"]
    assert ds.update_drama_metadata(did, series_id=0)["series_id"] is None
    assert db.get_drama(did)["series_id"] is None
    assert ds.update_drama_metadata(did, series_id=0)["series_id"] is None   # no-op
    with pytest.raises(InvalidInputError):
        ds.update_drama_metadata(did, series_id=-1)
    with pytest.raises(InvalidInputError):
        ds.update_drama_metadata(did, series_id=False)


def test_leaving_a_private_series_keeps_the_drama_private(isolated_db):
    a_id, a = _user("a@example.com")
    b_id, b = _user("b@example.com")
    secret = db.get_or_create_series("Secret", owner_user_id=a_id, is_private=True)
    open_ = db.get_or_create_series("Open", owner_user_id=a_id)
    hidden = db.create_drama(title_zh="h", owner_user_id=a_id, series_id=secret)
    shown = db.create_drama(title_zh="s", owner_user_id=a_id, series_id=open_)
    ds.update_drama_metadata(hidden, principal=a, series_id=0)
    ds.update_drama_metadata(shown, principal=a, series_id=0)
    assert db.get_item_ownership("drama", hidden)["is_private"] == 1
    assert db.get_item_ownership("drama", shown)["is_private"] == 0
    visible_to_b = {d["id"] for d in db.list_dramas(visible_to=b_id)}
    assert hidden not in visible_to_b and shown in visible_to_b
    # B can't take A's hidden drama out of anything.
    with pytest.raises(NotFoundError):
        ds.update_drama_metadata(hidden, principal=b, series_id=0)


@pytest.mark.parametrize("lang,expected", [("zh", True), ("ja", True), ("ko", False)])
def test_split_by_sentences_defaults_on_for_chinese_and_japanese(isolated_db, lang, expected):
    d = ds.create_drama(source_language=lang)
    assert bool(db.get_drama(d["id"])["split_by_sentences"]) is expected


def test_new_title_starts_with_speaker_detection_on_and_older_titles_keep_theirs(isolated_db):
    from services import transcribe_options_service
    new = db.get_drama(ds.create_drama(source_language="zh")["id"])
    assert transcribe_options_service.run_start(new)["run_diarize"] is True
    assert transcribe_options_service.run_start_args(new) == {"run_diarize": True}
    # A title made before the default changed has nothing saved and stays off.
    older = db.get_drama(db.create_drama(title_en="Older", source_language="zh"))
    assert transcribe_options_service.run_start(older)["run_diarize"] is False


def test_metadata_title_with_nul_is_rejected(isolated_db):
    d = ds.create_drama(source_language="zh", title_en="T")
    with pytest.raises(InvalidInputError):
        ds.update_drama_metadata(d["id"], title_en="a\x00b")
    assert db.get_drama(d["id"])["title_en"] == "T"


def test_delete_drops_only_that_titles_language_pack_choice(isolated_db):
    a = ds.create_drama(source_language="ja", title_en="A")["id"]
    b = ds.create_drama(source_language="ja", title_en="B")["id"]
    for did in (a, b):
        db.set_app_setting(f"language_packs.title.{did}", {"packs": {"ja-address": None}})
    ds.delete_drama(a, confirm=True, confirm_text="DELETE")
    assert db.get_app_setting(f"language_packs.title.{a}") is None
    assert db.get_app_setting(f"language_packs.title.{b}") == {"packs": {"ja-address": None}}


def test_delete_without_a_language_pack_choice_is_fine(isolated_db):
    a = ds.create_drama(source_language="zh", title_en="A")["id"]
    assert ds.delete_drama(a, confirm=True, confirm_text="DELETE")["deleted"] is True


# --- release_date (stream / release date) -------------------------------------

@pytest.mark.parametrize("bad", ["2026-13-01", "2026-02-30", "20260101", "2026-1-1", "26-01-01",
                                 "2026-01-01T00:00", " 2026-01-01", "yesterday", "٢٠٢٦-٠١-٠١"])
def test_release_date_bad_format_rejected_and_nothing_written(isolated_db, bad):
    did = db.create_drama(title_en="A", source_language="zh")
    with pytest.raises(InvalidInputError):
        ds.update_drama_metadata(did, release_date=bad)
    with pytest.raises(InvalidInputError):
        ds.create_drama(source_language="zh", release_date=bad)
    assert db.get_drama(did)["release_date"] is None and _count() == 1


def test_release_date_non_text_rejected(isolated_db):
    did = db.create_drama(title_en="A", source_language="zh")
    for bad in (20260101, True, ["2026-01-01"]):
        with pytest.raises(InvalidInputError):
            ds.update_drama_metadata(did, release_date=bad)


def test_release_date_set_clear_and_future_allowed(isolated_db):
    did = db.create_drama(title_en="A", source_language="zh")
    assert ds.update_drama_metadata(did, release_date="2031-12-31")["release_date"] == "2031-12-31"
    assert ds.update_drama_metadata(did, title_en="B")["release_date"] == "2031-12-31"
    assert ds.update_drama_metadata(did, release_date="")["release_date"] is None


def test_release_date_on_create_and_never_taken_from_created_at(isolated_db):
    assert ds.create_drama(source_language="ja", title_en="A")["release_date"] is None
    assert ds.create_drama(source_language="ja", title_en="B",
                           release_date="2024-02-29")["release_date"] == "2024-02-29"


def test_find_same_titles_lists_only_what_the_caller_can_see(isolated_db):
    a_id, a = _user("a@example.com")
    _, b = _user("b@example.com")
    hidden = db.get_or_create_series("Hidden", owner_user_id=a_id, is_private=True)
    mine = ds.create_drama(source_language="zh", title_en="Moonlight", series_id=hidden, principal=a)["id"]
    assert [t["id"] for t in ds.find_same_titles(title_en="moonlight", principal=a)] == [mine]
    assert ds.find_same_titles(title_en="moonlight", principal=b) == []


def test_find_same_titles_keeps_a_link_match_when_many_share_the_name(isolated_db):
    oldest = ds.create_drama(source_language="zh", title_en="Twin")["id"]
    assert ds.set_source_url_once(oldest, "https://example.com/twin")
    for _ in range(ds.MAX_SAME_TITLES + 1):
        ds.create_drama(source_language="zh", title_en="Twin")
    found = ds.find_same_titles(title_en="Twin", source_url="https://example.com/twin?utm_source=share")
    assert len(found) == ds.MAX_SAME_TITLES
    assert found[0] == {"id": oldest, "title": "Twin", "same": "link"}
    assert {t["same"] for t in found[1:]} == {"name"}


def test_a_member_cannot_create_past_the_title_limit_but_an_admin_can(isolated_db, monkeypatch):
    monkeypatch.setattr(ds, "MEMBER_TITLE_LIMIT", 2)
    from services import auth_service
    member = {"user_id": auth_service.add_user("m@example.com")["id"], "is_admin": False,
              "permissions": ["library.create"]}
    for n in range(2):
        ds.create_drama(source_language="zh", title_en=f"T{n}", principal=member)
    with pytest.raises(ConflictError, match="most a member account can have"):
        ds.create_drama(source_language="zh", title_en="T2", principal=member)
    assert len(db.list_dramas()) == 2
    admin = {"user_id": auth_service.add_user("a@example.com")["id"], "is_admin": True, "permissions": ["library.create"], "admin_override": True}
    for n in range(3):
        ds.create_drama(source_language="zh", title_en=f"A{n}", principal=admin)


def test_find_same_titles_ignores_a_link_cut_down_to_the_host(isolated_db):
    other = ds.create_drama(source_language="zh", title_en="Other")["id"]
    assert ds.set_source_url_once(other, "https://video.example/watch/BV9xY8zW7vU6")
    assert ds.find_same_titles(title_en="New", source_url="https://video.example/watch/BV1aB2cD3eF4") == []


# --- A private title joins a shared series only once the person says so ---

def _a_private_title(a_id):
    return db.create_drama(title_en="Old", owner_user_id=a_id, is_private=1)


@pytest.mark.parametrize("who", ["its owner", "an admin at the PC", "the PC", "sign-in off"])
def test_a_private_title_joins_a_shared_series_only_once_confirmed(isolated_db, who):
    a_id, a = _user("a@example.com")
    principal = {"its owner": a, "sign-in off": None,
                 "an admin at the PC": {"user_id": db.auth_create_user("c@example.com"), "is_admin": True,
                                        "is_local_owner": False, "admin_override": True},
                 "the PC": {"user_id": None, "is_admin": True, "is_local_owner": True}}[who]
    shared = db.get_or_create_series("Open", owner_user_id=a_id)
    did = _a_private_title(a_id)
    with pytest.raises(InvalidInputError) as refused:
        ds.update_drama_metadata(did, principal=principal, series_id=shared, title_en="New")
    assert str(refused.value) == "This title is private. Adding it to a shared series lets everyone see it."
    assert refused.value.details == {"reason": "confirm_share"}
    row = db.get_drama(did)
    assert (row["series_id"], row["is_private"], row["title_en"]) == (None, 1, "Old")
    ds.update_drama_metadata(did, principal=principal, series_id=shared, title_en="New", confirm_share=True)
    row = db.get_drama(did)
    assert (row["series_id"], row["title_en"]) == (shared, "New")


def test_a_title_in_a_private_series_counts_as_private(isolated_db):
    a_id, a = _user("a@example.com")
    hidden = db.get_or_create_series("Hidden", owner_user_id=a_id, is_private=True)
    shared = db.get_or_create_series("Open", owner_user_id=a_id)
    did = db.create_drama(title_en="T", owner_user_id=a_id, series_id=hidden)
    with pytest.raises(InvalidInputError) as refused:
        ds.set_drama_series(did, principal=a, series_id=shared)
    assert refused.value.details == {"reason": "confirm_share"}
    assert db.get_drama(did)["series_id"] == hidden
    assert ds.set_drama_series(did, principal=a, series_id=shared, confirm_share=True)["series_id"] == shared


def test_a_new_series_that_would_start_shared_asks_before_it_is_made(isolated_db):
    from services import ownership_service
    a_id, a = _user("a@example.com")
    ownership_service.set_share_by_default(a, True)
    did = _a_private_title(a_id)
    with pytest.raises(InvalidInputError) as refused:
        ds.set_drama_series(did, principal=a, new_series_name="Saga")
    assert refused.value.details == {"reason": "confirm_share"}
    assert db.list_series() == [] and db.get_drama(did)["series_id"] is None
    saga = ds.set_drama_series(did, principal=a, new_series_name="Saga", confirm_share=True)["series_id"]
    assert [s["id"] for s in db.list_series()] == [saga]
    # The name of a shared series that is already there is the same question.
    other = _a_private_title(a_id)
    with pytest.raises(InvalidInputError):
        ds.set_drama_series(other, principal=a, new_series_name="Saga")
    assert db.get_drama(other)["series_id"] is None


def test_a_move_that_shows_the_title_to_nobody_new_does_not_ask(isolated_db):
    a_id, a = _user("a@example.com")
    hidden = db.get_or_create_series("Hidden", owner_user_id=a_id, is_private=True)
    shared = db.get_or_create_series("Open", owner_user_id=a_id)
    did = _a_private_title(a_id)
    ds.set_drama_series(did, principal=a, series_id=hidden)
    ds.set_drama_series(did, principal=a, new_series_name="Mine")     # a new series starts private
    ds.set_drama_series(did, principal=a, series_id=0)
    assert db.get_drama(did)["is_private"] == 1
    seen = db.create_drama(title_en="Seen", owner_user_id=a_id)
    assert ds.set_drama_series(seen, principal=a, series_id=shared)["series_id"] == shared


def test_a_new_title_still_goes_straight_into_a_shared_series(isolated_db):
    # It was never private to anyone, so there is nothing to ask.
    a_id, a = _user("a@example.com")
    shared = db.get_or_create_series("Open", owner_user_id=a_id)
    made = ds.create_drama(source_language="zh", title_en="T", new_series_name="Open", principal=a)
    assert made["series_id"] == shared


# --- A form opened before a change made elsewhere does not save over it ---

def test_a_save_over_newer_text_is_refused_whole_and_names_the_field(isolated_db):
    did = db.create_drama(title_en="T", summary="first", author="A")
    db.update_drama(did, summary="newer")
    with pytest.raises(ConflictError, match="changed since you opened them") as refused:
        ds.update_drama_metadata(did, summary="mine", author="B", expected={"summary": "first", "author": "A"})
    assert refused.value.details == {"fields": ["summary"]}
    assert (db.get_drama(did)["summary"], db.get_drama(did)["author"]) == ("newer", "A")
    # Sent again by someone who has seen the newer text: theirs to replace.
    ds.update_drama_metadata(did, summary="mine", author="B", expected={"summary": "newer", "author": "A"})
    assert (db.get_drama(did)["summary"], db.get_drama(did)["author"]) == ("mine", "B")


def test_a_change_to_a_field_the_save_leaves_alone_does_not_refuse_it(isolated_db):
    did = db.create_drama(title_en="T", summary="first", author="A")
    db.update_drama(did, summary="newer")
    ds.update_drama_metadata(did, author="B", expected={"author": "A"})
    assert (db.get_drama(did)["summary"], db.get_drama(did)["author"]) == ("newer", "B")
    db.update_drama(did, summary="")
    with pytest.raises(ConflictError):   # unless the caller asks about it
        ds.update_drama_metadata(did, author="C", expected={"author": "B", "summary": "newer"})


def _meanwhile(monkeypatch, did, **newer):
    """Someone else saves `newer` after a save has read the title and before it writes."""
    write = db.update_drama_if

    def after_someone_else(*a, **kw):
        write(did, newer, {})
        return write(*a, **kw)
    monkeypatch.setattr(db, "update_drama_if", after_someone_else)


def test_a_change_that_lands_during_the_save_is_not_overwritten(isolated_db, monkeypatch):
    did = db.create_drama(title_en="T", summary="first")
    _meanwhile(monkeypatch, did, summary="newer")
    with pytest.raises(ConflictError) as refused:
        ds.update_drama_metadata(did, summary="mine", expected={"summary": "first"})
    assert refused.value.details == {"fields": ["summary"]}
    assert db.get_drama(did)["summary"] == "newer"


@pytest.mark.parametrize("to", [{"series_id": 1}, {"new_series_name": "Shared"}])
def test_a_save_refused_for_newer_text_does_not_move_the_title_either(isolated_db, monkeypatch, to):
    """The answer is "nothing was saved": the title must not be in a shared series by then."""
    assert db.create_series("Shared") == 1
    did = db.create_drama(title_en="T", summary="first", is_private=1)
    _meanwhile(monkeypatch, did, summary="newer")
    with pytest.raises(ConflictError) as refused:
        ds.update_drama_metadata(did, summary="mine", author="B", confirm_share=True,
                                 expected={"summary": "first", "series_id": 0}, **to)
    assert refused.value.details == {"fields": ["summary"]}
    row = db.get_drama(did)
    assert (row["summary"], row["author"], row["series_id"], row["is_private"]) == ("newer", None, None, 1)


@pytest.mark.parametrize("to", [{"series_id": 2}, {"series_id": 0}, {"new_series_name": "Two"},
                                {"new_series_name": "Four"}])
def test_a_series_change_that_lands_during_the_save_is_not_overwritten(isolated_db, monkeypatch, to):
    assert [db.create_series(n) for n in ("One", "Two", "Three")] == [1, 2, 3]
    did = db.create_drama(title_en="T", series_id=1)
    _meanwhile(monkeypatch, did, series_id=3)
    with pytest.raises(ConflictError) as refused:
        ds.update_drama_metadata(did, author="B", expected={"author": "", "series_id": 1}, **to)
    assert refused.value.details == {"fields": ["series_id"]}
    row = db.get_drama(did)
    assert (row["series_id"], row["author"]) == (3, None)


def test_a_series_change_is_refused_when_the_series_changed_meanwhile(isolated_db):
    one, two, three = (db.get_or_create_series(n) for n in ("One", "Two", "Three"))
    did = db.create_drama(title_en="T", series_id=two)
    for change in ({"series_id": three}, {"series_id": 0}, {"new_series_name": "Four"}):
        with pytest.raises(ConflictError) as refused:
            ds.set_drama_series(did, expected={"series_id": one}, **change)
        assert refused.value.details == {"fields": ["series_id"]}
    assert db.get_drama(did)["series_id"] == two and len(db.list_series()) == 3
    left = db.create_drama(title_en="Left its series")
    with pytest.raises(ConflictError):
        ds.set_drama_series(left, new_series_name="Four", expected={"series_id": one})
    assert ds.set_drama_series(did, series_id=0, expected={"series_id": two})["series_id"] is None
    assert ds.set_drama_series(did, series_id=three, expected={"series_id": 0})["series_id"] == three


@pytest.mark.parametrize("private_series", [False, True])
def test_a_series_deleted_during_the_save_takes_no_title(isolated_db, monkeypatch, private_series):
    """Pointing at a series that is gone, with its own flag cleared, a private title would be there for everyone."""
    a_id, a = _user("a@example.com")
    did = _a_private_title(a_id)
    sid = db.create_series("Saga", owner_user_id=a_id, is_private=private_series)
    write = db.update_drama_if

    def after_the_series_went(*args, **kw):
        db.delete_series(sid)
        return write(*args, **kw)
    monkeypatch.setattr(db, "update_drama_if", after_the_series_went)
    with pytest.raises(NotFoundError, match="Series not found"):
        ds.update_drama_metadata(did, principal=a, author="B", series_id=sid, confirm_share=True)
    row = db.get_drama(did)
    assert (row["series_id"], row["is_private"], row["author"]) == (None, 1, None)


def test_a_newer_link_that_differs_only_after_its_question_mark_is_not_replaced(isolated_db):
    """The title's page never shows that part, but on some sites it is the whole address."""
    did = db.create_drama(title_en="T")
    first = {"source_url": "https://video.example/watch?v=AAA", "expected": {"source_url": ""}}
    ds.update_drama_metadata(did, **first)
    ds.update_drama_metadata(did, **first)      # the same save sent again
    with pytest.raises(ConflictError) as refused:
        ds.update_drama_metadata(did, source_url="https://video.example/watch?v=BBB", expected={"source_url": ""})
    assert refused.value.details == {"fields": ["source_url"]}
    assert db.get_drama(did)["source_url_full"] == "https://video.example/watch?v=AAA"


def test_tags_may_be_expected_as_the_list_the_title_shows(isolated_db):
    did = db.create_drama(title_en="T", custom_tags="a, b")
    with pytest.raises(ConflictError):
        ds.update_drama_metadata(did, custom_tags="c", expected={"custom_tags": ["a"]})
    assert ds.update_drama_metadata(did, custom_tags="c", expected={"custom_tags": ["a", "b"]})["custom_tags"] == "c"


def test_the_same_save_sent_twice_is_not_a_clash(isolated_db):
    # The first answer was lost on the way, so the form sends it again.
    did = db.create_drama(title_en="T")
    body = {"summary": "mine", "custom_tags": "a, b", "new_series_name": "Saga",
            "expected": {"summary": "", "custom_tags": "", "series_id": 0}}
    first = ds.update_drama_metadata(did, **body)
    again = ds.update_drama_metadata(did, **body)
    assert again["summary"] == "mine" and again["series_id"] == first["series_id"] is not None


@pytest.mark.parametrize("expected", [{"status": "aligned"}, {"new_series_name": "x"}, ["summary"], "summary"])
def test_expected_names_only_fields_a_save_can_change(isolated_db, expected):
    did = db.create_drama(title_en="T", summary="first")
    with pytest.raises(InvalidInputError):
        ds.update_drama_metadata(did, summary="mine", expected=expected)
    assert db.get_drama(did)["summary"] == "first"
