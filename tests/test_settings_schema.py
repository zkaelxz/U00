"""The declared settings schema (lib/settings_schema.py) against the code that
reads and writes settings today.

TestEveryKeyIsDeclared is the coverage guard: it stays while some module can
still read or write `app_settings` without going through `settings_service.get`;
retire it when no module outside settings_service, db and lib touches the table
for a declared key.
"""
import json
import math
import os
import re
import subprocess

import pytest

from lib import settings_schema as schema
from services import settings_service
from lib.errors import InvalidInputError

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Stored under a key that is not a user-facing setting, so it has no row.
STATE_KEYS = {
    "auto_backup.state": "run bookkeeping for auto_backup_service, rewritten on every run",
    "auto_backup.identity": "library identity, copied across a restore by library_restore_service",
    "auto_backup.same_drive_note_dismissed": "the owner closed the one-time note that backups share the library's drive (auto_backup_settings.py)",
    "jellyfin": "Jellyfin card document; its API key is in .env (BAIHE_JELLYFIN_API_KEY)",
    "job_queue": "the Jobs page queue document (services/queue_service.py), edited on that page",
    "nightly_check": "the nightly self-check's last night and failed-night counts (services/queue_night.py)",
    "pc_profile_pin": "salted hash of the PC window profile PIN, set on the PC-profiles card (services/pc_profile_service.py), never shown",
    "pc_profile_pin.blocked_until": "wall-clock end of the PC window PIN pause, so a restart does not reset it (services/pc_profile_service.py)",
    "quick_video.profile_id": "the profile Quick video translate uses, chosen in Settings (services/quick_video_service.py)",
    "quick_video.runs": "recent Quick video translate runs and the watch-once titles to remove (services/quick_video_service.py)",
    "pending_install.last_check": "what was installed after the last install restart, shown once as the Check install line (services/pending_install_service.py), never shown elsewhere",
    "pending_install.notice_owed": "the queued install whose \"back up\" notice is still owed after a restart (services/pending_install_service.py), never shown",
    "pending_install.last_downtime_seconds": "how long the last install restart took, to estimate the next one (services/pending_install_service.py), never shown",
    "pending_install.dismissed_restart_at": "the time of the package-restart result the owner dismissed, so it stays closed (services/pending_install_service.py), never shown",
    "backfills.per_line_confidence": "marker that the one-time line-score rescoring has run (services/confidence_backfill_service.py), never shown",
    "migrations.local_ollama_models_cleared": "marker that the one-time clearing of saved local Ollama models has run (services/local_model_cleanup_service.py), never shown",
    "app_update.before": "the library's tables and newest backup when the last app update started (app_update_service), rewritten by each update",
    "logs.weekly_copy_folder": "the folder the weekly scrubbed log copy is written to; empty = off (log_copy_service)",
    "logs.weekly_copy_tried": "epoch seconds of the last weekly log copy attempt, so a failing folder is retried hourly (log_copy_service)",
    "logs.weekly_copy_last": "epoch seconds of the last weekly log copy (log_copy_service)",
    "models.preferred_fetched_version": "app version after which every preferred default model was on disk, so the overnight fetch runs once per update (model_download_service)",
    "models.preferred_tried_on": "local date of the last overnight default-model fetch try, so a failed one waits for the next night (model_download_service)",
    "update.app_first_verified": "version, name, SHA-256 and first-verified time of the app update download, so a restart doesn't restart its day's wait (app_update_service)",
    "update.installer_first_verified": "the same for the full installer download (update_service)",
    "update.last_check_failed": "whether the last update check failed, so the next app start checks again (update_service)",
    "source_update.pending": "the update-and-restart in flight (source_update_service), cleared by the next boot",
    "source_update.last_result": "the last update-and-restart's outcome sentence, rewritten on every update",
    "resource_alert_state": "which resource alerts are active and when each last notified (services/resource_monitor_service.py), rewritten as they change",
    "benchmark_sweep": "the Benchmark Lab's latest settings sweep and its decision, written by benchmark_sweep_service",
    "benchmark_translate_sweep": "the Benchmark Lab's latest translation settings sweep and its decision, written by benchmark_translate_sweep_service",
}

# Keys built at run time, matched by (file, argument as written) so a new
# dynamic key in another file has to be added here with its reason.
DYNAMIC_KEYS = {
    ("services/account_prefs_service.py", "KEY.format(user_id)"):
        "account_prefs.<account id>: that account's own saved preferences (theme)",
    ("services/quick_video_service.py", "_own_key(user_id)"):
        "quick_video.profile_id.<account id>: that account's own choice, falling back to the PC's",
    ("services/quick_video_service.py", "_own_key(user_id) if user_id else PROFILE_KEY"):
        "the PC's quick_video.profile_id, or the account's own",
    ("services/benchmark_sweep_core.py", "self.key"):
        "a sweep's record; its callers' keys are checked by test_sweep_record_keys_are_declared",
    ("services/update_service.py", "key"):
        "_forget_stale_first_verified: update.installer_first_verified or update.app_first_verified",
    ("jobs/job_settings.py", "key"):
        "the _setting helper's own read; its callers are checked by test_background_jobs_setting_calls_are_declared",
    ("services/settings_service.py", "settings_schema.BY_KEY[key].store_key"):
        "the schema writer: the store_key of a declared, validated row",
    ("services/settings_service.py", "setting.store_key"):
        "is_saved: the store_key of a declared row",
    ("stored_settings.py", "setting.store_key"):
        "the schema reader: the store_key of a declared row",
    ("services/settings_service.py", "ENGINE_TEST_GENERATION_PREFIX + engine"):
        "engine_test_gen.<engine>: one counter per engine, created on first key write",
    ("services/settings_service.py", "ENGINE_TEST_PREFIX + engine"):
        "engine_test.<engine>: last Test result per engine",
    ("services/engine_routing_service.py", "ENGINE_TEST_PREFIX + engine"):
        "engine_test.<engine>: last Test result per engine",
    ("services/engine_routing_service.py", "_STORE_PREFIX + capability"):
        "capability.<name>: one engine choice per routing capability in its table",
    ("jobs/user_caps.py", "JOBS_PER_DAY_KEY.format(user_id)"):
        "member_jobs_per_day.<account id>: that member's own daily job limit, set by an admin in People & access",
    ("jobs/user_caps.py", "JOBS_TODAY_KEY.format(user_id)"):
        "member_jobs_today.<account id>: the day's started-job count behind that limit",
    ("services/language_pack_service.py", "_TITLE_KEY.format(drama_id)"):
        "title-scoped: the language pack chosen for one title",
    ("services/language_pack_service.py", "_DEFAULT_KEY.format(language)"):
        "per language: the default language pack",
    ("services/vdb_names_service.py", "_TITLE_KEY.format(drama_id)"):
        "title-scoped: whether one title uses the downloaded VTuber names",
    ("services/line_tools_service.py", "_shorten_pass_key(drama_id)"):
        "title-scoped: the auto-shorten pass for one drama",
    ("services/glossary_name_report_service.py", "_marks_setting(principal)"):
        "glossary.name_marks.<person>: one person's right/wrong/skip marks on the name check",
    ("services/assistant_settings_service.py", "_SETTINGS_PREFIX + key"):
        "assistant.<name>: names are checked against the schema below",
    ("services/model_registry_service.py", "setting_key"):
        "argument; callers pass the model_overrides.* constants, declared in the schema",
    ("engine_backends/engine_registry.py", "setting_key"):
        "argument; callers pass the model_overrides.* constants, declared in the schema",
    ("services/model_reeval_service.py", "key"):
        "argument; callers pass the model_reeval_* constants, declared in the schema",
}


def _tracked(*patterns, root=ROOT):
    # --others so a new file passes or fails the same before and after `git add`.
    out = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard", *patterns],
                         cwd=root, capture_output=True, text=True, check=True).stdout.split()
    return sorted(set(out))


def _read(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
        return fh.read()


def _first_argument(text, open_paren):
    depth, i = 0, open_paren
    while i < len(text):
        c = text[i]
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
            if depth == 0:
                break
        elif c == "," and depth == 1:
            break
        i += 1
    return " ".join(text[open_paren + 1:i].split())


def _module_files():
    # A package's __init__.py is imported under the package name (db/__init__.py is `db`).
    def name(p):
        stem = os.path.splitext(os.path.basename(p))[0]
        return os.path.basename(os.path.dirname(p)) if stem == "__init__" else stem
    return {name(p): p for p in _tracked("*.py") if not p.startswith("tests/")}


def _resolve_constant(rel, name, modules, seen=()):
    """The string literal a module-level `NAME = ...` ends up as, or None."""
    if (rel, name) in seen:
        return None
    text = _read(rel)
    match = re.search(rf"^{re.escape(name)}\s*=\s*(.+)$", text, re.M)
    if not match:
        # Imported from the module that owns it (a split-out constant).
        for imp in re.finditer(r"^from ([\w.]+) import (\([^)]*\)|.+)$", text, re.M):
            if name in re.findall(r"\w+", imp.group(2)):
                owner = imp.group(1).replace(".", "/") + ".py"
                if os.path.exists(os.path.join(ROOT, owner)):
                    return _resolve_constant(owner, name, modules, seen + ((rel, name),))
        return None
    return _resolve_expression(rel, match.group(1).strip(), modules, seen + ((rel, name),))


def _resolve_expression(rel, expr, modules, seen=()):
    literal = re.fullmatch(r'"([^"]*)"', expr)
    if literal:
        return literal.group(1)
    if re.fullmatch(r"[A-Za-z_]\w*", expr):
        return _resolve_constant(rel, expr, modules, seen)
    dotted = re.fullmatch(r"([A-Za-z_]\w*)\.([A-Za-z_]\w*)", expr)
    if dotted and dotted.group(1) in modules:
        found = _resolve_constant(modules[dotted.group(1)], dotted.group(2), modules, seen)
        if found is not None:
            return found
        # A front door such as db re-exports the name from elsewhere.
        for rel_other in modules.values():
            found = _resolve_constant(rel_other, dotted.group(2), modules, seen)
            if found is not None:
                return found
    return None


# The db package files that define the accessors or read a key from inside
# the db layer; they are skipped, as db/__init__.py was before they moved out.
_DB_LAYER = ("db/__init__.py", "db/app_settings.py", "db/usage.py")


def _store_keys():
    return {s.store_key for s in schema.SETTINGS if s.store == "db"}


def _app_setting_calls():
    modules = _module_files()
    calls = []
    for rel in _tracked("*.py"):
        if rel.startswith("tests/") or rel in _DB_LAYER:
            continue
        text = _read(rel)
        for m in re.finditer(r"\b(?:get|set)_app_setting\(", text):
            calls.append((rel, _first_argument(text, m.end() - 1), modules))
    return calls


class TestEveryKeyIsDeclared:
    def test_every_app_settings_key_has_a_row_or_a_reason(self):
        known = _store_keys() | set(STATE_KEYS)
        used_dynamic = set()
        undeclared = []
        for rel, expr, modules in _app_setting_calls():
            if (rel, expr) in DYNAMIC_KEYS:
                used_dynamic.add((rel, expr))
                continue
            key = _resolve_expression(rel, expr, modules)
            if key is None or key not in known:
                undeclared.append(f"{rel}: {expr} -> {key}")
        assert undeclared == [], (
            "declare the key in lib/settings_schema.py (or give it a reason in this "
            f"test's STATE_KEYS / DYNAMIC_KEYS): {undeclared}")
        assert set(DYNAMIC_KEYS) == used_dynamic, "a DYNAMIC_KEYS entry no longer matches a call"

    def test_sweep_record_keys_are_declared(self):
        # The DYNAMIC_KEYS exemption for benchmark_sweep_core covers only SweepRecord's own
        # reads and writes, so every record it is given must still name a declared literal key.
        keys = []
        for rel in _tracked("*.py"):
            if rel.startswith("tests/"):
                continue
            text = _read(rel)
            keys += [_first_argument(text, m.end() - 1) for m in re.finditer(r"\bSweepRecord\(", text)]
        assert keys, "no SweepRecord( callers found; the guard is stale"
        assert [k for k in keys if not k.startswith('"') or k.strip('"') not in STATE_KEYS] == []

    def test_background_jobs_setting_calls_are_declared(self):
        # The DYNAMIC_KEYS exemption for jobs/job_settings.py covers only the _setting
        # helper's body, so every caller must still pass a declared literal key.
        text = _read("jobs/job_settings.py")
        keys = [_first_argument(text, m.end() - 1) for m in re.finditer(r"\b_setting\(", text)]
        calls = [k for k in keys if k != "key"]
        assert calls, "no _setting( callers found; the guard is stale"
        known = _store_keys()
        assert [k for k in calls if k.strip('"') not in known or not k.startswith('"')] == []

    def test_state_keys_are_not_also_rows(self):
        assert not set(STATE_KEYS) & _store_keys()

    def test_preference_and_writable_keys_are_rows(self):
        pref_rows = {s.key for s in schema.SETTINGS if s.store_key.startswith("pref.")}
        assert set(settings_service.get_preferences()) == pref_rows
        for name in settings_service._WRITABLE_SETTINGS:
            assert name in schema.BY_KEY, name
        for name in settings_service._DB_TOGGLES:
            assert name in schema.BY_KEY, name

    def test_get_callers_name_db_rows(self):
        names = {s.key for s in schema.SETTINGS if s.store == "db"}
        literals = set()
        for rel in _tracked("*.py"):
            if rel.startswith("tests/"):
                continue
            literals |= set(re.findall(r'\b(?:settings_service\.get|stored_settings\.read)\("([a-z_.]+)"\)', _read(rel)))
        assert literals and literals <= names, literals - names

    @pytest.mark.parametrize("rel,prefix", [
        ("services/assistant_settings_service.py", "assistant."),
    ])
    def test_assistant_keys_are_rows(self, rel, prefix):
        names = set(re.findall(r'\b_get\("([a-z_]+)"', _read(rel)))
        assert names, "the pattern should find the assistant reads"
        assert {prefix + n for n in names} <= _store_keys()

    def test_env_rows_name_the_first_env_variable(self):
        env_rows = [s for s in schema.SETTINGS if s.store == "env"]
        assert {s.key for s in env_rows} == set(settings_service.ENV_NAMES) - {"monthly_cap_usd"}
        for s in env_rows:
            assert s.secret and s.store_key == settings_service.ENV_NAMES[s.key][0]
        assert not any(s.secret for s in schema.SETTINGS if s.store == "db")

    def test_rows_are_well_formed(self):
        assert len({s.key for s in schema.SETTINGS}) == len(schema.SETTINGS)
        assert len({s.store_key for s in schema.SETTINGS}) == len(schema.SETTINGS)
        for s in schema.SETTINGS:
            assert s.type in schema.TYPES and s.scope in schema.SCOPES
            assert s.write in schema.WRITERS
            assert (s.type == "choice") == (s.choices is not None), s.key
            assert s.choices is None or s.choices in settings_service._SCHEMA_CHOICES, s.key
            assert s.dev_only == (s.scope == "developer"), s.key


PROBES = [None, True, False, 0, 1, -1, 1.5, 2.25, 7.26, 99, 100, 500, 20480, 1_048_577, 1e9,
          float("nan"), float("inf"), "", " ", "x", "5", "auto", "claude", " claude", "en-US",
          "fr-FR", "ollama", "paddle", "tesseract", "firefox", "netscape", "a\x00b", "line\nbreak",
          "tab\t", "x" * 1025, "x" * 2001, {}, [], {"a": 1}]


class TestWritesAndReadsAgree:
    """One definition of valid: a write is refused exactly when a stored row of
    the same value would read as the default."""

    def test_constants_match(self):
        import memory_headroom
        from jobs import job_settings
        assert schema._KEEP_FREE_GB_MAX == memory_headroom.MAX_KEEP_FREE_GB
        assert schema.BY_KEY["gpu_max_parallel"].max == job_settings.GPU_MAX_PARALLEL_LIMIT

    @pytest.mark.parametrize("name", sorted(
        s.key for s in schema.SETTINGS if s.store_key.startswith("pref.")))
    def test_validate_accepts_what_coerce_keeps(self, name):
        row = schema.BY_KEY[name]
        choices = (settings_service._SCHEMA_CHOICES[row.choices]() if row.choices else None)
        for probe in PROBES:
            try:
                written = schema.validate(name, probe, choices)
            except ValueError:
                continue
            assert schema.coerce(name, written, choices) == written, (name, probe)
            if probe is not None and schema.coerce(name, probe, choices) != row.default:
                assert written == schema.coerce(name, probe, choices), (name, probe)

    def test_write_refusals_never_echo_the_value(self, isolated_db):
        for name, bad in (("default_engine", "sk-secret"), ("tesseract_cmd", "a\x00sk-secret"),
                          ("max_upload_mb", "sk-secret"), ("monthly_cap_usd", -1)):
            with pytest.raises(InvalidInputError) as caught:
                settings_service.set_settings({name: bad})
            assert "sk-secret" not in str(caught.value)


def _float_probe(row):
    """A float inside the row's range that is not its default and survives the row's
    rounding. 2.5 where that fits (most rows); the threshold-style rows, whose range
    excludes it, get the middle of their range."""
    middle = round((row.min + row.max) / 2, 2) if row.max is not None else None
    for candidate in (2.5, middle):
        if (candidate is not None and (row.min is None or candidate >= row.min)
                and (row.max is None or candidate <= row.max) and candidate != row.default
                and (row.digits is None or round(candidate, row.digits) == candidate)):
            return candidate
    return round(row.min + (row.max - row.min) / 4, 1)


def _valid_and_bad(row):
    """A stored value that is valid and different from the default, what it
    reads as, and a stored value that must read as the default."""
    if row.type == "bool":
        return (not row.default), (not row.default), "yes"
    if row.type in ("int", "float"):
        valid = row.max if row.clamp else (row.min if row.type == "int" else _float_probe(row))
        return valid, valid, "lots"
    if row.type in ("text", "path"):
        return "value", "value", 123
    if row.type == "choice":
        options = settings_service._SCHEMA_CHOICES[row.choices]()
        pick = next(o for o in options if o != row.default)
        return pick, pick, "not-a-choice"
    return {"a": 1}, {"a": 1}, "not json{"


DB_ROWS = [s for s in schema.SETTINGS if s.store == "db"]


@pytest.mark.parametrize("row", DB_ROWS, ids=[s.key for s in DB_ROWS])
def test_reader_defaults_round_trips_and_survives_bad_rows(isolated_db, row):
    import db
    assert settings_service.get(row.key) == row.default
    valid, expected, bad = _valid_and_bad(row)
    db.set_app_setting(row.store_key, valid)
    assert settings_service.get(row.key) == expected
    db.set_app_setting(row.store_key, bad)
    assert settings_service.get(row.key) == row.default
    db.set_app_setting(row.store_key, None)
    assert settings_service.get(row.key) == row.default


def test_saved_preference_reads_back_through_get(isolated_db):
    settings_service.set_settings({"default_locale": "en-GB", "keep_free_ram_gb": 2.26,
                                   "scene_aware_batches": False, "cookies_browser": None})
    assert settings_service.get("default_locale") == "en-GB"
    assert settings_service.get("keep_free_ram_gb") == 2.3
    assert settings_service.get("scene_aware_batches") is False
    assert settings_service.get("cookies_browser") is None


def test_legacy_toggles_read_back_under_their_old_names(isolated_db):
    settings_service.set_settings({"bulk_auto_resume": True, "use_gpu": True})
    assert settings_service.get("bulk_auto_resume") is True
    assert settings_service.get("use_gpu") is True


def test_json_document_stored_as_text_is_decoded(isolated_db):
    import db
    db.set_app_setting("model_reeval_settings", json.dumps({"interval_days": 7}))
    assert settings_service.get("model_reeval_settings") == {"interval_days": 7}


def test_clamped_rows_pull_into_range(isolated_db):
    import db
    db.set_app_setting("gpu_max_parallel", 99)
    db.set_app_setting("qwen_asr_batch_size", "0")
    assert settings_service.get("gpu_max_parallel") == 4
    assert settings_service.get("qwen_asr_batch_size") == 1


def test_returned_default_cannot_edit_the_declaration(isolated_db):
    settings_service.get("notify_categories")["jobs"] = False
    assert settings_service.get("notify_categories") == {}


def test_secret_rows_are_not_readable_through_get(isolated_db):
    with pytest.raises(ValueError):
        settings_service.get("claude")


def test_unknown_key_is_an_error(isolated_db):
    with pytest.raises(KeyError):
        settings_service.get("no_such_setting")


def test_nan_is_never_a_stored_number():
    assert schema.coerce("monthly_cap_usd", math.nan) is None


def test_choice_empty_string_is_kept_only_when_listed():
    key = "default_engine"
    default = schema.default_of(schema.BY_KEY[key])
    assert schema.coerce(key, "", ("", "claude")) == ""
    assert schema.coerce(key, "", ("claude",)) == default
    assert schema.coerce(key, "", None) == default


# Root modules sit below services and may not import them, so each reads its
# own rows with db.get_app_setting and lib.settings_schema.coerce.
ROOT_READERS = {
    "jobs/job_settings.py": "gpu_limit_enabled, gpu_max_parallel and notify_on_completion gate "
                          "job scheduling, below the service layer",
    "engine_backends/engine_registry.py": "ollama_cloud_default decides which model a default resolves to, "
                                          "below the service layer",
}


# Modules that still read a declared key with db.get_app_setting. Each one
# parses its own stored document or is imported by settings_service (so cannot
# call it back at import time); a read moves to settings_service.get when its
# module is next changed. The list may only shrink: a new module is refused.
OTHER_READERS = {
    "engine_backends/pricing.py": "below services: cannot import settings_service",
    "services/asr_options_service.py": "settings_service imports it for the voice detector choices",
    "services/auto_backup_settings.py": "normalises its own settings document",
    "services/extension_service.py": "normalises the extension engine document",
    "services/metadata_research_service.py": "reads its budget document",
    "services/model_registry_service.py": "reads its cached provider check and extension engine",
    "services/notification_service.py": "normalises the category document",
    "services/ownership_service.py": "household share default, read on the ownership hot path",
    "services/remote_health_service.py": "reads its own health document",
    "services/sources_save_service.py": "reads the comic save folder document",
    "services/transcribe_speed_service.py": "reads the transcription speed document",
    "services/update_service.py": "update check switch and timestamp",
    "services/web_search_service.py": "normalises the web search document",
}


def test_declared_keys_are_read_through_one_reader():
    modules = _module_files()
    store_keys = _store_keys()
    stray, seen_other = [], set()
    for rel in _tracked("*.py"):
        if rel.startswith(("tests/", "lib/")) or rel in (*_DB_LAYER, "services/settings_service.py"):
            continue
        text = _read(rel)
        assert "get_preference(" not in text, rel
        for m in re.finditer(r"\bget_app_setting\(", text):
            expr = _first_argument(text, m.end() - 1)
            if _resolve_expression(rel, expr, modules) not in store_keys:
                continue
            if rel in OTHER_READERS:
                seen_other.add(rel)
            elif rel not in ROOT_READERS:
                stray.append(f"{rel}: {expr}")
    assert stray == [], ("read a declared key with settings_service.get (or, below the "
                         f"service layer, add the module to ROOT_READERS with a reason): {stray}")
    assert seen_other == set(OTHER_READERS), "drop a migrated module from OTHER_READERS"
    for rel in ROOT_READERS:
        assert "settings_schema.coerce(" in _read(rel), f"{rel} should coerce through the schema"


def test_reply_guard_setting_defaults_to_auto_and_maps_to_the_pipeline_argument(isolated_db):
    assert settings_service.get("translate_reply_guard") == "auto"
    assert settings_service.reply_guard_override() is None
    for mode, expected in (("on", True), ("off", False), ("auto", None)):
        settings_service.set_settings({"translate_reply_guard": mode})
        assert settings_service.reply_guard_override() is expected
        assert settings_service.run_options()["check_replies"] is expected
    with pytest.raises(InvalidInputError):
        settings_service.set_settings({"translate_reply_guard": "sometimes"})


def test_tracked_sees_untracked_files(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "new_module.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "ignored.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / ".gitignore").write_text("ignored.py\n", encoding="utf-8")
    assert _tracked("*.py", root=tmp_path) == ["new_module.py"]


def test_reasoning_settings_default_per_engine_and_name_the_engine(isolated_db):
    assert settings_service.reasoning_override("claude") is None
    assert settings_service.reasoning_override("openai") == "less"
    settings_service.set_settings({"claude_reasoning": "less"})
    assert settings_service.reasoning_override("claude") == "less"
    assert settings_service.reasoning_override("deepseek") is None
    settings_service.set_settings({"openai_reasoning": "default"})
    assert settings_service.reasoning_override("openai") is None
    with pytest.raises(InvalidInputError):
        settings_service.set_settings({"openai_reasoning": "none"})
