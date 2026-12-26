"""A chapter check that is cut short, whose series changes while the site is being read, or whose site gave its
chapters other ids: nothing it found is lost, and nothing goes where the series no longer points. Fake
adapters only, no network."""

import pytest

import background_jobs
import db
from services import chapter_check_service, sources_import_service, sources_save_service
from services import sources_tracking_service as tracking
from sources import pipeline, registry, store
from sources.models import ChapterInfo
from tests.job_helpers import wait_for_job
from tests.test_sources_tracked_link_staleness import (  # noqa: F401  (env is a fixture)
    HOST, SERIES, _cycle_then_wait, _make, _p, _row, _track, _user, env,
)


class _AppClosed(BaseException):
    """The process going away: no `except Exception` on the way out runs."""


def _novel(title="Novel", **kw):
    return db.create_drama(title_en=title, media_type="novel", content_mode="novel_narration", **kw)


def _linked(env):
    env["alpha"] = _make("alpha")
    did = _novel()
    _track("alpha")
    tracking.set_tracked_drama("alpha", SERIES, did)
    return did


def _closes(*_a, **_kw):
    raise _AppClosed()


def _waiting(did, source="alpha"):
    return [(r["chapter_id"], r["status"]) for r in store.import_retry_rows(source, SERIES, did)]


def _known(source="alpha"):
    return {c["chapter_id"]: c["title"] for c in store.known_chapters(source, SERIES)}


def _listing(cls, *chapters):
    """Makes an adapter class list these (id, title) chapters."""
    cls.get_chapters = lambda self, series_id: [
        ChapterInfo(cls.name, series_id, cid, title, f"{HOST}/c/{cid}") for cid, title in chapters]


def _during_the_fetch(cls, change):
    """Runs `change` while the check is reading the chapter list."""
    read = cls.get_chapters

    def get_chapters(self, series_id):
        change()
        return read(self, series_id)
    cls.get_chapters = get_chapters


# ---------------------------------------------------------------------------
# The app closes during a check
# ---------------------------------------------------------------------------

def test_chapters_found_before_the_app_closed_wait_for_their_import(env, monkeypatch):
    did = _linked(env)
    monkeypatch.setattr(pipeline, "start_import", _closes)
    with pytest.raises(_AppClosed):
        chapter_check_service.run_check_cycle()
    assert [n["chapter_id"] for n in store.list_notifications()] == ["c3", "c2"]
    assert _waiting(did) == [("c2", "not_attempted"), ("c3", "not_attempted")]


def test_an_import_the_app_closed_under_leaves_its_chapters_waiting(env, monkeypatch):
    did = _linked(env)
    monkeypatch.setattr(pipeline.job_launch, "start_job", lambda *a, **kw: True)   # its thread never ran
    chapter_check_service.run_check_cycle()
    assert _waiting(did) == [("c2", "not_attempted"), ("c3", "not_attempted")]


def test_chapters_found_before_the_app_closed_are_saved_by_the_next_check(env, monkeypatch, tmp_path):
    db.set_app_setting("comic_save", {"folder": str(tmp_path)})
    env["alpha"] = _make("alpha", comic=True)
    _track("alpha")
    store.set_tracked_save("alpha", SERIES, True)
    with monkeypatch.context() as m:
        m.setattr(sources_save_service, "save_series_chapters", _closes)
        with pytest.raises(_AppClosed):
            chapter_check_service.run_check_cycle()
    assert store.save_pending_ids(_row("alpha")) == ["c2", "c3"]
    summary = chapter_check_service.run_check_cycle()
    assert summary["new"] == 0 and summary["saved"] == ["Series T"]
    assert len(list(tmp_path.rglob("*.cbz"))) == 2 and store.save_pending_ids(_row("alpha")) == []


def test_a_finished_import_leaves_nothing_waiting(env):
    did = _linked(env)
    store.record_imported("alpha", SERIES, "c2", did)     # imported by hand before the check saw it
    _cycle_then_wait(did)
    assert env["alpha"].calls == ["c3"]
    with store.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM import_retry").fetchone()[0] == 0


@pytest.mark.parametrize("refused", ["off", "unlinked", "not theirs"])
def test_nothing_waits_in_a_title_the_check_would_not_import_into(env, refused):
    env["alpha"] = _make("alpha")
    owner, member = _user("a@example.com"), _user("b@example.com")
    did = _novel(owner_user_id=owner, is_private=0)
    _track("alpha", follower=member)
    tracking.set_tracked_drama("alpha", SERIES, did, principal=_p(member))
    if refused == "off":
        tracking.set_tracked_auto_import("alpha", SERIES, False, principal=_p(member))
    elif refused == "unlinked":
        tracking.set_tracked_drama("alpha", SERIES, None, principal=_p(member))
    else:
        from services import ownership_service
        ownership_service.set_private(_p(owner), "drama", did, True)
    assert chapter_check_service.run_check_cycle()["new"] == 2
    with store.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM import_retry").fetchone()[0] == 0


# ---------------------------------------------------------------------------
# The series changes while the site is being read
# ---------------------------------------------------------------------------

def _back_catalogue(env):
    did = _linked(env)
    chapters = [(f"c{n}", f"Chapter c{n}") for n in range(1, 31)]
    _listing(env["alpha"], *chapters)
    store.track_series("alpha", SERIES, "Series T", "", did,
                       known_chapters=[ChapterInfo("alpha", SERIES, c, t) for c, t in chapters])
    return did


def test_a_series_untracked_during_its_check_imports_nothing(env):
    did = _back_catalogue(env)
    _during_the_fetch(env["alpha"], lambda: store.untrack_series("alpha", SERIES))
    summary, _ = _cycle_then_wait(did)
    assert summary["queued"] == [] and summary["new"] == 0 and summary["errors"] == {}
    assert env["alpha"].calls == [] and _waiting(did) == []
    # Nothing is left behind for a series nobody follows.
    assert _known() == {} and store.list_notifications() == []


def test_a_series_untracked_before_its_turn_is_not_fetched(env):
    env["alpha"], env["beta"] = _make("alpha"), _make("beta")
    for name, title in (("alpha", "A first"), ("beta", "B second")):
        store.track_series(name, SERIES, title, "", None)
    _during_the_fetch(env["alpha"], lambda: store.untrack_series("beta", SERIES))
    _during_the_fetch(env["beta"], lambda: pytest.fail("the site was asked about a series nobody follows"))
    summary = chapter_check_service.run_check_cycle()
    assert summary["checked"] == 1 and summary["errors"] == {}


def test_a_series_relinked_during_its_check_imports_into_the_new_title(env):
    old = _linked(env)
    new = _novel("Another novel")
    _during_the_fetch(env["alpha"], lambda: tracking.set_tracked_drama("alpha", SERIES, new))
    chapter_check_service.run_check_cycle()
    for did in (old, new):
        wait_for_job(pipeline.import_job_id(did), missing_ok=True)
    assert store.imported_chapter_ids("alpha", SERIES, new) == {"c2", "c3"}
    assert store.imported_chapter_ids("alpha", SERIES, old) == set() and _waiting(old) == []


@pytest.mark.parametrize("change", ["unlinked", "import off", "save off"])
def test_a_switch_turned_off_during_the_check_is_kept(env, change, tmp_path):
    db.set_app_setting("comic_save", {"folder": str(tmp_path)})
    env["alpha"] = _make("alpha", comic=True)
    did = db.create_drama(title_en="Comic", media_type="manhua")
    _track("alpha")
    tracking.set_tracked_drama("alpha", SERIES, did)
    store.set_tracked_save("alpha", SERIES, change == "save off")
    _during_the_fetch(env["alpha"], {
        "unlinked": lambda: tracking.set_tracked_drama("alpha", SERIES, None),
        "import off": lambda: tracking.set_tracked_auto_import("alpha", SERIES, False),
        "save off": lambda: store.set_tracked_save("alpha", SERIES, False)}[change])
    summary, _ = _cycle_then_wait(did)
    assert summary["new"] == 2 and summary["saved"] == []
    assert summary["queued"] == (["Series T"] if change == "save off" else [])
    assert list(tmp_path.rglob("*.cbz")) == [] and store.save_pending_ids(_row("alpha")) == []
    if change != "save off":
        assert env["alpha"].calls == [] and _waiting(did) == []


def test_a_series_relinked_while_its_chapters_were_saved_imports_into_the_new_title(env, monkeypatch, tmp_path):
    db.set_app_setting("comic_save", {"folder": str(tmp_path)})
    env["alpha"] = _make("alpha", comic=True)
    old, new = (db.create_drama(title_en=t, media_type="manhua") for t in ("Old", "New"))
    _track("alpha")
    tracking.set_tracked_drama("alpha", SERIES, old)
    store.set_tracked_save("alpha", SERIES, True)
    save = sources_save_service.save_series_chapters

    def relinked_meanwhile(*a, **kw):
        tracking.set_tracked_drama("alpha", SERIES, new)
        return save(*a, **kw)
    monkeypatch.setattr(sources_save_service, "save_series_chapters", relinked_meanwhile)
    chapter_check_service.run_check_cycle()
    for did in (old, new):
        wait_for_job(pipeline.import_job_id(did), missing_ok=True)
    assert store.imported_chapter_ids("alpha", SERIES, new) == {"c2", "c3"}
    assert store.imported_chapter_ids("alpha", SERIES, old) == set() and _waiting(old) == []


def test_a_title_linked_while_the_chapters_were_saved_gets_only_later_ones(env, monkeypatch, tmp_path):
    """As with a link made after the check: what was already there is the person's to import."""
    db.set_app_setting("comic_save", {"folder": str(tmp_path)})
    env["alpha"] = _make("alpha", comic=True)
    did = db.create_drama(title_en="Comic", media_type="manhua")
    _track("alpha")
    store.set_tracked_save("alpha", SERIES, True)
    save = sources_save_service.save_series_chapters

    def linked_meanwhile(*a, **kw):
        tracking.set_tracked_drama("alpha", SERIES, did)
        return save(*a, **kw)
    monkeypatch.setattr(sources_save_service, "save_series_chapters", linked_meanwhile)
    summary, _ = _cycle_then_wait(did)
    assert summary["saved"] == ["Series T"] and summary["queued"] == [] and summary["errors"] == {}
    assert store.imported_chapter_ids("alpha", SERIES, did) == set() and _waiting(did) == []


def test_a_series_a_member_linked_during_the_check_never_gets_the_owners_browser(env, monkeypatch):
    env["alpha"] = _make("alpha")
    member = _user("b@example.com")
    did = _novel(owner_user_id=member)
    _track("alpha", follower=member)
    tracking.set_tracked_auto_import("alpha", SERIES, True)
    _during_the_fetch(env["alpha"], lambda: tracking.set_tracked_drama("alpha", SERIES, did, principal=_p(member)))
    used = []
    monkeypatch.setattr(pipeline, "start_import", lambda *a, allow_browser, **kw: used.append(allow_browser) or True)
    assert chapter_check_service.run_check_cycle(allow_browser=True)["queued"] == ["Series T"]
    assert used == [False]


def test_waiting_chapters_move_with_the_link_but_for_a_half_written_one(isolated_db):
    old, new = _novel("Old"), _novel("New")
    store.record_import_retry("alpha", SERIES, old, [(c, c, "not_attempted", "") for c in ("c2", "c4", "c5")])
    store.mark_text_in_flight("alpha", SERIES, old, "c3", "c3", "cut short", 120)
    store.record_imported("alpha", SERIES, "c4", new)
    store.record_import_retry("alpha", SERIES, new, [("c5", "c5", "failed", "down")])
    store.move_waiting("alpha", SERIES, ["c2", "c3", "c4", "c5"], old, new)
    assert _waiting(old) == [("c3", "failed")]      # its offset is into the old title's text
    assert sorted(_waiting(new)) == [("c2", "not_attempted"), ("c5", "failed")]
    store.move_waiting("alpha", SERIES, ["c2"], new, None)
    assert _waiting(new) == [("c5", "failed")]


def test_a_save_turned_off_while_it_ran_owes_nothing(env, monkeypatch, tmp_path):
    db.set_app_setting("comic_save", {"folder": str(tmp_path)})
    env["alpha"] = _make("alpha", comic=True)
    _track("alpha")
    store.set_tracked_save("alpha", SERIES, True)

    def turned_off_then_failed(*_a, **_kw):
        store.set_tracked_save("alpha", SERIES, False)
        raise OSError("the disk went away")
    monkeypatch.setattr(sources_save_service, "save_series_chapters", turned_off_then_failed)
    chapter_check_service.run_check_cycle()
    assert store.save_pending_ids(_row("alpha")) == []


# ---------------------------------------------------------------------------
# A site whose chapter ids are places in its list gives them out again
# ---------------------------------------------------------------------------

def _numbered(env, *titles):
    """A followed series whose site numbers its chapters 1, 2, 3 by place, linked to a title that has them all."""
    env["alpha"] = _make("alpha")
    env["alpha"].chapter_ids_are_places = True
    did = _novel()
    store.track_series("alpha", SERIES, "Series T", "", did, known_chapters=[
        ChapterInfo("alpha", SERIES, str(n), t) for n, t in enumerate(titles, 1)])
    for n in range(1, len(titles) + 1):
        store.record_imported("alpha", SERIES, str(n), did)
    return did


def _now_lists(env, *titles):
    _listing(env["alpha"], *((str(n), t) for n, t in enumerate(titles, 1)))


def _announced():
    return [(n["chapter_id"], n["title"]) for n in reversed(store.list_notifications())]


def test_a_chapter_put_between_others_is_the_one_announced(env):
    did = _numbered(env, "Dawn", "Noon", "Dusk")
    _now_lists(env, "Dawn", "A letter", "Noon", "Dusk")
    _cycle_then_wait(did)
    assert _announced() == [("2", "A letter")]
    assert _waiting(did) == [("2", "partial")] and env["alpha"].calls == []
    assert store.imported_chapter_ids("alpha", SERIES, did) == {"1", "3", "4"}
    assert _known() == {"1": "Dawn", "2": "A letter", "3": "Noon", "4": "Dusk"}
    assert chapter_check_service.run_check_cycle()["new"] == 0


def test_a_chapter_taken_down_and_put_back_is_not_imported_twice(env):
    did = _numbered(env, "Dawn", "Noon", "Dusk")
    for titles in (["Dawn", "Dusk"], ["Dawn", "Noon", "Dusk"]):
        _now_lists(env, *titles)
        _cycle_then_wait(did)
    assert _waiting(did) == [("2", "partial")] and env["alpha"].calls == []


def test_an_import_by_hand_goes_by_the_list_it_was_picked_from(env):
    """The site added a chapter since the last check, so the marks were still by the earlier numbers."""
    did = _numbered(env, "Dawn", "Noon", "Dusk")
    with store.connect() as conn:
        conn.execute("DELETE FROM imported_chapters")
    _now_lists(env, "Dawn", "Noon", "Dusk")
    _by_hand(did, "1", "2")
    _now_lists(env, "Dawn", "A letter", "Noon", "Dusk")
    _by_hand(did, "3")        # "Noon", which it has
    assert env["alpha"].calls == ["1", "2"] and store.imported_chapter_ids("alpha", SERIES, did) == {"1", "3"}
    _cycle_then_wait(did)
    assert _announced() == [("2", "A letter")]
    assert store.imported_chapter_ids("alpha", SERIES, did) == {"1", "3"}


def _by_hand(did, *ids):
    sources_import_service.start_chapter_import("alpha", SERIES, list(ids), did)
    wait_for_job(pipeline.import_job_id(did))


def test_a_retitled_last_chapter_still_waits_to_be_looked_at_after_an_import_by_hand(env):
    did = _numbered(env, "Dawn", "Noon", "Dusk")
    _now_lists(env, "Dawn", "Noon", "The long evening", "Night")
    _by_hand(did, "4")
    _cycle_then_wait(did)
    assert _waiting(did) == [("3", "partial")] and env["alpha"].calls == ["4"]


def test_a_chapter_imported_by_hand_is_not_imported_again_after_the_list_changed_twice(env):
    did = _numbered(env, "Dawn", "Noon", "Dusk")
    _now_lists(env, "Dawn", "Noon", "Dusk", "Night")
    _by_hand(did, "4")
    _now_lists(env, "Dawn", "A letter", "Noon", "Dusk", "Night")
    _by_hand(did, "2")
    _cycle_then_wait(did)
    assert _waiting(did) == [("5", "partial")] and env["alpha"].calls == ["4", "2"]


def test_no_chapter_gets_another_number_while_an_import_runs(env, monkeypatch):
    did = _numbered(env, "Dawn", "Noon", "Dusk")
    _now_lists(env, "Dawn", "A letter", "Noon", "Dusk")
    with monkeypatch.context() as m:
        m.setattr(background_jobs, "is_running", lambda job_id: job_id == pipeline.import_job_id(did))
        assert chapter_check_service.run_check_cycle()["checked"] == 0
    assert _known() == {"1": "Dawn", "2": "Noon", "3": "Dusk"}
    _cycle_then_wait(did)
    assert _announced() == [("2", "A letter")]


def test_a_new_chapter_is_found_after_an_older_one_was_removed(env):
    did = _numbered(env, "Dawn", "Noon", "Dusk", "Night")
    _now_lists(env, "Dawn", "Dusk", "Night", "Morning")
    _cycle_then_wait(did)
    assert _announced() == [("4", "Morning")] and env["alpha"].calls == ["4"]
    assert store.imported_chapter_ids("alpha", SERIES, did) == {"1", "2", "3", "4"}


def test_a_chapter_in_the_place_of_a_removed_one_waits_to_be_looked_at(env):
    """It may be the old chapter under another title, so it is announced but never imported a second time."""
    did = _numbered(env, "Dawn", "Noon", "On a break until spring")
    _now_lists(env, "Dawn", "Noon", "Dusk")
    summary, _ = _cycle_then_wait(did)
    assert _announced() == [("3", "Dusk")] and env["alpha"].calls == []
    [row] = store.import_retry_rows("alpha", SERIES, did)
    assert (row["chapter_id"], row["title"], row["status"]) == ("3", "Dusk", "partial") and row["error"]
    assert list(summary["errors"]) == ["Series T"] and summary["queued"] == []
    assert chapter_check_service.run_check_cycle()["new"] == 0


def test_a_chapter_given_another_title_is_not_new(env):
    did = _numbered(env, "Dawn", "Noon", "Dusk")
    _now_lists(env, "Dawn", "Something else", "Dusk (revised)")
    _cycle_then_wait(did)
    assert _announced() == [] and _waiting(did) == []
    assert _known() == {"1": "Dawn", "2": "Something else", "3": "Dusk (revised)"}


def test_a_chapter_still_waiting_follows_to_its_new_number(env):
    did = _numbered(env, "Dawn", "Noon", "Dusk")
    with store.connect() as conn:
        conn.execute("DELETE FROM imported_chapters WHERE chapter_id='3'")
    store.record_import_retry("alpha", SERIES, did, [("3", "Dusk", "failed", "down")])
    _now_lists(env, "Dawn", "A letter", "Noon", "Dusk")
    _cycle_then_wait(did)
    assert [(r["chapter_id"], r["title"]) for r in store.import_retry_rows("alpha", SERIES, did)] == [
        ("4", "Dusk"), ("2", "A letter")]
    assert store.imported_chapter_ids("alpha", SERIES, did) == {"1", "3"}


def test_a_chapter_imported_by_hand_before_the_list_changed_is_not_imported_twice(env):
    """The check never saw its title, so it can't tell where it went: every new one is to be looked at."""
    did = _numbered(env, "Dawn", "Noon", "Dusk")
    store.record_imported("alpha", SERIES, "4", did)            # "Night"
    _now_lists(env, "Dawn", "A letter", "Noon", "Dusk", "Night")
    _cycle_then_wait(did)
    assert _announced() == [("2", "A letter"), ("5", "Night")] and env["alpha"].calls == []
    assert _waiting(did) == [("2", "partial"), ("5", "partial")]
    assert store.imported_chapter_ids("alpha", SERIES, did) == {"1", "3", "4"}


def test_a_number_used_by_hand_before_the_list_changed_does_not_hide_a_later_chapter(env):
    did = _numbered(env, "Dawn", "Noon", "Dusk")
    store.record_imported("alpha", SERIES, "4", did)            # "Night"
    _now_lists(env, "Dawn", "Dusk", "Night")
    _cycle_then_wait(did)
    _now_lists(env, "Dawn", "Dusk", "Night", "Morning")
    _cycle_then_wait(did)
    assert _waiting(did) == [("3", "partial")] and env["alpha"].calls == ["4"]


def test_an_earlier_announcement_follows_its_chapter(env):
    did = _numbered(env, "Dawn", "Noon")
    _now_lists(env, "Dawn", "Noon", "Dusk")
    _cycle_then_wait(did)
    _now_lists(env, "Dawn", "A letter", "Noon", "Dusk")
    _cycle_then_wait(did)
    assert _announced() == [("4", "Dusk"), ("2", "A letter")]


def test_a_short_answer_from_the_site_does_not_bring_its_chapters_back(env):
    did = _numbered(env, "Dawn", "Noon", "Dusk")
    _now_lists(env, "Dawn")
    _cycle_then_wait(did)
    _now_lists(env, "Dawn", "Noon", "Dusk")
    _cycle_then_wait(did)
    assert _announced() == [] and len(_known()) == 3


def test_a_site_with_ids_of_its_own_goes_by_them_alone(env):
    did = _numbered(env, "Dawn", "Noon", "Dusk")
    env["alpha"].chapter_ids_are_places = False
    _now_lists(env, "Dawn", "Noon", "A completely different title")
    _cycle_then_wait(did)
    assert _announced() == [] and _waiting(did) == []


# ---------------------------------------------------------------------------
# Chapters still owed a save or an import when the site lists them differently
# ---------------------------------------------------------------------------

def _owed_saves(env, monkeypatch, tmp_path):
    """A followed comic series that saves as CBZ and still owes c2 and c3."""
    db.set_app_setting("comic_save", {"folder": str(tmp_path)})
    env["alpha"] = _make("alpha", comic=True)
    _track("alpha")
    store.set_tracked_save("alpha", SERIES, True)
    with monkeypatch.context() as m:
        m.setattr(sources_save_service, "save_series_chapters", _closes)
        with pytest.raises(_AppClosed):
            chapter_check_service.run_check_cycle()
    assert store.save_pending_ids(_row("alpha")) == ["c2", "c3"]


def _short_listing(cls):
    """Makes an adapter class read only the first part of its list, as a site does when a later page fails."""
    def get_chapters(self, series_id):
        self.chapter_notice = "Only the first page of this chapter list was read."
        return [ChapterInfo(cls.name, series_id, "c1", "Chapter c1", f"{HOST}/c/c1")]
    cls.get_chapters = get_chapters


def _saved_now(ids):
    rows, _ = sources_save_service.save_series_chapters(registry.get_adapter("alpha"), "alpha", SERIES, ids)
    sources_save_service.settle_owed("alpha", SERIES, None, rows)
    return rows


def test_a_short_list_leaves_owed_saves_owed(env, monkeypatch, tmp_path):
    _owed_saves(env, monkeypatch, tmp_path)
    read = env["alpha"].get_chapters
    _short_listing(env["alpha"])
    rows = _saved_now(["c2", "c3"])
    assert {r["outcome"] for r in rows} == {"not_attempted"}
    assert store.save_pending_ids(_row("alpha")) == ["c2", "c3"]
    env["alpha"].get_chapters = read
    assert chapter_check_service.run_check_cycle()["saved"] == ["Series T"]
    assert len(list(tmp_path.rglob("*.cbz"))) == 2 and store.save_pending_ids(_row("alpha")) == []


def test_an_owed_save_is_made_from_the_copy_the_site_lists_now(env, monkeypatch, tmp_path):
    _owed_saves(env, monkeypatch, tmp_path)
    env["alpha"].chapter_ids_change = True
    _listing(env["alpha"], ("c1", "Chapter c1"), ("c2b", "Chapter c2"), ("c3", "Chapter c3"))
    assert chapter_check_service.run_check_cycle()["saved"] == ["Series T"]
    assert len(list(tmp_path.rglob("*.cbz"))) == 2 and store.save_pending_ids(_row("alpha")) == []
    assert "c2b" in env["alpha"].calls


def _owed_imports(env, monkeypatch):
    """A followed novel linked to a title, with c2 and c3 waiting in its retry list."""
    did = _linked(env)
    with monkeypatch.context() as m:
        m.setattr(pipeline, "start_import", _closes)
        with pytest.raises(_AppClosed):
            chapter_check_service.run_check_cycle()
    assert _waiting(did) == [("c2", "not_attempted"), ("c3", "not_attempted")]
    return did


def _retried(did, ids):
    started = sources_import_service.start_chapter_import("alpha", SERIES, ids, did)
    return wait_for_job(started["job_id"])


def test_a_short_list_leaves_waiting_imports_waiting(env, monkeypatch):
    did = _owed_imports(env, monkeypatch)
    _short_listing(env["alpha"])
    _retried(did, ["c2", "c3"])
    assert _waiting(did) == [("c2", "not_attempted"), ("c3", "not_attempted")]
    assert [r["title"] for r in store.import_retry_rows("alpha", SERIES, did)] == ["Chapter c2", "Chapter c3"]


def test_a_waiting_import_is_made_from_the_copy_the_site_lists_now(env, monkeypatch):
    did = _owed_imports(env, monkeypatch)
    env["alpha"].chapter_ids_change = True
    _listing(env["alpha"], ("c1", "Chapter c1"), ("c2b", "Chapter c2"), ("c3", "Chapter c3"))
    chapter_check_service.run_check_cycle()
    _retried(did, ["c2", "c3"])
    assert _waiting(did) == [] and sorted(env["alpha"].calls) == ["c2b", "c3"]


def test_a_title_two_listed_chapters_share_finds_neither(env, monkeypatch):
    did = _owed_imports(env, monkeypatch)
    env["alpha"].chapter_ids_change = True
    _listing(env["alpha"], ("c1", "Chapter c1"), ("c2b", "Chapter c2"), ("c2x", "Chapter c2"), ("c3", "Chapter c3"))
    _retried(did, ["c2", "c3"])
    assert env["alpha"].calls == ["c3"] and _waiting(did) == []
