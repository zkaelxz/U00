"""The web app as a content pack file: when a bundle replaces the shipped screens, and when it must not."""

import hashlib
import io
import os
import zipfile
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.static_frontend import install_frontend
from lib import release_signature as rs
from services import content_pack_service as cps
from services import update_service as us
from services import web_bundle_service as wb
from tools.build_content_pack import build_pack

STAMP = "a" * 64
SHIPPED_INDEX = '<html><script src="/assets/old-1.js"></script>shipped</html>'
BUNDLE_INDEX = '<html><script src="/assets/new-2.js"></script>bundled</html>'


def _bundle_bytes(files: dict, stamp=STAMP, index=BUNDLE_INDEX) -> bytes:
    members = {"index.html": index, "assets/new-2.js": "new js", **files}
    if stamp is not None:
        members[wb.STAMP_NAME] = stamp + "\n"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in members.items():
            if data is not None:
                zf.writestr(name, data)
    return buf.getvalue()


@pytest.fixture
def env(isolated_db, tmp_path, monkeypatch):
    monkeypatch.setenv("BAIHE_DATA_DIR", str(tmp_path / "data"))
    seed = rs.parse_private_key(rs.generate()[0])
    key = rs.parse_public_key(rs.public_key_for(seed))
    monkeypatch.setattr(us, "_release_public_key", lambda: key)
    monkeypatch.setattr(cps, "_verified_memo", {})
    monkeypatch.setattr(cps, "_last_error", None)
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text(SHIPPED_INDEX)
    (dist / "assets" / "old-1.js").write_text("old js")
    (dist / wb.STAMP_NAME).write_text(STAMP + "\n")
    app = FastAPI()
    install_frontend(app, dist)
    wb.invalidate()
    return {"tmp": tmp_path, "seed": seed, "client": TestClient(app), "dist": dist}


def _publish(env, bundle: bytes, version=1):
    src = env["tmp"] / "web-bundle.zip"
    src.write_bytes(bundle)
    zip_path, sig_path = cps._paths("current")
    os.makedirs(os.path.dirname(zip_path), exist_ok=True)
    build_pack(Path(zip_path), version, {wb.KIND: src})
    digest = hashlib.sha256(open(zip_path, "rb").read()).hexdigest()
    open(sig_path, "w").write(rs.format_signature(rs.sign(env["seed"], cps.zip_name(version), digest)))
    cps._verified_memo.clear()
    wb.invalidate()


def test_bundle_is_served_only_while_the_switch_is_on(env):
    _publish(env, _bundle_bytes({}))
    assert env["client"].get("/").text == SHIPPED_INDEX
    wb.set_switch(True)
    got = env["client"].get("/")
    assert got.text == BUNDLE_INDEX and got.headers["cache-control"] == "no-cache"
    asset = env["client"].get("/assets/new-2.js")
    assert asset.text == "new js" and "immutable" in asset.headers["cache-control"]
    wb.set_switch(False)
    assert env["client"].get("/").text == SHIPPED_INDEX


def test_master_switch_off_serves_the_shipped_screens(env):
    _publish(env, _bundle_bytes({}))
    wb.set_switch(True)
    cps.set_enabled(False)
    wb.invalidate()
    assert env["client"].get("/").text == SHIPPED_INDEX


def test_bundle_for_another_api_is_refused(env):
    _publish(env, _bundle_bytes({}, stamp="b" * 64))
    wb.set_switch(True)
    assert env["client"].get("/").text == SHIPPED_INDEX


def test_bundle_for_another_api_does_not_discard_other_kinds_in_the_pack(env):
    src = env["tmp"] / "web-bundle.zip"
    src.write_bytes(_bundle_bytes({}, stamp="b" * 64))
    reg = env["tmp"] / "reg.json"
    reg.write_text("{}")
    cps.register_kind("probe", 1000, lambda data: True)
    zip_path, sig_path = cps._paths("current")
    os.makedirs(os.path.dirname(zip_path), exist_ok=True)
    build_pack(Path(zip_path), 1, {wb.KIND: src, "probe": reg})
    digest = hashlib.sha256(open(zip_path, "rb").read()).hexdigest()
    open(sig_path, "w").write(rs.format_signature(rs.sign(env["seed"], cps.zip_name(1), digest)))
    cps._verified_memo.clear()
    wb.set_switch(True)
    assert env["client"].get("/").text == SHIPPED_INDEX
    assert cps.read_file("probe") == b"{}"


def test_household_policy_forbids_service_workers():
    from api.security_headers import HOUSEHOLD_CSP
    assert "worker-src 'none'" in HOUSEHOLD_CSP


def test_bundle_without_a_stamp_is_refused(env):
    _publish(env, _bundle_bytes({}, stamp=None))
    wb.set_switch(True)
    assert env["client"].get("/").text == SHIPPED_INDEX


def test_truncated_bundle_missing_a_named_asset_is_refused(env):
    _publish(env, _bundle_bytes({"assets/new-2.js": None}))
    wb.set_switch(True)
    assert env["client"].get("/").text == SHIPPED_INDEX


def test_no_shipped_stamp_means_no_bundle(env):
    (env["dist"] / wb.STAMP_NAME).unlink()
    _publish(env, _bundle_bytes({}))
    wb.set_switch(True)
    assert env["client"].get("/").text == SHIPPED_INDEX


@pytest.mark.parametrize("name", ["../evil.js", "assets/x.exe", "/abs.js", "assets//x.js", "a b.js"])
def test_unsafe_or_unknown_member_names_are_refused(env, name):
    assert not wb.validate(_bundle_bytes({name: "x"}))


def test_encrypted_member_is_refused(env):
    blob = bytearray(_bundle_bytes({}))
    blob[blob.index(b"PK\x01\x02") + 8] |= 1  # the central directory entry
    assert not wb.validate(bytes(blob))


def test_corrupt_member_is_refused(env):
    blob = bytearray(_bundle_bytes({"assets/big.js": "x" * 500}))
    # Flip a byte inside stored data without touching the central directory.
    blob[blob.index(b"x" * 20)] ^= 0xFF
    assert not wb.validate(bytes(blob))


def test_good_bundle_validates(env):
    assert wb.validate(_bundle_bytes({}))


def test_asset_the_bundle_lacks_falls_back_to_the_shipped_file(env):
    _publish(env, _bundle_bytes({}))
    wb.set_switch(True)
    assert env["client"].get("/assets/old-1.js").text == "old js"
    assert env["client"].get("/assets/nowhere-3.js").status_code == 404


def test_unknown_page_path_gets_the_bundle_index_and_missing_file_is_404(env):
    _publish(env, _bundle_bytes({}))
    wb.set_switch(True)
    assert env["client"].get("/some/page").text == BUNDLE_INDEX
    assert env["client"].get("/missing.png").status_code == 404
    traversal = env["client"].get("/%2e%2e/%2e%2e/etc/passwd")
    assert "root:" not in traversal.text


def test_switch_and_status_through_the_settings_route(env):
    from api.api_config import ApiSettings
    from api.server import create_app
    from tests.api_helpers import loopback_client
    client = loopback_client(create_app(ApiSettings()))
    got = client.get("/api/system/content-pack").json()
    assert got["web_bundle_enabled"] is False and got["web_bundle_active"] is False
    on = client.post("/api/system/content-pack/settings", json={"web_bundle": True}).json()
    assert on["web_bundle_enabled"] is True and on["enabled"] is True
    assert client.post("/api/system/content-pack/settings", json={}).status_code == 422


def test_read_served_file_follows_what_is_being_served(env):
    (env["dist"] / "guide-index.json").write_text("shipped guide")
    assert wb.read_served_file("guide-index.json") == b"shipped guide"
    assert wb.read_served_file("missing.json") is None
    _publish(env, _bundle_bytes({"guide-index.json": "bundled guide"}))
    wb.set_switch(True)
    assert wb.read_served_file("guide-index.json") == b"bundled guide"
    # A bundle built before the file existed leaves the shipped copy in use.
    _publish(env, _bundle_bytes({}), version=2)
    assert wb.read_served_file("guide-index.json") == b"shipped guide"
    wb.set_switch(False)
    (env["dist"] / "guide-index.json").write_bytes(b"x" * (wb.MAX_MEMBER_BYTES + 1))
    assert wb.read_served_file("guide-index.json") is None
