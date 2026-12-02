"""The signed content pack: what is read from it, and what makes the loader fall back."""

import hashlib
import json
import zipfile

import pytest

from lib import release_signature as rs
from services import content_pack_service as cps
from services import update_service as us
from tools.build_content_pack import build_pack

KIND = "test_kind"


def _valid(data: bytes) -> bool:
    try:
        return isinstance(json.loads(data), dict)
    except ValueError:
        return False


@pytest.fixture
def env(isolated_db, tmp_path, monkeypatch):
    monkeypatch.setenv("BAIHE_DATA_DIR", str(tmp_path / "data"))
    private, public = rs.generate()
    seed = rs.parse_private_key(private)
    key = rs.parse_public_key(public)
    monkeypatch.setattr(us, "_release_public_key", lambda: key)
    monkeypatch.setattr(cps, "_KINDS", {})
    monkeypatch.setattr(cps, "_verified_memo", {})
    monkeypatch.setattr(cps, "_last_error", None)
    cps.register_kind(KIND, 1000, _valid)
    return {"tmp": tmp_path, "seed": seed, "key": key}


def _publish(env, slot, version, payload=b'{"a": 1}', min_app=None, max_app=None, sign_name=None,
             tamper_hash=False):
    src = env["tmp"] / f"src-{slot}-{version}.json"
    src.write_bytes(payload)
    zip_path, sig_path = cps._paths(slot)
    import os
    os.makedirs(os.path.dirname(zip_path), exist_ok=True)
    build_pack(__import__("pathlib").Path(zip_path), version, {KIND: src}, min_app, max_app)
    if tamper_hash:
        src.write_bytes(b'{"a": 2}')
        with zipfile.ZipFile(zip_path, "a") as zf:
            zf.writestr("files/" + src.name, b'{"a": 2}')
    digest = hashlib.sha256(open(zip_path, "rb").read()).hexdigest()
    name = sign_name or cps.zip_name(version)
    open(sig_path, "w").write(rs.format_signature(rs.sign(env["seed"], name, digest)))


def test_reads_the_signed_file(env):
    _publish(env, "current", 1)
    assert json.loads(cps.read_file(KIND)) == {"a": 1}
    assert cps.status()["pack_version"] == 1 and cps.status()["kinds"] == [KIND]


def test_no_pack_means_builtin(env):
    assert cps.read_file(KIND) is None
    assert cps.status()["pack_version"] is None


def test_master_switch_off_reads_nothing(env):
    _publish(env, "current", 1)
    cps.set_enabled(False)
    assert cps.read_file(KIND) is None and cps.status()["enabled"] is False


def test_wrong_signature_name_is_refused(env):
    _publish(env, "current", 1, sign_name="BaiheStudio-Content-99.zip")
    assert cps.read_file(KIND) is None


def test_other_key_is_refused(env, monkeypatch):
    _publish(env, "current", 1)
    _, other_public = rs.generate()
    monkeypatch.setattr(us, "_release_public_key", lambda: rs.parse_public_key(other_public))
    assert cps.read_file(KIND) is None


def test_no_release_key_reads_nothing(env, monkeypatch):
    _publish(env, "current", 1)
    monkeypatch.setattr(us, "_release_public_key", lambda: None)
    assert cps.read_file(KIND) is None


def test_file_that_fails_its_validator_is_refused(env):
    _publish(env, "current", 1, payload=b"not json")
    assert cps.read_file(KIND) is None


def test_changed_member_after_signing_is_refused(env):
    _publish(env, "current", 1, tamper_hash=True)
    assert cps.read_file(KIND) is None


def test_bad_current_means_builtin_not_an_older_pack(env):
    _publish(env, "previous", 1)
    _publish(env, "current", 2, payload=b"not json")
    assert cps.read_file(KIND) is None


def test_pack_older_than_the_newest_accepted_is_refused(env):
    _publish(env, "current", 1)
    db_set = __import__("db").set_app_setting
    db_set(cps.HIGH_WATER_KEY, 2)
    assert cps.read_file(KIND) is None


def test_swapping_the_zip_after_its_check_changes_nothing_served(env):
    import os
    _publish(env, "current", 1)
    zip_path = cps._paths("current")[0]
    st = os.stat(zip_path)
    assert json.loads(cps.read_file(KIND)) == {"a": 1}
    with open(zip_path, "r+b") as fh:
        fh.write(b"\x00" * 50)
    os.utime(zip_path, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert json.loads(cps.read_file(KIND)) == {"a": 1}


def test_a_zip_replaced_with_unsigned_bytes_is_not_served(env):
    _publish(env, "current", 1)
    assert cps.read_file(KIND) is not None
    _publish(env, "current", 1, payload=b'{"a": 9}')
    zip_path = cps._paths("current")[0]
    _publish(env, "stage", 1, payload=b'{"a": 7}')
    import shutil
    shutil.copy(cps._paths("stage")[0], zip_path)  # signed for another zip's bytes
    assert cps.read_file(KIND) is None


def test_failed_install_does_not_lock_the_pack_out(env, release, monkeypatch):
    release(1)
    real = __import__("os").replace
    calls = {"n": 0}

    def flaky(src, dst):
        calls["n"] += 1
        if calls["n"] == 1:
            raise PermissionError("held by another program")
        return real(src, dst)

    monkeypatch.setattr(cps.os, "replace", flaky)
    with pytest.raises(Exception):
        cps.fetch_latest()
    assert cps.high_water() == 0
    assert cps.fetch_latest() == {"pack_version": 1, "changed": True}


def test_update_check_starts_a_quiet_fetch(env, monkeypatch):
    from api.api_config import ApiSettings
    from api.server import create_app
    from tests.api_helpers import loopback_client
    from services import update_service
    called = []
    monkeypatch.setattr(cps, "refresh_quietly", lambda: called.append(1))
    monkeypatch.setattr(update_service, "check", lambda: update_service.status())
    loopback_client(create_app(ApiSettings())).post("/api/system/update/check", json={})
    assert called == [1]


def test_damaged_or_encrypted_zip_members_fall_back_without_raising(env):
    _publish(env, "current", 1)
    zip_path = cps._paths("current")[0]
    data = bytearray(open(zip_path, "rb").read())
    data[data.index(b"PK\x03\x04") + 6] |= 1  # the first member's "encrypted" flag
    open(zip_path, "wb").write(bytes(data))
    assert cps.read_file(KIND) is None
    assert cps.status()["pack_version"] is None


def test_validator_that_raises_means_builtin(env):
    _publish(env, "current", 1)
    cps._KINDS[KIND] = cps.Kind(1000, lambda data: 1 / 0)
    assert cps.read_file(KIND) is None


@pytest.mark.parametrize("min_app,max_app,ok", [("0.2.0", "0.3.0", True), ("0.3.0", None, False),
                                                  (None, "0.2.0", False)])
def test_app_version_range(env, monkeypatch, min_app, max_app, ok):
    monkeypatch.setattr(us, "current_version", lambda: "0.2.5")
    _publish(env, "current", 1, min_app=min_app, max_app=max_app)
    assert (cps.read_file(KIND) is not None) is ok


def test_unknown_kind_is_ignored_not_an_error(env):
    _publish(env, "current", 1)
    cps._KINDS.clear()
    cps.register_kind("other", 10, _valid)
    assert cps.read_file(KIND) is None
    assert cps.status()["kinds"] == []


def test_manifest_rejects_bad_entries(env):
    base = {"schema": 1, "pack_version": 1, "files": []}
    good = {"kind": KIND, "name": "a.json", "sha256": "0" * 64, "size": 5}
    assert cps.parse_manifest(json.dumps(base).encode()) is not None
    for bad in ({**good, "name": "../a.json"}, {**good, "sha256": "zz"}, {**good, "size": 5000},
                {**good, "size": True}, [good, good]):
        entries = bad if isinstance(bad, list) else [bad]
        assert cps.parse_manifest(json.dumps({**base, "files": entries}).encode()) is None
    assert cps.parse_manifest(json.dumps({**base, "schema": 2}).encode()) is None
    assert cps.parse_manifest(json.dumps({**base, "pack_version": 0}).encode()) is None
    assert cps.parse_manifest(b"[]") is None


# --- fetch ------------------------------------------------------------------

@pytest.fixture
def release(env, monkeypatch):
    """Serves a published pack from a local zip instead of GitHub."""
    state = {"zip": None, "sig": None, "version": 0}

    def build(version, payload=b'{"a": 1}'):
        _publish(env, "stage", version, payload)
        zip_path, sig_path = cps._paths("stage")
        state["zip"], state["sig"] = zip_path, sig_path
        sha = hashlib.sha256(open(zip_path, "rb").read()).hexdigest()
        state["sha"] = sha
        state["version"] = version

    def read_small(url, cap, accept=None):
        if url.endswith("/tags/" + cps.RELEASE_TAG):
            z = cps.zip_name(state["version"])
            assets = [{"name": n, "browser_download_url": "https://github.com/x/" + n, "size": 1}
                      for n in (z, z + ".sha256", z + ".sig")]
            return json.dumps({"assets": assets}).encode()
        if url.endswith(".sha256"):
            return (state["sha"] + "  " + cps.zip_name(state["version"])).encode()
        return open(state["sig"], "rb").read()

    def fetch_verified(url, final, size, max_bytes, expected, key, signature, name, progress, what=""):
        open(final, "wb").write(open(state["zip"], "rb").read())

    monkeypatch.setattr(us, "read_small", read_small)
    monkeypatch.setattr(us, "fetch_verified", fetch_verified)
    monkeypatch.setattr(us, "releases_repo", lambda: "owner/repo")
    return build


def test_fetch_keeps_a_good_pack_and_rotates(env, release):
    release(1)
    assert cps.fetch_latest() == {"pack_version": 1, "changed": True}
    release(2, b'{"a": 2}')
    assert cps.fetch_latest() == {"pack_version": 2, "changed": True}
    assert json.loads(cps.read_file(KIND)) == {"a": 2}
    assert cps.high_water() == 2


def test_fetch_ignores_an_older_or_equal_pack(env, release):
    release(2)
    cps.fetch_latest()
    release(2)
    assert cps.fetch_latest() == {"pack_version": 2, "changed": False}


def test_fetch_refuses_an_invalid_pack_and_keeps_the_old_one(env, release):
    release(1)
    cps.fetch_latest()
    release(2, b"not json")
    with pytest.raises(Exception):
        cps.fetch_latest()
    assert json.loads(cps.read_file(KIND)) == {"a": 1}
    assert cps.status()["last_error"]


def test_fetch_refuses_an_older_pack_after_a_newer_one(env, release):
    release(3)
    cps.fetch_latest()
    release(2)
    assert cps.fetch_latest() == {"pack_version": 3, "changed": False}


def test_switch_off_stops_fetching_too(env, release):
    release(1)
    cps.set_enabled(False)
    with pytest.raises(Exception):
        cps.fetch_latest()
    assert not __import__("os").path.exists(cps._paths("current")[0])


def test_fetch_needs_a_release_key(env, release, monkeypatch):
    release(1)
    monkeypatch.setattr(us, "_release_public_key", lambda: None)
    with pytest.raises(Exception):
        cps.fetch_latest()
    assert cps.read_file(KIND) is None


# --- routes -----------------------------------------------------------------

def test_routes_are_local_only_and_report_status(env, monkeypatch):
    from api.api_config import ApiSettings
    from api.server import create_app
    from tests.api_helpers import loopback_client
    client = loopback_client(create_app(ApiSettings()))
    got = client.get("/api/system/content-pack").json()
    assert got == {"enabled": True, "pack_version": None, "kinds": [], "last_error": None,
                   "web_bundle_enabled": False, "web_bundle_active": False}
    off = client.post("/api/system/content-pack/settings", json={"enabled": False}).json()
    assert off["enabled"] is False
    assert client.post("/api/system/content-pack/settings", json={"enabled": "no"}).status_code == 422
    assert "turned off" in client.post("/api/system/content-pack/check", json={}).json()["error"]["message"]
    client.post("/api/system/content-pack/settings", json={"enabled": True})
    monkeypatch.setattr(us, "_release_public_key", lambda: None)
    refused = client.post("/api/system/content-pack/check", json={})
    assert refused.status_code == 409 and "no release key" in refused.json()["error"]["message"]


def test_a_pack_name_is_not_an_installer_name():
    seed = rs.parse_private_key(rs.generate()[0])
    sha = "0" * 64
    sig = rs.sign(seed, "BaiheStudio-Content-3.zip", sha)
    key = rs.parse_public_key(rs.public_key_for(seed))
    assert rs.verify(key, sig, "BaiheStudio-Content-3.zip", sha)
    assert not rs.verify(key, sig, "BaiheStudio-App-0.2.5.zip", sha)
    with pytest.raises(rs.SignatureFormatError):
        rs.signed_message("BaiheStudio-Content-x.zip", sha)


def test_a_folder_that_cannot_be_made_shows_in_status(env, release, tmp_path):
    release(1)
    import shutil
    shutil.rmtree(tmp_path / "data" / cps.FOLDER_NAME)
    (tmp_path / "data" / cps.FOLDER_NAME).write_text("a file where the folder should be")
    with pytest.raises(OSError):
        cps.fetch_latest()
    assert cps.status()["last_error"] == "The content pack couldn't be fetched."
    assert cps.read_file(KIND) is None
