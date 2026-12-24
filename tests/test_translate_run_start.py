"""Tests for start_translate_run + POST /api/translate-run/dramas/{id}/run
(Migration Slice 40). Fully mocked: the offline test engine, no network."""
import os
import threading
import time

import pytest
from fastapi.testclient import TestClient

from jobs import job_launch, job_runner, job_table
import db
from engine_backends import engine_registry
from api.server import create_app
from core import Line
from services import settings_service, translate_run_service as svc
from lib.errors import (ConflictError, DependencyUnavailableError,
                                      InvalidInputError, NotFoundError,
                                      UnsupportedOperationError)
from tests.job_helpers import wait_for_job


def _seed(texts):
    did = db.create_drama(title_zh="D")
    db.save_lines(did, [Line(idx=i, start=i, end=i + 1, zh=z, en=en)
                        for i, (z, en) in enumerate(texts)])
    return did



def test_run_translates_only_empty_lines_and_keeps_manual_edits(isolated_db):
    did = _seed([("你好", ""), ("再见", "My hand edit"), ("谢谢", "")])
    out = svc.start_translate_run(did, engine_name="fake")
    assert out["job_id"] == f"translate_{did}" and out["target_line_count"] == 2
    assert wait_for_job(out["job_id"])["status"] == "done"
    ens = {r["zh"]: r["en"] for r in db.load_lines(did)}
    assert ens["再见"] == "My hand edit"
    assert ens["你好"] and ens["谢谢"]


def test_english_typed_while_the_run_works_is_kept(isolated_db, monkeypatch):
    from tests.fake_engine import FakeEngine
    did = _seed([("你好", ""), ("谢谢", "")])
    real = FakeEngine.translate_batch

    def user_types_then_translate(self, zh_lines, context):
        [ln] = [ln for ln in db.load_line_objects(did) if ln.zh == "谢谢"]
        if not ln.en:
            ln.en = "Typed while it ran"
            db.save_lines(did, [ln], fields=("en",))
        return real(self, zh_lines, context)
    monkeypatch.setattr(FakeEngine, "translate_batch", user_types_then_translate)
    job = wait_for_job(svc.start_translate_run(did, engine_name="fake")["job_id"])
    assert job["status"] == "done"
    rows = {r["zh"]: r for r in db.load_lines(did)}
    assert rows["谢谢"]["en"] == "Typed while it ran"
    assert rows["你好"]["en"].startswith("[TEST]")
    assert job["result"]["kept_your_edit"] == [rows["谢谢"]["id"]]
    # The version the run saved holds the kept edit, so restoring it later
    # doesn't bring the machine English back over it.
    [version] = db.list_translation_versions(did)
    saved = {ln["zh"]: ln["en"] for ln in db.get_translation_version(version["id"])["lines"]}
    assert saved["谢谢"] == "Typed while it ran"


def test_refused_force_start_takes_no_undo_point(isolated_db, monkeypatch):
    did = _seed([("你好", "old")])
    monkeypatch.setattr(job_launch, "start_job", lambda *a, **k: False)
    with pytest.raises(ConflictError):
        svc.start_translate_run(did, engine_name="fake", force_retranslate=True)
    assert db.list_line_history(did) == []


def test_force_retranslate_keeps_an_undo_point_of_the_old_english(isolated_db):
    did = _seed([("你好", "old")])
    wait_for_job(svc.start_translate_run(did, engine_name="fake", force_retranslate=True)["job_id"])
    [snap] = db.list_line_history(did)
    assert snap["label"] == "before force re-translate"
    assert [ln["en"] for ln in db.get_line_history_snapshot(snap["id"])] == ["old"]


def test_line_ids_restrict_targets_and_write_is_by_id(isolated_db):
    did = _seed([("一", ""), ("二", ""), ("三", "")])
    rows = db.load_lines(did)
    out = svc.start_translate_run(did, engine_name="fake", line_ids=[rows[1]["id"]])
    assert out["target_line_count"] == 1
    wait_for_job(out["job_id"])
    after = {r["zh"]: r["en"] for r in db.load_lines(did)}
    assert after["二"] and not after["一"] and not after["三"]


def test_write_is_field_scoped_en_only(isolated_db, monkeypatch):
    did = _seed([("一", "")])
    calls = []
    real = db.save_lines

    def spy(d, ls, fields=None, **kw):
        calls.append(fields)
        return real(d, ls, fields=fields, **kw)
    monkeypatch.setattr(db, "save_lines", spy)
    wait_for_job(svc.start_translate_run(did, engine_name="fake")["job_id"])
    # Translation writes `en`; finish_translation_run's density pass writes
    # only flag fields. Never a full sync (fields=None).
    assert calls and ("en",) in calls
    assert all(f in (("en",), ("flag", "flag_note")) for f in calls)


def test_force_retranslate_overwrites(isolated_db):
    did = _seed([("你好", "old")])
    out = svc.start_translate_run(did, engine_name="fake", force_retranslate=True)
    wait_for_job(out["job_id"])
    assert db.load_lines(did)[0]["en"] != "old"


def test_errors(isolated_db, monkeypatch):
    with pytest.raises(NotFoundError):
        svc.start_translate_run(999)
    did = _seed([("你好", "")])
    with pytest.raises(InvalidInputError):
        svc.start_translate_run(did, engine_name="nope")
    with pytest.raises(InvalidInputError):
        svc.start_translate_run(did, engine_name="fake", line_ids=[123456])
    with pytest.raises(InvalidInputError):
        svc.start_translate_run(did, engine_name="fake", locale="fr")
    done = _seed([("你好", "hi")])
    with pytest.raises(UnsupportedOperationError):
        svc.start_translate_run(done, engine_name="fake")
    monkeypatch.setattr(settings_service, "resolve_key", lambda *a, **k: None)
    with pytest.raises(DependencyUnavailableError) as exc:
        svc.start_translate_run(did, engine_name="claude")
    assert exc.value.args[0] == "No claude key is configured. Add it in Settings."


def test_duplicate_start_conflicts(isolated_db):
    did = _seed([("你好", "")])
    job_launch.start_job(f"translate_{did}", lambda: time.sleep(0.5))
    with pytest.raises(ConflictError):
        svc.start_translate_run(did, engine_name="fake")


def test_secret_not_in_job_error(isolated_db, monkeypatch):
    did = _seed([("你好", "")])
    real = settings_service.resolve_key
    monkeypatch.setattr(
        settings_service, "resolve_key",
        lambda k, *a, **kw: "sk-ant-SECRETSECRETSECRET1234" if k == "claude" else real(k, *a, **kw))

    class Boom:
        name, model = "claude", "m"

        def translate_batch(self, *a, **k):
            raise RuntimeError("bad key sk-ant-SECRETSECRETSECRET1234")
    monkeypatch.setitem(engine_registry.ENGINES, "claude", lambda *a, **k: Boom())
    out = svc.start_translate_run(did, engine_name="claude")
    job = wait_for_job(out["job_id"])
    assert "SECRETSECRET" not in repr(job)
    assert "SECRETSECRET" not in str(db.get_drama(did).get("last_translate_errors"))


def test_api_endpoint_status_codes(isolated_db):
    client = TestClient(create_app())
    assert client.post("/api/translate-run/dramas/999/run", json={}).status_code == 404
    did = _seed([("你好", "")])
    assert client.post(f"/api/translate-run/dramas/{did}/run",
                       json={"engine": "fake", "bogus": 1}).status_code == 422
    r = client.post(f"/api/translate-run/dramas/{did}/run", json={"engine": "fake"})
    assert r.status_code == 200 and r.json()["target_line_count"] == 1
    wait_for_job(r.json()["job_id"])
    assert db.load_lines(did)[0]["en"]


def _spy_guidelines(monkeypatch):
    seen = []
    real = svc.translation_guide.build_style_guidelines

    def spy(*a, **k):
        seen.append(k)
        return real(*a, **k)
    monkeypatch.setattr(svc.translation_guide, "build_style_guidelines", spy)
    return seen


def test_prompt_toggles_default_to_the_tab_widget_defaults(isolated_db, monkeypatch):
    seen = _spy_guidelines(monkeypatch)
    did = _seed([("你好", "")])
    wait_for_job(svc.start_translate_run(did, engine_name="fake")["job_id"])
    assert seen[-1]["include_genre_notes"] is True
    assert seen[-1]["default_female_pronouns"] is False


def test_prompt_toggles_override_reach_the_guidelines(isolated_db, monkeypatch):
    seen = _spy_guidelines(monkeypatch)
    did = _seed([("你好", "")])
    wait_for_job(svc.start_translate_run(did, engine_name="fake",
                                  default_female_pronouns=True,
                                  include_genre_notes=False)["job_id"])
    assert seen[-1]["include_genre_notes"] is False
    assert seen[-1]["default_female_pronouns"] is True


def test_memory_examples_reach_the_prompt_only_when_asked(isolated_db, monkeypatch):
    seen = _spy_guidelines(monkeypatch)
    client = TestClient(create_app())
    did = _seed([("你放心吧我一定会照顾好她的呢", "")])
    db.update_drama(did, series_id=db.get_or_create_series("S"))
    db.record_translation_memory(db.get_drama(did)["series_id"], "你放心吧我一定会好好照顾她的", "Leave her to me.")
    r = client.post(f"/api/translate-run/dramas/{did}/run", json={"engine": "fake"})
    wait_for_job(r.json()["job_id"])
    assert not seen[-1].get("examples")
    r = client.post(f"/api/translate-run/dramas/{did}/run",
                    json={"engine": "fake", "memory_examples": True, "force_retranslate": True})
    assert r.status_code == 200, r.text
    wait_for_job(r.json()["job_id"])
    assert [e["translation"] for e in seen[-1]["examples"]] == ["Leave her to me."]
    assert client.post(f"/api/translate-run/dramas/{did}/run",
                       json={"engine": "fake", "memory_examples": "maybe"}).status_code == 422


def test_api_passes_prompt_toggles_and_validates_them(isolated_db, monkeypatch):
    seen = _spy_guidelines(monkeypatch)
    client = TestClient(create_app())
    did = _seed([("你好", "")])
    assert client.post(f"/api/translate-run/dramas/{did}/run",
                       json={"engine": "fake",
                             "include_genre_notes": "maybe"}).status_code == 422
    r = client.post(f"/api/translate-run/dramas/{did}/run",
                    json={"engine": "fake", "default_female_pronouns": True,
                          "include_genre_notes": False})
    assert r.status_code == 200, r.text
    wait_for_job(r.json()["job_id"])
    assert seen[-1]["default_female_pronouns"] is True
    assert seen[-1]["include_genre_notes"] is False
    r = client.post(f"/api/translate-run/dramas/{did}/run",
                    json={"engine": "fake", "force_retranslate": True})
    assert r.status_code == 200, r.text
    wait_for_job(r.json()["job_id"])
    # Omitted toggles reuse what the previous run saved for the title.
    assert seen[-1]["default_female_pronouns"] is True
    assert seen[-1]["include_genre_notes"] is False
    r = client.post(f"/api/translate-run/dramas/{did}/run",
                    json={"engine": "fake", "force_retranslate": True,
                          "default_female_pronouns": False, "include_genre_notes": True})
    assert r.status_code == 200, r.text
    wait_for_job(r.json()["job_id"])
    assert seen[-1]["default_female_pronouns"] is False
    assert seen[-1]["include_genre_notes"] is True


def test_batch_size_over_the_cap_is_refused_with_a_clear_message(isolated_db):
    did = _seed([("你好", "")])
    with pytest.raises(InvalidInputError, match="can't be more than 90"):
        svc.start_translate_run(did, engine_name="fake", batch_size=200)
    job_id = svc.start_translate_run(did, engine_name="fake", batch_size=90)["job_id"]
    # The job thread must not outlive isolated_db's library folder.
    assert job_runner.wait_for_job_threads(5, [job_id])


def test_empty_engine_reply_finishes_with_errors(isolated_db, monkeypatch):
    class Empty:
        model = "fake-model"

        def translate_batch(self, zh_lines, context):
            return [""] * len(zh_lines)

    monkeypatch.setattr(engine_registry, "get_engine", lambda *a, **k: Empty())
    did = _seed([("你好", ""), ("再见", "")])
    job = wait_for_job(svc.start_translate_run(did, engine_name="fake")["job_id"])
    assert job["status"] == "done"
    assert len(job["result"]["errors"]) == 1
    assert [r["en"] or "" for r in db.load_lines(did)] == ["", ""]
    assert db.get_drama(did)["last_translate_errors"]


def _settings(job_id):
    import json
    return json.loads(db.get_job_record(job_id)["result_json"])["run_settings"]


def test_run_settings_name_the_engine_and_show_the_resolved_toggle_defaults(isolated_db):
    did = _seed([("你好", "")])
    out = svc.start_translate_run(did, engine_name="fake")
    wait_for_job(out["job_id"])
    settings = _settings(out["job_id"])
    assert settings["engine"] == "fake"
    assert settings["pronoun_hint"] is False and settings["genre_notes"] is True
    assert settings["bulk"] is False and settings["reflect"] is False


def test_a_refused_second_start_does_not_change_the_live_jobs_settings(isolated_db):
    did = _seed([("你好", ""), ("再见", "")])
    job_id = f"translate_{did}"
    job_table._jobs[job_id] = {
        "status": "running", "progress": 0.0, "message": "", "error": None,
        "cancel_requested": False, "result": None, "run_settings": {"batch_size": 3}}
    with pytest.raises(ConflictError):
        svc.start_translate_run(did, engine_name="fake", batch_size=7)
    assert job_table._jobs[job_id]["run_settings"] == {"batch_size": 3}


def test_a_new_run_shows_its_own_settings_not_the_previous_runs(isolated_db):
    did = _seed([("你好", ""), ("再见", "")])
    first = svc.start_translate_run(did, engine_name="fake", batch_size=7)
    wait_for_job(first["job_id"])
    assert _settings(first["job_id"])["batch_size"] == 7
    second = svc.start_translate_run(did, engine_name="fake", force_retranslate=True,
                                     batch_size=9)
    wait_for_job(second["job_id"])
    assert _settings(second["job_id"])["batch_size"] == 9


def test_live_run_is_refused_over_lines_a_bulk_batch_is_translating(isolated_db):
    did = _seed([("你好", ""), ("谢谢", "")])
    first, second = [r["id"] for r in db.load_lines(did)]
    db.create_bulk_job(did, "claude", "m", "submitted", [(first, "k", "h", "")])
    with pytest.raises(ConflictError):
        svc.start_translate_run(did, engine_name="fake")
    # Lines the batch does not cover are free to translate live.
    out = svc.start_translate_run(did, engine_name="fake", line_ids=[second])
    assert wait_for_job(out["job_id"])["status"] == "done"


def test_live_run_is_allowed_beside_a_finished_or_non_translate_bulk_job(isolated_db):
    did = _seed([("你好", "")])
    [lid] = [r["id"] for r in db.load_lines(did)]
    db.create_bulk_job(did, "claude", "m", "applied", [(lid, "k", "h", "")])
    db.create_bulk_job(did, "claude", "m", "submitted", [(lid, "k2", "h", "")], kind="flag")
    assert wait_for_job(svc.start_translate_run(did, engine_name="fake")["job_id"])["status"] == "done"


def test_live_run_is_refused_beside_a_pending_reflect_batch(isolated_db):
    did = _seed([("你好", "")])
    [lid] = [r["id"] for r in db.load_lines(did)]
    db.create_bulk_job(did, "claude", "m", "submitted", [(lid, "k", "h", "")], kind="reflect")
    with pytest.raises(ConflictError):
        svc.start_translate_run(did, engine_name="fake")


CHAPTERS = [("第1章 开始", ""), ("他说：你好。", ""), ("第2章 继续", ""), ("风很大。", ""), ("雨停了。", ""),
            ("第3章 结束", ""), ("天亮了。", "")]


def test_a_chapter_run_translates_only_that_chapter_and_estimates_only_it(isolated_db):
    did = _seed(CHAPTERS)
    whole = svc.estimate_translate_cost(did, "claude")
    one = svc.estimate_translate_cost(did, "claude", chapter_from=2, chapter_to=2)
    assert (whole["target_line_count"], one["target_line_count"]) == (7, 3)
    assert one["estimated_usd"] < whole["estimated_usd"]
    out = svc.start_translate_run(did, engine_name="fake", chapter_from=2, chapter_to=2)
    assert wait_for_job(out["job_id"])["status"] == "done"
    done = {r["zh"] for r in db.load_lines(did) if r["en"]}
    assert done == {"第2章 继续", "风很大。", "雨停了。"}
    # The next press carries on where it stopped: only chapters still without English.
    nxt = svc.start_translate_run(did, engine_name="fake", chapter_from=2, chapter_to=3)
    assert nxt["target_line_count"] == 2
    assert wait_for_job(nxt["job_id"])["status"] == "done"
    assert all(r["en"] for r in db.load_lines(did) if r["zh"] not in ("第1章 开始", "他说：你好。"))


def _save_source(did, text):
    from novel import novel_text
    folder = os.path.join(db.DRAMAS_DIR, str(did))
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, novel_text.NOVEL_SOURCE_FILENAME), "w", encoding="utf-8") as f:
        f.write(text)


def test_chapters_are_numbered_from_the_novel_text_as_chunk_and_tag_numbers_them(isolated_db):
    """A title chunked from chapter 3 on called that chapter 1 in Translate."""
    did = _seed(CHAPTERS[5:])
    _save_source(did, "\n".join(zh for zh, _ in CHAPTERS))
    out = svc.start_translate_run(did, engine_name="fake", chapter_from=3, chapter_to=3)
    assert wait_for_job(out["job_id"])["status"] == "done"
    assert all(r["en"] for r in db.load_lines(did))
    with pytest.raises(InvalidInputError, match="no lines yet"):
        svc.start_translate_run(did, engine_name="fake", chapter_from=1, chapter_to=2)
    with pytest.raises(InvalidInputError, match="this title has 3"):
        svc.start_translate_run(did, engine_name="fake", chapter_from=4)


def test_lines_that_no_longer_match_the_novel_text_use_their_own_headings(isolated_db):
    did = _seed(CHAPTERS)
    # As if a line of chapter 2 were edited in Review after Chunk & tag.
    _save_source(did, "\n".join(zh for zh, _ in CHAPTERS).replace("风很大。", "风很小。"))
    one = svc.estimate_translate_cost(did, "claude", chapter_from=2, chapter_to=2)
    assert one["target_line_count"] == 3


def test_edited_lines_of_a_title_chunked_from_a_later_chapter_keep_the_novels_numbers(isolated_db):
    """Numbering edited lines by their own headings called chapter 2 "chapter 1", so a run
    of chapter 1 translated it."""
    did = _seed(CHAPTERS[2:])
    _save_source(did, "\n".join(zh for zh, _ in CHAPTERS).replace("风很大。", "风很小。"))
    counts = [svc.estimate_translate_cost(did, "claude", chapter_from=n, chapter_to=n)["target_line_count"]
              for n in (2, 3)]
    assert counts == [3, 2]
    with pytest.raises(InvalidInputError, match="no lines yet"):
        svc.estimate_translate_cost(did, "claude", chapter_from=1, chapter_to=1)


def test_an_edited_heading_refuses_a_chapter_run_rather_than_guess(isolated_db):
    did = _seed(CHAPTERS[2:])
    _save_source(did, "\n".join(zh for zh, _ in CHAPTERS).replace("第3章 结束", "第3章 终章"))
    with pytest.raises(InvalidInputError, match="heading was edited"):
        svc.estimate_translate_cost(did, "claude", chapter_from=2, chapter_to=2)
    assert svc.estimate_translate_cost(did, "claude")["target_line_count"] == 5


def test_chapter_range_must_fit_and_not_mix_with_line_ids(isolated_db):
    did = _seed(CHAPTERS)
    with pytest.raises(InvalidInputError):
        svc.start_translate_run(did, engine_name="fake", chapter_from=4, chapter_to=4)
    with pytest.raises(InvalidInputError):
        svc.start_translate_run(did, engine_name="fake", chapter_from=1, chapter_to=2, line_ids=[1])


@pytest.mark.parametrize("texts, expected", [
    ([], "Transcribe it or paste a transcript"),
    ([("", ""), ("  ", "")], "No line has source text"),
    ([("你好", "Hello")], "already has an English translation"),
])
def test_nothing_to_translate_says_why(isolated_db, texts, expected):
    did = _seed(texts)
    with pytest.raises(UnsupportedOperationError, match=expected):
        svc.start_translate_run(did, engine_name="fake")


def _seed_checked(rows, **drama):
    """rows: (zh, en, checked)."""
    did = db.create_drama(title_zh="D", **drama)
    db.save_lines(did, [Line(idx=i, start=i, end=i + 1, zh=z, en=en, reviewed=checked)
                        for i, (z, en, checked) in enumerate(rows)])
    return did


def _by_zh(did):
    return {r["zh"]: (r["en"], bool(r["reviewed"])) for r in db.load_lines(did)}


def _tick(did, zh):
    [ln] = [ln for ln in db.load_line_objects(did) if ln.zh == zh]
    ln.reviewed = True
    db.save_lines(did, [ln], fields=("reviewed",))


KEEP_ROWS = [("你好", "Hello, checked", True), ("谢谢", "old", False), ("再见", "", False), ("好的", "", True)]


def test_keep_checked_leaves_checked_lines_and_redoes_the_rest(isolated_db):
    did = _seed_checked(KEEP_ROWS)
    out = svc.start_translate_run(did, engine_name="fake", force_retranslate=True, keep_checked=True)
    assert out["target_line_count"] == 3
    job = wait_for_job(out["job_id"])
    assert job["status"] == "done" and job["result"]["translated_count"] == 3
    assert "kept_your_edit" not in job["result"]
    assert _settings(out["job_id"])["keep_checked"] is True
    # The ticked line with no English has nothing to keep, so it is translated.
    assert _by_zh(did) == {"你好": ("Hello, checked", True), "谢谢": ("[TEST] 谢谢", False),
                           "再见": ("[TEST] 再见", False), "好的": ("[TEST] 好的", False)}


def test_without_keep_checked_a_forced_run_still_replaces_checked_lines(isolated_db):
    did = _seed_checked(KEEP_ROWS)
    out = svc.start_translate_run(did, engine_name="fake", force_retranslate=True)
    assert out["target_line_count"] == 4
    assert wait_for_job(out["job_id"])["result"]["translated_count"] == 4
    assert _by_zh(did)["你好"] == ("[TEST] 你好", False)


def test_keep_checked_with_only_checked_lines_is_refused_and_says_what_to_turn_off(isolated_db):
    did = _seed_checked([("你好", "Hi", True), ("谢谢", "Thanks", True)])
    with pytest.raises(UnsupportedOperationError, match="turn off Keep Checked lines"):
        svc.start_translate_run(did, engine_name="fake", force_retranslate=True, keep_checked=True)
    # Without force the message is the usual one: the toggle is not on screen.
    with pytest.raises(UnsupportedOperationError, match="already has an English translation"):
        svc.start_translate_run(did, engine_name="fake", keep_checked=True)


def test_keep_checked_applies_inside_a_chapter_range(isolated_db):
    did = _seed_checked([(zh, "old", zh in ("风很大。", "天亮了。")) for zh, _en in CHAPTERS])
    out = svc.start_translate_run(did, engine_name="fake", force_retranslate=True, keep_checked=True,
                                  chapter_from=2, chapter_to=2)
    assert out["target_line_count"] == 2
    assert wait_for_job(out["job_id"])["status"] == "done"
    after = _by_zh(did)
    assert {zh for zh, (en, _c) in after.items() if en != "old"} == {"第2章 继续", "雨停了。"}
    assert after["风很大。"] == ("old", True) and after["天亮了。"] == ("old", True)


@pytest.mark.parametrize("en", ["old", ""])
def test_a_line_ticked_while_a_keeping_run_works_is_kept(isolated_db, monkeypatch, en):
    from tests.fake_engine import FakeEngine
    did = _seed_checked([("你好", "old", False), ("谢谢", en, False)])
    real = FakeEngine.translate_batch

    def tick_then_translate(self, zh_lines, context):
        _tick(did, "谢谢")
        return real(self, zh_lines, context)
    monkeypatch.setattr(FakeEngine, "translate_batch", tick_then_translate)
    job = wait_for_job(svc.start_translate_run(did, engine_name="fake", force_retranslate=True,
                                               keep_checked=True)["job_id"])
    assert _by_zh(did) == {"你好": ("[TEST] 你好", False), "谢谢": (en, True)}
    [kept] = [r["id"] for r in db.load_lines(did) if r["zh"] == "谢谢"]
    assert job["result"]["kept_your_edit"] == [kept] and job["result"]["translated_count"] == 1


def _exact_term_title(rows=(("苏杉笑了", "Su Xian smiled", True), ("苏杉哭了", "Su Xian cried", False))):
    """A title whose exact glossary term every line's English gets wrong."""
    sid = db.create_series("S")
    db.upsert_glossary_term(sid, "苏杉", "Su Shan", notes="Su Xian", enforce_exact=True)
    return _seed_checked(rows, series_id=sid)


def _reply_with_the_wrong_name(monkeypatch, before=lambda: None):
    from tests.fake_engine import FakeEngine

    def reply(self, zh_lines, context):
        before()
        self.last_usage = {"input_tokens": 1, "output_tokens": 1}
        return ["Su Xian spoke" for _ in zh_lines]
    monkeypatch.setattr(FakeEngine, "translate_batch", reply)


@pytest.mark.parametrize("keep", [True, False])
def test_the_exact_term_pass_leaves_kept_lines_alone(isolated_db, monkeypatch, keep):
    did = _exact_term_title()
    _reply_with_the_wrong_name(monkeypatch)
    wait_for_job(svc.start_translate_run(did, engine_name="fake", force_retranslate=True,
                                         keep_checked=keep)["job_id"])
    after = _by_zh(did)
    assert after["苏杉哭了"] == ("Su Shan spoke", False)
    assert after["苏杉笑了"] == (("Su Xian smiled", True) if keep else ("Su Shan spoke", False))


RANGE_ROWS = [(zh, "Su Xian old", True) for zh in ("第1章 苏杉", "苏杉笑了", "第2章 苏杉", "苏杉哭了")]


@pytest.mark.parametrize("keep,chapters", [(False, (2, 2)), (True, (2, 2)), (False, (1, 2))])
def test_the_exact_term_pass_replaces_checked_lines_only_inside_the_chapter_range(
        isolated_db, monkeypatch, keep, chapters):
    """Replace was chosen for the range: a Checked line outside it keeps its English and tick."""
    # The last row is unchecked and sits in chapter 1, outside a chapter 2 run.
    did = _exact_term_title(RANGE_ROWS[:2] + [("苏杉走了", "Su Xian left", False)] + RANGE_ROWS[2:])
    _reply_with_the_wrong_name(monkeypatch)
    if keep:
        # A keeping run is refused when every line in the range is Checked.
        db.save_lines(did, [*db.load_line_objects(did), Line(idx=5, start=5, end=6, zh="苏杉来了")])
    run = svc.start_translate_run(did, engine_name="fake", force_retranslate=True, keep_checked=keep,
                                  chapter_from=chapters[0], chapter_to=chapters[1])
    assert wait_for_job(run["job_id"])["status"] == "done"
    after = _by_zh(did)
    kept, replaced = ("Su Xian old", True), ("Su Shan spoke", False)
    whole = chapters == (1, 2)
    assert after["第1章 苏杉"] == (replaced if whole else kept)
    assert after["苏杉笑了"] == (replaced if whole else kept)
    assert after["苏杉哭了"] == (kept if keep else replaced)
    # Unchecked English outside the range is still corrected.
    assert after["苏杉走了"] == (replaced if whole else ("Su Shan left", False))


def test_a_line_ticked_outside_the_range_while_it_runs_is_left_alone(isolated_db, monkeypatch):
    did = _exact_term_title([(zh, "Su Xian old", False) for zh, _en, _c in RANGE_ROWS])
    _reply_with_the_wrong_name(monkeypatch, before=lambda: _tick(did, "苏杉笑了"))
    run = svc.start_translate_run(did, engine_name="fake", force_retranslate=True,
                                  chapter_from=2, chapter_to=2)
    assert wait_for_job(run["job_id"])["status"] == "done"
    assert _by_zh(did)["苏杉笑了"] == ("Su Xian old", True)


NORMAL_ROWS = [("苏杉笑了", "Su Xian smiled", True), ("苏杉哭了", "Su Xian cried", False), ("苏杉走了", "", False)]


@pytest.mark.parametrize("asked", [False, True])
def test_a_normal_run_corrects_exact_terms_but_never_in_checked_lines(isolated_db, monkeypatch, asked):
    # A normal run never sends the checked line, whatever the (hidden) toggle says.
    did = _exact_term_title(NORMAL_ROWS)
    _reply_with_the_wrong_name(monkeypatch)
    job = wait_for_job(svc.start_translate_run(did, engine_name="fake", keep_checked=asked)["job_id"])
    assert job["status"] == "done"
    assert _by_zh(did) == {"苏杉笑了": ("Su Xian smiled", True), "苏杉哭了": ("Su Shan cried", False),
                           "苏杉走了": ("Su Shan spoke", False)}


def test_a_normal_run_leaves_a_line_checked_while_it_works(isolated_db, monkeypatch):
    did = _exact_term_title(NORMAL_ROWS)
    _reply_with_the_wrong_name(monkeypatch, before=lambda: _tick(did, "苏杉哭了"))
    assert wait_for_job(svc.start_translate_run(did, engine_name="fake")["job_id"])["status"] == "done"
    after = _by_zh(did)
    assert after["苏杉哭了"] == ("Su Xian cried", True)
    assert after["苏杉走了"] == ("Su Shan spoke", False)


def test_the_exact_term_pass_leaves_a_line_ticked_after_its_new_english_landed(isolated_db, monkeypatch):
    from translate import translation_finish
    did = _exact_term_title()
    _reply_with_the_wrong_name(monkeypatch)
    real = translation_finish.finish_translation_run

    def tick_first(*a, **k):
        # On its own thread, as a person's request is: the job's thread may not write the tick.
        person = threading.Thread(target=_tick, args=(did, "苏杉哭了"))
        person.start()
        person.join()
        return real(*a, **k)
    monkeypatch.setattr(translation_finish, "finish_translation_run", tick_first)
    job = wait_for_job(svc.start_translate_run(did, engine_name="fake", force_retranslate=True,
                                               keep_checked=True)["job_id"])
    assert job["status"] == "done"
    assert _by_zh(did)["苏杉哭了"] == ("Su Xian spoke", True)


def test_a_kept_line_is_still_context_for_the_lines_after_it(isolated_db, monkeypatch):
    from tests.fake_engine import FakeEngine
    did = _seed_checked([("你好", "Hello, checked", True), ("谢谢", "old", False)])
    seen = []
    real = FakeEngine.translate_batch

    def spy(self, zh_lines, context):
        seen.append((list(zh_lines), list(context.get("recent_context") or [])))
        return real(self, zh_lines, context)
    monkeypatch.setattr(FakeEngine, "translate_batch", spy)
    wait_for_job(svc.start_translate_run(did, engine_name="fake", force_retranslate=True,
                                         keep_checked=True)["job_id"])
    assert seen[0] == (["谢谢"], [("你好", "Hello, checked")])


def test_the_estimate_and_the_form_count_what_a_keeping_run_would_send(isolated_db):
    did = _seed_checked(KEEP_ROWS)
    everything = svc.estimate_translate_cost(did, "claude", force_retranslate=True)
    keeping = svc.estimate_translate_cost(did, "claude", force_retranslate=True, keep_checked=True)
    assert (everything["target_line_count"], keeping["target_line_count"]) == (4, 3)
    assert keeping["estimated_usd"] < everything["estimated_usd"]
    assert svc.estimate_translate_cost(did, "claude", keep_checked=True)["target_line_count"] == 2
    # A line with no source text is never sent, so it is not among the lines to replace or keep.
    lines = db.load_line_objects(did)
    db.save_lines(did, [*lines, Line(idx=4, start=4, end=5, zh="", en="[music]", reviewed=True)])
    config = svc.get_translate_config(did)
    assert (config["line_count"], config["translated_count"], config["checked_count"]) == (5, 2, 1)
