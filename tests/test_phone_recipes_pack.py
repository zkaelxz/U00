"""Phone recipes arriving in a signed content pack: taken up on install, never over an owner's script."""

import hashlib
import json
import os
from pathlib import Path

import pytest

from lib import release_signature as rs
from services import content_pack_service as cps
from services import phone_recipes_service as svc
from services import update_service as us
from sources import phone_recipes as store
from tools.build_content_pack import build_pack

BODY = "(function(){return 1})()"


@pytest.fixture
def env(isolated_db, tmp_path, monkeypatch):
    monkeypatch.setenv("BAIHE_DATA_DIR", str(tmp_path / "data"))
    seed = rs.parse_private_key(rs.generate()[0])
    key = rs.parse_public_key(rs.public_key_for(seed))
    monkeypatch.setattr(us, "_release_public_key", lambda: key)
    monkeypatch.setattr(cps, "_verified_memo", {})
    return {"tmp": tmp_path, "seed": seed}


def _install(env, document, version=1):
    src = env["tmp"] / "recipes.json"
    src.write_text(document if isinstance(document, str) else json.dumps(document), encoding="utf-8")
    zip_path, sig_path = cps._paths("current")
    os.makedirs(os.path.dirname(zip_path), exist_ok=True)
    build_pack(Path(zip_path), version, {svc.KIND: src})
    digest = hashlib.sha256(open(zip_path, "rb").read()).hexdigest()
    open(sig_path, "w").write(rs.format_signature(rs.sign(env["seed"], cps.zip_name(version), digest)))
    cps._apply_installed()


def test_pack_recipe_is_stored_with_a_matching_hash(env):
    _install(env, {"series_page": {"version": 3, "body": BODY}})
    [row] = svc.list_recipes()
    assert row["name"] == "series_page" and row["version"] == 3 and row["sha256"] == store.sha256_of(BODY)


def test_pack_never_overwrites_an_owner_script(env):
    svc.put_admin("series_page", "mine")
    _install(env, {"series_page": {"version": 9, "body": BODY}})
    assert [r["body"] for r in svc.list_recipes()] == ["mine"]


def test_switch_off_hides_pack_rows(env):
    _install(env, {"series_page": {"version": 1, "body": BODY}})
    cps.set_enabled(False)
    assert svc.list_recipes() == []


@pytest.mark.parametrize("document", [
    "not json", [], {}, {"other": {"version": 1, "body": BODY}},
    {"series_page": {"version": 0, "body": BODY}}, {"series_page": {"version": True, "body": BODY}},
    {"series_page": {"version": 1, "body": ""}}, {"series_page": {"version": 1, "body": BODY, "x": 1}},
    {"series_page": {"version": 1, "body": "x" * (store.MAX_BODY_BYTES + 1)}}])
def test_unclean_pack_recipes_are_not_used(env, document):
    _install(env, document)
    assert cps.read_file(svc.KIND) is None and svc.list_recipes() == []


def test_one_bad_kind_apply_does_not_stop_the_install(env, monkeypatch):
    def boom(data):
        raise RuntimeError("x")
    monkeypatch.setitem(cps._KINDS, svc.KIND, cps.Kind(1000, lambda d: True, boom))
    _install(env, {"series_page": {"version": 1, "body": BODY}})
