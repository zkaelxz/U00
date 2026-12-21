"""A tracked series' own Download-new-chapters choice against the global Auto-import switch."""

import db
from services import sources_tracking_service as tracking
from sources import store
from tests.test_sources_tracked_link_staleness import (  # noqa: F401  (env is a fixture)
    SERIES, _cycle_then_wait, _make, _raw_path, _row, _track, env,
)


def _linked(env):
    env["alpha"] = _make("alpha")
    did = db.create_drama(title_en="Novel", media_type="novel", content_mode="novel_narration")
    _track("alpha")
    tracking.set_tracked_drama("alpha", SERIES, did)
    return did


def test_series_choice_on_imports_while_the_global_switch_is_off(env):
    store.set_setting("auto_queue_new_chapters", False)
    did = _linked(env)
    rows = tracking.set_tracked_auto_import("alpha", SERIES, True)
    assert rows[0]["auto_import"] is True
    summary, _ = _cycle_then_wait(did)
    assert summary["queued"] == ["Series T"]
    assert env["alpha"].calls == ["c2", "c3"]


def test_series_choice_off_wins_over_the_global_switch(env):
    did = _linked(env)
    tracking.set_tracked_auto_import("alpha", SERIES, False)
    summary, _ = _cycle_then_wait(did)
    assert summary["queued"] == [] and summary["new"] == 2
    assert env["alpha"].calls == []


def test_a_series_with_no_choice_follows_the_global_switch(env):
    did = _linked(env)
    assert _row("alpha")["auto_import"] is None
    tracking.set_tracked_auto_import("alpha", SERIES, True)
    tracking.set_tracked_auto_import("alpha", SERIES, None)
    assert tracking.list_tracked()[0]["auto_import"] is None
    summary, _ = _cycle_then_wait(did)
    assert summary["queued"] == ["Series T"]


def test_untracked_series_is_a_404(env):
    import pytest
    from lib.errors import NotFoundError
    env["alpha"] = _make("alpha")
    with pytest.raises(NotFoundError):
        tracking.set_tracked_auto_import("alpha", "nope", True)


def test_only_the_owner_turns_on_auto_import_for_a_series_that_uses_the_pcs_sign_in(env):
    import pytest
    from lib.errors import ConflictError
    from tests.test_sources_tracked_link_staleness import _p, _user
    env["alpha"] = _make("alpha")
    member = _user("member@example.com")
    did = db.create_drama(title_en="Member's novel", media_type="novel", content_mode="novel_narration",
                          owner_user_id=member, is_private=1)
    _track("alpha", follower=member)
    tracking.set_tracked_drama("alpha", SERIES, did)   # linked at the PC: no account recorded
    for choice in (True, None):
        with pytest.raises(ConflictError):
            tracking.set_tracked_auto_import("alpha", SERIES, choice, principal=_p(member))
    assert tracking.set_tracked_auto_import("alpha", SERIES, False, principal=_p(member))[0]["auto_import"] is False
    assert tracking.set_tracked_auto_import("alpha", SERIES, True)[0]["auto_import"] is True
