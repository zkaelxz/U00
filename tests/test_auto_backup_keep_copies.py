"""The owner's "keep the newest N copies" limit on the automatic backup."""

import os

import pytest

import db
from lib.errors import ConflictError, InvalidInputError
from services import app_update_service as aus
from services import auto_backup_service as abs_
from tests.auto_backup_helpers import _at, _default_dir, _run_at


def _name(when):
    return f"baihe_snapshot-{when:%Y%m%d-%H%M%S}.zip"


def _five_copies(monkeypatch):
    db.create_drama(title_en="A")
    monkeypatch.setattr(abs_, "_prune", lambda folder, new_name: 0)
    for day in (2, 4, 6, 8, 10):
        _run_at(monkeypatch, _at(day))
    monkeypatch.undo()


def test_default_is_the_standard_rule(isolated_db):
    assert abs_.settings_overview()["keep_copies"] == 0


def test_save_is_refused_until_the_list_is_confirmed(isolated_db, monkeypatch):
    _five_copies(monkeypatch)
    with pytest.raises(ConflictError) as err:
        abs_.set_settings(keep_copies=2)
    assert err.value.details["reason"] == "confirm_delete"
    assert abs_.get_settings()["keep_copies"] == 0
    assert len(os.listdir(_default_dir())) == 5      # nothing deleted by saving


def test_preview_counts_the_copy_the_next_run_adds(isolated_db, monkeypatch):
    _five_copies(monkeypatch)
    doomed = abs_.keep_preview(2)["would_delete"]
    assert [d["name"] for d in doomed] == [_name(_at(d)) for d in (8, 6, 4, 2)]


def test_next_backup_keeps_only_the_newest_n(isolated_db, monkeypatch):
    _five_copies(monkeypatch)
    abs_.set_settings(keep_copies=2, confirm_delete=True)
    _run_at(monkeypatch, _at(12))
    assert sorted(os.listdir(_default_dir())) == [_name(_at(10)), _name(_at(12))]


def test_copy_from_before_an_update_is_not_deleted(isolated_db, monkeypatch):
    _five_copies(monkeypatch)
    db.set_app_setting(aus.BEFORE_UPDATE_KEY, {"backup_name": _name(_at(4))})
    abs_.set_settings(keep_copies=2, confirm_delete=True)
    _run_at(monkeypatch, _at(12))
    assert sorted(os.listdir(_default_dir())) == [_name(_at(4)), _name(_at(10)), _name(_at(12))]


def test_unmanaged_copy_is_never_deleted(isolated_db, monkeypatch):
    _five_copies(monkeypatch)
    hand = os.path.join(_default_dir(), "my-own-copy.zip")
    open(hand, "wb").write(b"x")
    abs_.set_settings(keep_copies=2, confirm_delete=True)
    _run_at(monkeypatch, _at(12))
    assert os.path.exists(hand)


def test_bad_limits_are_refused(isolated_db):
    for bad in (1, 31, -1, True):
        with pytest.raises(InvalidInputError):
            abs_.set_settings(keep_copies=bad)
    abs_.set_settings(keep_copies=3)
    assert abs_.settings_overview()["keep_copies"] == 3
    abs_.set_settings(keep_copies=0)
    assert abs_.settings_overview()["keep_copies"] == 0
