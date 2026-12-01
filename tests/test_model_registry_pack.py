"""The model list read from a signed content pack, and the shipped file when the pack is absent or bad."""

import hashlib
import json
import os
from pathlib import Path

import pytest

from lib import release_signature as rs
from services import content_pack_service as cps
from services import model_registry_service as svc
from services import update_service as us
from tools.build_content_pack import build_pack

PACK_DOC = {"updated": "2099-01-01",
            "models": [{"engine": "claude", "model": "pack-only-model", "status": "retired"}]}


@pytest.fixture
def env(isolated_db, tmp_path, monkeypatch):
    monkeypatch.setenv("BAIHE_DATA_DIR", str(tmp_path / "data"))
    seed = rs.parse_private_key(rs.generate()[0])
    key = rs.parse_public_key(rs.public_key_for(seed))
    monkeypatch.setattr(us, "_release_public_key", lambda: key)
    monkeypatch.setattr(cps, "_verified_memo", {})
    return {"tmp": tmp_path, "seed": seed}


def _install_pack(env, document, version=1):
    src = env["tmp"] / "model_registry.json"
    src.write_text(document if isinstance(document, str) else json.dumps(document), encoding="utf-8")
    zip_path, sig_path = cps._paths("current")
    os.makedirs(os.path.dirname(zip_path), exist_ok=True)
    build_pack(Path(zip_path), version, {svc.PACK_KIND: src})
    digest = hashlib.sha256(open(zip_path, "rb").read()).hexdigest()
    open(sig_path, "w").write(rs.format_signature(rs.sign(env["seed"], cps.zip_name(version), digest)))


def test_pack_registry_replaces_the_shipped_one(env):
    _install_pack(env, PACK_DOC)
    assert set(svc.load_registry()) == {("claude", "pack-only-model")}
    assert svc._registry_updated() == "2099-01-01"


def test_no_pack_uses_the_shipped_file(env):
    assert ("claude", "pack-only-model") not in svc.load_registry()
    assert len(svc.load_registry()) > 0


@pytest.mark.parametrize("document", [
    "not json", {"models": []}, {"models": [{"engine": "claude", "model": "x", "status": "bogus"}]},
    {"models": [{"engine": "claude", "model": "ok", "status": "retired"}, "junk"]},
    {"updated": 5, "models": [{"engine": "claude", "model": "ok", "status": "retired"}]}])
def test_unclean_pack_registry_is_not_used(env, document):
    _install_pack(env, document)
    assert ("claude", "pack-only-model") not in svc.load_registry()
    assert cps.read_file(svc.PACK_KIND) is None


def test_switch_off_uses_the_shipped_file(env):
    _install_pack(env, PACK_DOC)
    cps.set_enabled(False)
    assert ("claude", "pack-only-model") not in svc.load_registry()


def test_explicit_path_still_reads_that_file(env, tmp_path):
    _install_pack(env, PACK_DOC)
    other = tmp_path / "r.json"
    other.write_text(json.dumps({"models": [{"engine": "gemini", "model": "m", "status": "legacy"}]}))
    assert set(svc.load_registry(str(other))) == {("gemini", "m")}
