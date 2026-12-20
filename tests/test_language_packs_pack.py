"""Name and address packs read from a signed content pack over the shipped ones."""

import hashlib
import json
import os
from pathlib import Path

import pytest

from glossary import language_packs
from lib import release_signature as rs
from services import content_pack_service as cps
from services import language_pack_service as svc
from services import update_service as us
from tools.build_content_pack import build_pack


def _pack(pack_id, source="先輩", en="senpai"):
    return {"id": pack_id, "version": 1, "language": "ja", "title": "T", "description": "D",
            "entries": [{"source": source, "en": en}]}


@pytest.fixture
def env(isolated_db, tmp_path, monkeypatch):
    monkeypatch.setenv("BAIHE_DATA_DIR", str(tmp_path / "data"))
    seed = rs.parse_private_key(rs.generate()[0])
    key = rs.parse_public_key(rs.public_key_for(seed))
    monkeypatch.setattr(us, "_release_public_key", lambda: key)
    monkeypatch.setattr(cps, "_verified_memo", {})
    monkeypatch.setattr(language_packs, "_cache", None)
    monkeypatch.setattr(language_packs, "_cache_ident", None)
    return {"tmp": tmp_path, "seed": seed}


def _install_pack(env, document, version=1):
    src = env["tmp"] / "language_packs.json"
    src.write_text(document if isinstance(document, str) else json.dumps(document), encoding="utf-8")
    zip_path, sig_path = cps._paths("current")
    os.makedirs(os.path.dirname(zip_path), exist_ok=True)
    build_pack(Path(zip_path), version, {svc.PACK_KIND: src})
    digest = hashlib.sha256(open(zip_path, "rb").read()).hexdigest()
    open(sig_path, "w").write(rs.format_signature(rs.sign(env["seed"], cps.zip_name(version), digest)))


def _shipped_id():
    return sorted(language_packs.all_packs())[0]


def test_pack_overlays_shipped_packs_by_name(env):
    shipped = _shipped_id()
    before = len(language_packs.all_packs())
    _install_pack(env, {shipped: _pack(shipped), "pack-only": _pack("pack-only")})
    packs = language_packs.all_packs()
    assert [e["en"] for e in packs[shipped]["entries"]] == ["senpai"]
    assert "pack-only" in packs and len(packs) == before + 1


@pytest.mark.parametrize("bad", [{"x": {"id": "x"}}, {"other-name": _pack("x")}])
def test_bad_entry_refuses_the_whole_file(env, bad):
    _install_pack(env, {**bad, "good": _pack("good")})
    assert "good" not in language_packs.all_packs()
    assert cps.read_file(svc.PACK_KIND) is None


@pytest.mark.parametrize("document", ["not json", {}, [1]])
def test_unusable_file_is_refused(env, document):
    _install_pack(env, document)
    assert cps.read_file(svc.PACK_KIND) is None


def test_oversize_file_is_refused(env):
    def big(name):
        pack = _pack(name)
        pack["entries"] = [{"source": f"s{i}", "en": "x" * 150} for i in range(10000)]
        return pack
    doc = json.dumps({"big": big("big"), "big-2": big("big-2")})
    assert len(doc) > svc.MAX_PACK_BYTES
    _install_pack(env, doc)
    assert "big" not in language_packs.all_packs()


def test_no_pack_uses_the_shipped_packs(env):
    assert language_packs.all_packs()
    assert "pack-only" not in language_packs.all_packs()


def test_switch_off_uses_the_shipped_packs(env):
    shipped = _shipped_id()
    original = language_packs.all_packs()[shipped]
    _install_pack(env, {shipped: _pack(shipped, en="from-pack")})
    assert language_packs.all_packs()[shipped]["entries"][0]["en"] == "from-pack"
    cps.set_enabled(False)
    assert language_packs.all_packs()[shipped] == original


def test_cache_refreshes_when_the_pack_changes(env):
    _install_pack(env, {"p": _pack("p", en="one")}, version=1)
    assert language_packs.all_packs()["p"]["entries"][0]["en"] == "one"
    _install_pack(env, {"p": _pack("p", en="two")}, version=2)
    assert language_packs.all_packs()["p"]["entries"][0]["en"] == "two"
