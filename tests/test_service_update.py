"""
installer/service_update.py and installer/ed25519_verify.py: the elevated
updater the boot service uses for app-only updates. Folders and the zip are
real (tmp_path); the service manager and the health probe are fakes, so
nothing starts. Windows can't run here: what these pin is the decisions
(what is trusted, what is refused, what is put back).
"""

import base64
import json
import os
import shutil
import types
import zipfile
from pathlib import Path

import pytest

from installer import app_swap as sw
from installer import ed25519_verify, service_layout, service_update as su
from lib import release_signature
from services import update_service

ed = pytest.importorskip("cryptography.hazmat.primitives.asymmetric.ed25519")
serialization = pytest.importorskip("cryptography.hazmat.primitives.serialization")

OLD, NEW = "0.1.0", "0.2.0"
NAME = f"BaiheStudio-App-{NEW}.zip"


def _raw_public(key) -> bytes:
    return key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


# --- the pure-Python verifier -----------------------------------------------------

def test_the_rfc_8032_empty_message_vector_verifies():
    public = bytes.fromhex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
    signature = bytes.fromhex(
        "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e3970"
        "1cf9b46bd25bf5f0595bbe24655141438e7a100b")
    assert ed25519_verify.verify(public, signature, b"")


@pytest.mark.parametrize("size", [0, 1, 70, 5000])
def test_it_agrees_with_cryptography_on_valid_and_altered_signatures(size):
    key = ed.Ed25519PrivateKey.generate()
    public, message = _raw_public(key), os.urandom(size)
    signature = key.sign(message)
    assert ed25519_verify.verify(public, signature, message)
    assert not ed25519_verify.verify(public, signature, message + b"x")
    flipped = bytearray(signature)
    flipped[10] ^= 1
    assert not ed25519_verify.verify(public, bytes(flipped), message)
    other = _raw_public(ed.Ed25519PrivateKey.generate())
    assert not ed25519_verify.verify(other, signature, message)


@pytest.mark.parametrize("public,signature", [(b"", b""), (b"x" * 32, b"y" * 64), (b"\xff" * 32, b"\xff" * 64),
                                              (bytes(32), bytes(64))])
def test_malformed_input_is_false_never_an_exception(public, signature):
    assert ed25519_verify.verify(public, signature, b"m") is False


# --- agreement with the app's own copies -------------------------------------------

def test_the_signed_text_is_the_one_the_release_job_signs():
    sha = "ab" * 32
    assert su.signed_message(NAME, sha) == release_signature.signed_message(NAME, sha)


def test_versions_order_as_the_app_orders_them():
    ordered = ["0.1.0-beta.2", "0.1.0-beta.10", "0.1.0", "0.1.1", "0.2.0-beta.1", "0.2.0", "1.0"]
    keys = [su.version_key(v) for v in ordered]
    assert keys == sorted(keys)
    assert [update_service.parse_version(v) for v in ordered] == sorted(
        update_service.parse_version(v) for v in ordered)
    assert su.version_key("nonsense") is None and su.version_key("0.1.0\n..") is None


# --- the update --------------------------------------------------------------------

class FakeService:
    """The BaiheStudio service and what answers on its port."""

    def __init__(self, healthy_after_start=True, caddy=None):
        self.running, self.stops, self.starts = True, 0, 0
        self.healthy_after_start = healthy_after_start
        # None: Caddy is not installed. True/False: it is, and runs or not.
        self.caddy = caddy
        # True: an install from before Caddy's dependency on the app was cleared.
        self.linked = False
        self.order = []

    def stop(self, name, run, sleep=None):
        self.order.append(("stop", name))
        if name == service_layout.CADDY_SERVICE:
            self.caddy = False
            return
        if self.caddy and self.linked:
            # What `sc stop` does while a dependent service runs.
            raise service_layout.ServiceError("Stopping the BaiheStudio service failed (exit code 1051).")
        self.stops += 1
        self.running = False

    def start(self, name, run, sleep=None):
        self.order.append(("start", name))
        if name == service_layout.CADDY_SERVICE:
            self.caddy = True
            return
        self.starts += 1
        self.running = True

    def state(self, name, run):
        if name == service_layout.CADDY_SERVICE:
            return None if self.caddy is None else ("RUNNING" if self.caddy else "STOPPED")
        return "RUNNING" if self.running else "STOPPED"

    def health(self, port):
        return self.running and (self.starts == 0 or self.healthy_after_start)


class Log:
    def __init__(self):
        self.lines = []

    def log(self, text):
        self.lines.append(text)


@pytest.fixture
def key():
    return ed.Ed25519PrivateKey.generate()


@pytest.fixture
def env(tmp_path, key, monkeypatch):
    root, data = tmp_path / "Baihe Studio", tmp_path / "data"
    app = root / "app"
    (app / "installer").mkdir(parents=True)
    (app / "api").mkdir()
    (app / "api" / "__main__.py").write_text("old")
    (app / "INSTALLED").write_text(str(data))
    manifest = {"product": "Baihe Studio", "app_version": OLD,
                "python": {"embed_sha256": "p"}, "wheels": [{"file": "a.whl", "sha256": "1"}],
                "services": {"caddy": {"sha256": "c"}, "winsw": {"sha256": "s"}}}
    (root / "manifest.json").write_text(json.dumps(manifest))
    (data / "library" / "updates").mkdir(parents=True)
    layout = service_layout.Layout(root, data, tmp_path / "Program Files" / "Baihe Studio Services")
    layout.public_key.parent.mkdir(parents=True)
    layout.public_key.write_text(release_signature.format_public_key(_raw_public(key)) + "\n")
    layout.lock_marker.parent.mkdir(parents=True, exist_ok=True)
    layout.lock_marker.write_text(service_layout._norm(layout.root))
    svc = FakeService()
    monkeypatch.setattr(su, "stop_service", svc.stop)
    monkeypatch.setattr(su, "start_service", svc.start)
    monkeypatch.setattr(su, "query_state", svc.state)
    return layout, svc, manifest


def _release(layout, key, version=NEW, base=None, signer=None, tamper=False, request_version=None,
             wheels=False):
    """Writes what the server leaves for BaiheUpdate: the zip, its signature and the request."""
    updates = layout.data / "library" / "updates"
    name = f"BaiheStudio-App-{version}.zip"
    entries = {r: f"# {r}\n" for r in sw.REQUIRED_ENTRIES}
    entries["api/__main__.py"] = "new"
    entries[sw.APP_MANIFEST_NAME] = json.dumps({
        "product": "Baihe Studio", "layer": "app", "version": version, "min_base_version": "0.1.0",
        "base": base if base is not None else sw.base_fingerprint(sw.installed_manifest(layout.root)),
        "carries_wheels": wheels, "db_schema_sha256": "d"})
    if wheels:
        import hashlib
        import io
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as whl:
            whl.writestr("demo/__init__.py", "v2")
            whl.writestr("demo-2.0.dist-info/RECORD", "demo/__init__.py,,\n")
        entries[f"{sw.CARRIED_WHEELS_DIR}/demo-2.0-py3-none-any.whl"] = buf.getvalue()
        entries[f"{sw.CARRIED_WHEELS_DIR}/{sw.WHEEL_LOCK_NAME}"] = (
            f"demo==2.0 \\\n    --hash=sha256:{hashlib.sha256(buf.getvalue()).hexdigest()}\n")
    with zipfile.ZipFile(updates / name, "w") as zf:
        for entry, data in entries.items():
            zf.writestr(entry, data)
    import hashlib
    sha = hashlib.sha256((updates / name).read_bytes()).hexdigest()
    if tamper:
        sha = "0" * 64
    signature = (signer or key).sign(su.signed_message(name, sha))
    (updates / (name + ".sig")).write_text(release_signature.format_signature(signature))
    (updates / su.REQUEST_NAME).write_text(json.dumps({"version": request_version or version,
                                                       "name": name}))


_GOOD = "O:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;0x1200a9;;;BU)(A;OICI;RC;;;OW)"


def _good_sddl(path):
    return _GOOD


def _admin_owner(path):
    return "S-1-5-32-544"


class _Held:
    """Records that the install folder was held open for the whole update."""
    def __init__(self):
        self.events = []

    def __call__(self, path):
        import contextlib

        @contextlib.contextmanager
        def held():
            self.events.append(("open", path))
            yield
            self.events.append(("close", path))
        return held()


def _apply(layout, svc, owner=_admin_owner, sddl=_good_sddl):
    return su.apply_update(layout, Log(), 8600, health=svc.health, sleep=lambda s: None,
                           owner=owner, sddl=sddl)


def _app_text(layout):
    return (layout.root / "app" / "api" / "__main__.py").read_text()


def test_a_signed_newer_update_is_unpacked_switched_and_kept(env, key):
    layout, svc, _ = env
    _release(layout, key)
    assert "0.1.0 to 0.2.0" in _apply(layout, svc)
    assert _app_text(layout) == "new"
    assert (layout.root / "app" / "INSTALLED").read_text() == str(layout.data)
    assert (layout.root / "app-0.1.0" / "api" / "__main__.py").read_text() == "old"
    assert json.loads((layout.root / "manifest.json").read_text())["app_version"] == NEW
    assert sw.read_result(layout.root)["code"] == "updated"
    assert svc.running and svc.stops == 1 and svc.starts == 1
    assert not (layout.data / "library" / "updates" / su.REQUEST_NAME).exists()
    assert not layout.staging.exists()


@pytest.mark.parametrize("problem", ["other_signer", "tampered", "no_key_file", "bad_key_line"])
def test_a_release_the_admin_copys_key_does_not_vouch_for_is_refused_before_anything_stops(
        env, key, problem):
    layout, svc, _ = env
    _release(layout, key, signer=ed.Ed25519PrivateKey.generate() if problem == "other_signer" else None,
             tamper=problem == "tampered")
    if problem == "no_key_file":
        layout.public_key.unlink()
    if problem == "bad_key_line":
        layout.public_key.write_text("# only a comment\n")
    with pytest.raises(service_layout.ServiceError):
        _apply(layout, svc)
    assert _app_text(layout) == "old" and svc.stops == 0 and svc.running
    assert not (layout.root / f"app-{NEW}").exists() and not layout.staging.exists()
    assert sw.read_journal(layout.root) is None


def test_the_request_is_spent_even_when_the_update_is_refused(env, key):
    layout, svc, _ = env
    _release(layout, key, tamper=True)
    with pytest.raises(service_layout.ServiceError):
        _apply(layout, svc)
    assert not (layout.data / "library" / "updates" / su.REQUEST_NAME).exists()


@pytest.mark.parametrize("version", ["0.1.0", "0.0.9"])
def test_a_signed_but_not_newer_release_is_refused(env, key, version):
    # A genuine old release could carry a fixed-since bug: the service account
    # picks which file to hand over, so the version must go forward.
    layout, svc, _ = env
    _release(layout, key, version=version)
    with pytest.raises(service_layout.ServiceError, match="isn't newer"):
        _apply(layout, svc)
    assert svc.stops == 0 and _app_text(layout) == "old"


def test_a_request_whose_version_and_file_name_disagree_is_refused(env, key):
    layout, svc, _ = env
    _release(layout, key, request_version="0.9.0")
    with pytest.raises(service_layout.ServiceError, match="doesn't name a release file"):
        _apply(layout, svc)
    assert svc.stops == 0


def test_a_base_the_install_does_not_have_needs_the_full_installer(env, key):
    layout, svc, _ = env
    _release(layout, key, base={"python_sha256": "other"})
    with pytest.raises(service_layout.ServiceError, match="full installer"):
        _apply(layout, svc)
    assert svc.stops == 0 and _app_text(layout) == "old"


def test_an_update_carrying_other_packages_installs_them_as_it_switches(env, key, monkeypatch):
    layout, svc, _ = env
    site = sw.site_packages(layout.root)
    site.mkdir(parents=True)
    base = dict(sw.base_fingerprint(sw.installed_manifest(layout.root)), wheels_sha256="other")
    _release(layout, key, base=base, wheels=True)
    # Nothing in the per-user install folder runs as LocalSystem.
    monkeypatch.setattr(sw.subprocess, "run", lambda *a, **kw: pytest.fail("ran a process"))
    assert "0.1.0 to 0.2.0" in _apply(layout, svc)
    assert (site / "demo" / "__init__.py").read_text() == "v2"


def test_other_packages_without_carried_wheels_need_the_full_installer(env, key):
    layout, svc, _ = env
    base = dict(sw.base_fingerprint(sw.installed_manifest(layout.root)), wheels_sha256="other")
    _release(layout, key, base=base)
    with pytest.raises(service_layout.ServiceError, match="full installer"):
        _apply(layout, svc)
    assert svc.stops == 0 and _app_text(layout) == "old"


def test_a_linked_updates_folder_is_not_read_through(env, key, tmp_path):
    layout, svc, _ = env
    _release(layout, key)
    updates = layout.data / "library" / "updates"
    elsewhere = tmp_path / "elsewhere"
    updates.rename(elsewhere)
    try:
        os.symlink(elsewhere, updates, target_is_directory=True)
    except OSError:
        pytest.skip("symbolic links need extra rights here")
    with pytest.raises(service_layout.ServiceError, match="link"):
        _apply(layout, svc)
    assert svc.stops == 0




def test_a_new_version_that_does_not_answer_is_rolled_back_and_the_old_one_runs_again(env, key):
    layout, svc, _ = env
    svc.healthy_after_start = False
    _release(layout, key)

    def healthy_once_old_is_back(port):
        return svc.running and (_app_text(layout) == "old" or svc.starts == 0)

    with pytest.raises(service_layout.ServiceError, match="previous version was put back"):
        su.apply_update(layout, Log(), 8600, health=healthy_once_old_is_back, sleep=lambda s: None,
                        owner=_admin_owner, sddl=_good_sddl)
    assert _app_text(layout) == "old" and svc.running
    assert json.loads((layout.root / "manifest.json").read_text())["app_version"] == OLD
    assert sw.read_result(layout.root)["code"] == "rolled_back_health"


def test_a_locked_app_folder_is_not_left_queued_for_a_launcher_the_service_never_runs(
        env, key, monkeypatch):
    layout, svc, _ = env
    _release(layout, key)

    def locked(*args, **kwargs):
        raise sw.Locked()

    monkeypatch.setattr(sw, "switch_in", locked)
    with pytest.raises(service_layout.ServiceError, match="couldn't be switched"):
        _apply(layout, svc)
    assert sw.read_journal(layout.root) is None
    assert sw.read_result(layout.root)["code"] == "rolled_back_switch"
    assert _app_text(layout) == "old" and svc.running


def test_the_updater_never_asks_for_a_message_box_or_a_signin_recovery(env, key, monkeypatch):
    # Nobody is signed in where it runs: a message box in session 0 would wait forever.
    layout, svc, _ = env
    _release(layout, key)
    monkeypatch.setattr(sw, "_message", lambda text: pytest.fail("message box"))
    monkeypatch.setattr(sw, "register_recovery", lambda root: pytest.fail("sign-in recovery"))
    _apply(layout, svc)


def test_a_signature_file_that_is_not_base64_is_refused(env, key):
    layout, svc, _ = env
    _release(layout, key)
    (layout.data / "library" / "updates" / (NAME + ".sig")).write_text(
        base64.b64encode(b"short").decode())
    with pytest.raises(service_layout.ServiceError, match="signature"):
        _apply(layout, svc)
    assert svc.stops == 0


def test_a_refusal_before_the_switch_leaves_a_result_the_app_can_show(env, key):
    layout, svc, _ = env
    _release(layout, key, tamper=True)
    with pytest.raises(service_layout.ServiceError):
        _apply(layout, svc)
    result = sw.read_result(layout.root)
    assert (result["code"], result["old"], result["new"]) == ("not_started", OLD, NEW)


def test_a_beta_is_not_installed_over_a_stable_version_even_if_signed(env, key):
    # The service account can write the request itself, so the owner's
    # pre-release switch can't be what stops this.
    layout, svc, _ = env
    _release(layout, key, version="0.2.0-beta.1")
    with pytest.raises(service_layout.ServiceError, match="pre-release"):
        _apply(layout, svc)
    assert svc.stops == 0


def test_a_signature_file_with_bytes_that_are_not_text_is_refused_with_a_result(env, key):
    layout, svc, _ = env
    _release(layout, key)
    (layout.data / "library" / "updates" / (NAME + ".sig")).write_bytes(b"\xff\xfe\x00")
    with pytest.raises(service_layout.ServiceError, match="isn't text"):
        _apply(layout, svc)
    assert sw.read_result(layout.root)["code"] == "not_started"


def test_a_linked_work_folder_is_refused_before_anything_is_written(env, key, tmp_path):
    layout, svc, _ = env
    _release(layout, key)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    try:
        os.symlink(elsewhere, sw.work_dir(layout.root), target_is_directory=True)
    except OSError:
        pytest.skip("symbolic links need extra rights here")
    with pytest.raises(service_layout.ServiceError, match="link"):
        _apply(layout, svc)
    assert list(elsewhere.iterdir()) == [] and svc.stops == 0


def test_a_hard_linked_zip_is_not_read(env, key, tmp_path):
    layout, svc, _ = env
    _release(layout, key)
    zip_path = layout.data / "library" / "updates" / NAME
    os.link(zip_path, tmp_path / "second-name")
    with pytest.raises(service_layout.ServiceError, match="plain file"):
        _apply(layout, svc)


def test_an_update_cut_short_earlier_is_settled_and_the_next_one_goes_ahead(env, key):
    # The launcher that settles these never runs under the service.
    layout, svc, _ = env
    sw.work_dir(layout.root).mkdir()
    sw.write_journal(layout.root, sw.STAGED, OLD, "0.1.5", OLD)
    _release(layout, key)
    assert "0.2.0" in _apply(layout, svc)
    assert _app_text(layout) == "new"


def test_the_next_update_replaces_a_version_in_use_since_its_check_was_cut_off(env, key, monkeypatch):
    # The PC restarted during 0.1.5's check, and the service has run it since.
    layout, svc, _ = env
    root = layout.root
    shutil.copytree(root / "app", root / f"app-{OLD}")
    (root / "app" / "api" / "__main__.py").write_text("0.1.5")
    sw.work_dir(root).mkdir()
    sw.write_journal(root, sw.CHECKING, OLD, "0.1.5", OLD, port=8600, step=2)
    monkeypatch.setattr(sw, "_health_answers", lambda port, timeout=2: True)
    _release(layout, key)
    assert "0.2.0" in _apply(layout, svc)
    assert _app_text(layout) == "new"
    assert (root / "app-0.1.5" / "api" / "__main__.py").read_text() == "0.1.5"
    assert sw.read_result(root)["old"] == "0.1.5"


def test_settling_an_earlier_update_stops_caddy_first_and_leaves_it_stopped(env, monkeypatch):
    layout, svc, _ = env
    svc.caddy = True
    svc.linked = True
    sw.work_dir(layout.root).mkdir()
    sw.write_journal(layout.root, sw.CHECKING, OLD, "0.1.5", OLD)

    def roll_back_after_stopping(root, stop, sleep):
        stop()   # recover stops the app only for an update cut short after the switch began
        sw.clear_journal(root)
        return "recovered"
    monkeypatch.setattr(su.app_swap, "recover", roll_back_after_stopping)
    su._settle_earlier_update(layout.root, Log(), lambda s: None)
    assert svc.order[:3] == [("stop", "BaiheStudio"), ("stop", "BaiheCaddy"), ("stop", "BaiheStudio")]
    assert svc.caddy is False and svc.running is True and ("start", "BaiheCaddy") not in svc.order


def test_a_rollback_that_ends_broken_leaves_caddy_stopped_and_keeps_its_own_error(env, monkeypatch):
    layout, svc, _ = env
    svc.caddy = True
    svc.linked = True
    sw.work_dir(layout.root).mkdir()
    sw.write_journal(layout.root, sw.CHECKING, OLD, "0.1.5", OLD)
    monkeypatch.setattr(su.app_swap, "recover", lambda root, stop, sleep: (stop(), "broken")[1])
    real_state = svc.state

    def state_fails_for_the_app(name, run):
        if name == service_layout.APP_SERVICE and not svc.running:
            raise service_layout.ServiceError("Reading the BaiheStudio service's state failed")
        return real_state(name, run)
    monkeypatch.setattr(su, "query_state", state_fails_for_the_app)
    with pytest.raises(service_layout.ServiceError, match="couldn't be settled"):
        su._settle_earlier_update(layout.root, Log(), lambda s: None)
    assert svc.caddy is False and ("start", "BaiheCaddy") not in svc.order


def test_an_earlier_update_that_cannot_be_settled_blocks_a_new_one(env, key):
    layout, svc, _ = env
    sw.work_dir(layout.root).mkdir()
    (sw.work_dir(layout.root) / sw.JOURNAL_NAME).write_text("not json")
    (layout.root / "app").rename(layout.root / "app-elsewhere")     # and no app\ to go back to
    _release(layout, key)
    with pytest.raises(service_layout.ServiceError, match="couldn't be settled"):
        _apply(layout, svc)


def test_an_install_folder_nobody_locked_is_refused_before_anything_is_read(env, key):
    layout, svc, _ = env
    _release(layout, key)
    layout.lock_marker.unlink()
    with pytest.raises(service_layout.ServiceError, match="isn't locked to administrators"):
        _apply(layout, svc)
    assert _app_text(layout) == "old"


def test_a_folder_the_user_owns_again_is_refused_even_with_the_marker(env, key):
    layout, svc, _ = env
    _release(layout, key)
    with pytest.raises(service_layout.ServiceError, match="not owned by administrators"):
        _apply(layout, svc, owner=lambda path: "S-1-5-21-1-2-3-1001")
    assert _app_text(layout) == "old"


def test_a_marker_for_another_folder_does_not_count(env, key):
    layout, svc, _ = env
    _release(layout, key)
    layout.lock_marker.write_text("c:\\somewhere else")
    with pytest.raises(service_layout.ServiceError, match="isn't locked"):
        _apply(layout, svc)


def test_the_install_folder_is_held_open_for_the_whole_update(env, key):
    layout, svc, _ = env
    _release(layout, key)
    held = _Held()
    su.apply_update(layout, Log(), 8600, health=svc.health, sleep=lambda s: None,
                    owner=_admin_owner, sddl=_good_sddl, hold=held)
    assert held.events == [("open", layout.root), ("close", layout.root)]
    assert _app_text(layout) == "new"


def test_an_install_folder_that_cannot_be_held_stops_the_update(env, key):
    layout, svc, _ = env
    _release(layout, key)

    def cannot(path):
        raise service_layout.ServiceError("can't be held open")

    with pytest.raises(service_layout.ServiceError, match="held open"):
        su.apply_update(layout, Log(), 8600, health=svc.health, sleep=lambda s: None,
                        owner=_admin_owner, sddl=_good_sddl, hold=cannot)
    assert _app_text(layout) == "old"


@pytest.mark.parametrize("sddl, why", [
    ("O:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;S-1-5-21-1-2-3-1001)", "can write"),
    ("O:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;AU)", "can write"),
    ("O:BAD:P(A;OICI;FA;;;SY)(A;OICI;0x1301bf;;;BU)", "can write"),
    ("O:BAD:(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)", "inherits permissions"),
    ("O:BAD:NO_ACCESS_CONTROL", "no permission list"),
    ("O:BAD:PNO_ACCESS_CONTROL", "no permission list"),
    ("O:BAD:P", "no permission list"),
    ("O:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;CO)", "can write"),
    ("O:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;WD;;;OW)", "can write"),
    ("O:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;ZZ;;;BU)", "rights can't be read"),
    ("O:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FRFX", "can't be read"),
    ("O:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(AU;OICI;FA;;;BU)", "type that can't be checked"),
    ("O:BAD:P(A;OICIIO;FA;;;SY)(A;OICI;FA;;;BA)(A;OICIIO;FA;;;BU)", "can write"),
    (None, "can't be read"),
])
def test_an_explicit_entry_that_lets_someone_write_is_refused(env, key, sddl, why):
    layout, svc, _ = env
    _release(layout, key)
    with pytest.raises(service_layout.ServiceError, match=why):
        _apply(layout, svc, sddl=lambda path: sddl)
    assert _app_text(layout) == "old"


def test_deny_entries_and_read_only_entries_do_not_count_as_write_access():
    from installer import service_lock
    sddl = ("O:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(D;OICI;FA;;;S-1-5-21-1-2-3-1001)"
            "(A;OICI;FRFX;;;BU)(A;OICI;RC;;;OW)")
    assert service_lock.write_access_problem(sddl, {"SY", "BA"}, protected=True) is None


def test_a_refusal_before_the_update_began_spends_the_request_and_leaves_a_result(env, key):
    layout, svc, _ = env
    _release(layout, key)
    su.record_refusal(layout, Log())
    assert sw.read_result(layout.root)["code"] == "not_started"
    assert not (layout.data / "library" / "updates" / su.REQUEST_NAME).exists()
    assert svc.stops == 0


def test_a_refusal_with_no_readable_request_writes_nothing(env):
    layout, _, _ = env
    su.record_refusal(layout, Log())
    assert sw.read_result(layout.root) is None


# --- install of a queued package batch, as LocalSystem --------------------------------

class FakeRun:
    """subprocess.run for the install step: records it and plays pending_install's result."""

    def __init__(self, result=None, code=0):
        self.calls, self.result, self.code = [], result, code

    def __call__(self, argv, **kw):
        self.calls.append((argv, kw))
        state = Path(kw["env"]["BAIHE_DATA_DIR"]) / "pending_install"
        assert (state / "pending.json").is_file()
        if self.result is not None:
            (state / "result.json").write_text(json.dumps(self.result))
        return types.SimpleNamespace(returncode=self.code, stdout="ok", stderr="")


def _queue_file(layout, keys=("budoux", "pypdf"), created=1000):
    folder = layout.data / "pending_install"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "pending.json").write_text(json.dumps({"payload": {"packages": list(keys), "created": created}}))
    (layout.root / "python/Lib/site-packages").mkdir(parents=True, exist_ok=True)


def _restart_request(layout, body="{}"):
    (layout.data / "library" / "updates" / su.RESTART_REQUEST_NAME).write_text(body)


def _restart_result(layout):
    return json.loads((sw.work_dir(layout.root) / su.RESTART_RESULT_NAME).read_text())


def _install(layout, svc, runner, **kw):
    return su.restart_for_packages(layout, Log(), 8600, health=svc.health, sleep=lambda s: None,
                                   owner=_admin_owner, hold=_Held(), sddl=_good_sddl, runner=runner, **kw)


OK_RESULT = {"status": "ok", "packages": ["a", "b"], "restored": [], "finished": 2**31}


def test_the_queued_install_runs_in_an_admin_only_copy_while_the_app_is_stopped(env):
    layout, svc, _ = env
    _queue_file(layout)
    run = FakeRun(OK_RESULT)
    assert "Installed 2" in _install(layout, svc, run)
    (argv, kw), = run.calls
    assert argv[1:] == ["-s", "-m", "pending_install"] and kw["cwd"] == str(layout.app)
    env_ = kw["env"]
    assert env_["PIP_ONLY_BINARY"] == ":all:" and env_["PIP_CONFIG_FILE"] == os.devnull
    assert "PYTHONPATH" not in env_ and not any(k.startswith("PIP_INDEX") for k in env_)
    state = Path(env_["BAIHE_DATA_DIR"])
    assert sw.work_dir(layout.root) in state.parents and layout.data not in state.parents
    assert env_["TEMP"] == env_["TMP"] == str(state / "tmp") and (state / "tmp").is_dir()
    assert svc.stops == 1 and svc.starts == 1 and svc.running
    result = _restart_result(layout)
    assert result["outcome"] == "ok" and result["packages"] == 2 and result["queued_created"] == 1000
    assert not (layout.data / "library" / "updates" / su.RESTART_RESULT_NAME).exists()


def test_the_data_folders_state_files_are_never_touched_by_the_install(env):
    layout, svc, _ = env
    _queue_file(layout)
    before = sorted(p.relative_to(layout.data).as_posix() for p in layout.data.rglob("*"))
    _install(layout, svc, FakeRun(OK_RESULT))
    assert sorted(p.relative_to(layout.data).as_posix() for p in layout.data.rglob("*")) == before


def test_the_request_body_is_never_run_and_the_request_file_is_left_for_the_app(env, monkeypatch):
    layout, svc, _ = env
    _queue_file(layout)
    _restart_request(layout, json.dumps({"command": "calc.exe", "version": "9.9.9"}))
    run = FakeRun(OK_RESULT)
    monkeypatch.setattr(su.subprocess, "run", run)
    su.apply_update(layout, Log(), 8600, health=svc.health, sleep=lambda s: None,
                    owner=_admin_owner, sddl=_good_sddl, hold=_Held())
    assert not any("calc" in " ".join(map(str, c[0])) for c in run.calls)
    assert len(run.calls) == 1
    assert (layout.data / "library" / "updates" / su.RESTART_REQUEST_NAME).exists()


def test_a_request_behind_a_linked_updates_folder_is_ignored_and_nothing_is_deleted(env, monkeypatch):
    layout, svc, _ = env
    _restart_request(layout)
    monkeypatch.setattr(su, "is_reparse_point", lambda p: p.name == "updates")
    assert su._restart_requested(layout) is False
    assert (layout.data / "library" / "updates" / su.RESTART_REQUEST_NAME).exists()


def test_the_helper_never_deletes_in_the_data_folder_and_skips_a_queue_it_already_ran(env):
    layout, svc, _ = env
    _queue_file(layout)
    _restart_request(layout)
    _install(layout, svc, FakeRun(OK_RESULT))
    assert (layout.data / "library" / "updates" / su.RESTART_REQUEST_NAME).exists()
    again = FakeRun(OK_RESULT)
    with pytest.raises(service_layout.ServiceError, match="already run"):
        _install(layout, svc, again)
    assert again.calls == []


@pytest.mark.parametrize("keys", [[], ["x" * 81], ["ok", "--index-url=http://evil"], ["a b"],
                                  [f"p{i}" for i in range(su.MAX_QUEUED_KEYS + 1)], [1]])
def test_a_queue_that_is_empty_oversized_or_not_package_keys_is_not_run(env, keys):
    layout, svc, _ = env
    _queue_file(layout, keys=keys)
    run = FakeRun()
    with pytest.raises(service_layout.ServiceError, match="No valid package install"):
        _install(layout, svc, run)
    assert run.calls == [] and svc.stops == 0
    assert not (sw.work_dir(layout.root) / su.RESTART_RESULT_NAME).exists()


def test_nothing_queued_leaves_the_app_alone(env):
    layout, svc, _ = env
    with pytest.raises(service_layout.ServiceError):
        _install(layout, svc, FakeRun())
    assert svc.stops == 0


@pytest.mark.parametrize("linked", ["pending_install", "library"])
def test_a_linked_data_folder_on_the_way_is_not_read(env, monkeypatch, linked):
    layout, svc, _ = env
    _queue_file(layout)
    monkeypatch.setattr(su, "is_reparse_point", lambda p: p.name == linked)
    with pytest.raises(service_layout.ServiceError):
        _install(layout, svc, FakeRun())
    assert svc.stops == 0


def test_an_install_folder_the_user_could_write_is_not_installed_into(env):
    layout, svc, _ = env
    _queue_file(layout)
    run = FakeRun()
    with pytest.raises(service_layout.ServiceError):
        su.restart_for_packages(layout, Log(), 8600, health=svc.health, sleep=lambda s: None,
                                owner=lambda p: "S-1-5-21-1-2-3-1001", hold=_Held(),
                                sddl=_good_sddl, runner=run)
    assert run.calls == [] and svc.stops == 0
    assert not (sw.work_dir(layout.root) / su.RESTART_RESULT_NAME).exists()


def test_a_write_right_for_the_app_service_on_site_packages_is_not_trusted(env, monkeypatch):
    layout, svc, _ = env
    _queue_file(layout)
    seen = []
    monkeypatch.setattr(su, "write_access_problem",
                        lambda sddl, trusted, protected=False: seen.append(trusted) or None)
    _install(layout, svc, FakeRun(OK_RESULT))
    assert seen and all(service_layout.APP_SERVICE not in str(t) and len(t) == 4 for t in seen)


def test_a_failed_install_is_reported_with_how_many_packages_were_put_back(env):
    layout, svc, _ = env
    _queue_file(layout)
    run = FakeRun({"status": "failed", "packages": ["a"], "restored": ["a"], "restore_failed": [],
                   "finished": 2**31})
    _install(layout, svc, run)
    assert _restart_result(layout)["outcome"] == "install_failed"
    assert _restart_result(layout)["restored"] == 1 and svc.running


def test_an_app_that_does_not_come_back_is_reported_not_hidden(env, monkeypatch):
    layout, svc, _ = env
    svc.healthy_after_start = False
    monkeypatch.setattr(su, "HEALTH_WAIT_SECONDS", 2)
    _queue_file(layout)
    with pytest.raises(service_layout.ServiceError, match="did not come back"):
        _install(layout, svc, FakeRun(OK_RESULT))
    assert _restart_result(layout)["outcome"] == "not_healthy"


def test_a_stale_request_without_a_valid_queue_does_not_block_an_app_update(env, key):
    layout, svc, _ = env
    _restart_request(layout)
    _release(layout, key)
    assert "0.1.0 to 0.2.0" in _apply(layout, svc)


def test_the_apps_queue_cap_is_the_helpers():
    from services import pending_install_service
    assert pending_install_service.MAX_QUEUED_KEYS == su.MAX_QUEUED_KEYS


def test_a_valid_queue_in_an_untrusted_folder_does_not_block_an_app_update(env, key):
    layout, svc, _ = env
    _queue_file(layout)
    _restart_request(layout)
    layout.lock_marker.unlink()          # Setup's lock marker gone: the package path would refuse
    _release(layout, key)
    with pytest.raises(service_layout.ServiceError, match="isn't locked"):
        _apply(layout, svc)              # refused by the app-update path's own lock check, not skipped
    assert svc.stops == 0


def test_a_result_that_cannot_be_recorded_is_an_error_not_silence(env, monkeypatch):
    layout, svc, _ = env
    _queue_file(layout)
    monkeypatch.setattr(su.os, "replace", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(service_layout.ServiceError, match="couldn't be recorded"):
        _install(layout, svc, FakeRun(OK_RESULT))


def _owned_by(sid, path_part=""):
    return lambda path: sid if path_part in str(path) else "S-1-5-32-544"


USER_SID = "S-1-5-21-1-2-3-1001"


def test_a_queue_written_by_an_ordinary_user_is_refused_and_named_for_removal(env, monkeypatch):
    layout, svc, _ = env
    _queue_file(layout)
    _restart_request(layout)
    run = FakeRun(OK_RESULT)
    monkeypatch.setattr(su.subprocess, "run", run)
    with pytest.raises(service_layout.ServiceError, match="wasn't written by Baihe"):
        su.apply_update(layout, Log(), 8600, health=svc.health, sleep=lambda s: None,
                        owner=_owned_by(USER_SID, "pending.json"), sddl=_good_sddl, hold=_Held())
    assert run.calls == [] and svc.stops == 0
    result = _restart_result(layout)
    assert result["outcome"] == "refused" and result["queued_created"] == 1000


@pytest.mark.parametrize("sid", ["S-1-5-32-544", "S-1-5-18", su.service_sid(su.APP_SERVICE)])
def test_a_queue_owned_by_an_administrator_system_or_the_service_is_trusted(env, sid):
    layout, svc, _ = env
    _queue_file(layout)
    assert su._queue_owner_trusted(layout, _owned_by(sid, "pending.json"))
    assert su._queued_install(layout, _owned_by(sid, "pending.json")) is not None
    assert su._queued_install(layout, _owned_by(USER_SID, "pending.json")) is None


def test_a_waiting_app_update_is_applied_before_a_requested_package_restart(env, key, monkeypatch):
    layout, svc, _ = env
    _queue_file(layout)
    _restart_request(layout)
    run = FakeRun(OK_RESULT)
    monkeypatch.setattr(su.subprocess, "run", run)
    _release(layout, key)
    assert "0.1.0 to 0.2.0" in _apply(layout, svc)
    assert run.calls == []
    assert (layout.data / "library" / "updates" / su.RESTART_REQUEST_NAME).exists()


def test_a_running_caddy_is_stopped_first_and_left_to_the_watchdog_after_the_install(env):
    layout, svc, _ = env
    svc.caddy = True
    svc.linked = True
    _queue_file(layout)
    _install(layout, svc, FakeRun(OK_RESULT))
    assert svc.order == [("stop", "BaiheStudio"), ("stop", "BaiheCaddy"), ("stop", "BaiheStudio"),
                         ("start", "BaiheStudio")]
    assert svc.caddy is False
    assert _restart_result(layout)["outcome"] == "ok"


def test_a_stopped_caddy_is_left_stopped(env):
    layout, svc, _ = env
    svc.caddy = False
    _queue_file(layout)
    _install(layout, svc, FakeRun(OK_RESULT))
    assert ("start", "BaiheCaddy") not in svc.order and svc.caddy is False


def test_a_failed_app_stop_leaves_caddy_to_the_watchdog(env, monkeypatch):
    layout, svc, _ = env
    svc.caddy = True
    svc.linked = True
    real_stop = svc.stop

    def stuck(name, run, sleep=None):
        if name == service_layout.APP_SERVICE and svc.caddy is False:
            raise service_layout.ServiceError("Stopping the BaiheStudio service failed (exit code 5).")
        real_stop(name, run, sleep)
    monkeypatch.setattr(su, "stop_service", stuck)
    _queue_file(layout)
    run = FakeRun(OK_RESULT)
    with pytest.raises(service_layout.ServiceError, match="nothing was installed"):
        _install(layout, svc, run)
    assert _restart_result(layout)["outcome"] == "stop_failed"
    assert ("stop", "BaiheCaddy") in svc.order and svc.caddy is False and run.calls == []
    assert ("start", "BaiheCaddy") not in svc.order


class _Boom(FakeRun):
    def __call__(self, *a, **kw):
        raise KeyboardInterrupt


def test_an_install_cut_short_still_starts_the_app_and_leaves_caddy_serving(env):
    layout, svc, _ = env
    svc.caddy = True
    _queue_file(layout)
    with pytest.raises(KeyboardInterrupt):
        _install(layout, svc, _Boom())
    assert svc.running and svc.caddy is True


def test_an_app_that_will_not_start_still_leaves_caddy_serving(env, monkeypatch):
    layout, svc, _ = env
    svc.caddy = True
    real_start = svc.start

    def refuse(name, run, sleep=None):
        if name == service_layout.APP_SERVICE:
            raise service_layout.ServiceError("Starting failed")
        real_start(name, run, sleep)
    monkeypatch.setattr(su, "start_service", refuse)
    _queue_file(layout)
    with pytest.raises(service_layout.ServiceError, match="didn't start"):
        _install(layout, svc, FakeRun(OK_RESULT))
    assert _restart_result(layout)["outcome"] == "start_failed" and svc.caddy is True


def test_an_app_update_on_an_old_install_stops_a_running_caddy_first_and_leaves_it_stopped(env, key):
    layout, svc, _ = env
    svc.caddy = True
    svc.linked = True
    _release(layout, key)
    assert "0.1.0 to 0.2.0" in _apply(layout, svc)
    assert svc.order[:3] == [("stop", "BaiheStudio"), ("stop", "BaiheCaddy"), ("stop", "BaiheStudio")]
    assert svc.running and svc.caddy is False and ("start", "BaiheCaddy") not in svc.order


def test_a_rolled_back_app_update_leaves_caddy_serving(env, key, monkeypatch):
    layout, svc, _ = env
    svc.caddy = True
    svc.healthy_after_start = False
    _release(layout, key)
    with pytest.raises(service_layout.ServiceError):
        _apply(layout, svc)
    assert svc.caddy is True and _app_text(layout) == "old"


def test_a_broken_app_update_does_not_start_the_app_through_caddy(env, key, monkeypatch):
    layout, svc, _ = env
    svc.caddy = True
    _release(layout, key)
    monkeypatch.setattr(su.app_swap, "apply", lambda root, launcher, *a, **k: (launcher.stop(), "broken")[1])
    with pytest.raises(service_layout.ServiceError):
        _apply(layout, svc)
    assert ("start", "BaiheCaddy") not in svc.order and svc.running is False


def test_an_app_update_leaves_caddy_serving_once_the_link_is_cleared(env, key):
    layout, svc, _ = env
    svc.caddy = True
    _release(layout, key)
    assert "0.1.0 to 0.2.0" in _apply(layout, svc)
    assert ("stop", "BaiheCaddy") not in svc.order and ("start", "BaiheCaddy") not in svc.order
    assert svc.running and svc.caddy is True


def test_a_package_install_leaves_caddy_serving_once_the_link_is_cleared(env):
    layout, svc, _ = env
    svc.caddy = True
    _queue_file(layout)
    _install(layout, svc, FakeRun(OK_RESULT))
    assert svc.order == [("stop", "BaiheStudio"), ("start", "BaiheStudio")]
    assert svc.caddy is True


def test_a_stop_that_fails_for_another_reason_does_not_touch_caddy(env, monkeypatch):
    layout, svc, _ = env
    svc.caddy = True

    def stuck(name, run, sleep=None):
        raise service_layout.ServiceError("Stopping the BaiheStudio service failed (exit code 5).")
    monkeypatch.setattr(su, "stop_service", stuck)
    with pytest.raises(service_layout.ServiceError):
        su._stop_app_with_caddy(FakeRun(OK_RESULT), lambda s: None)
    assert svc.caddy is True


@pytest.fixture
def flag_dirs(env, tmp_path, monkeypatch):
    layout, svc, _ = env
    layout.watchdog_dir.mkdir(parents=True)
    external = tmp_path / "external-watchdog"
    external.mkdir()
    layout.admin.mkdir(parents=True, exist_ok=True)
    (layout.admin / su.EXTERNAL_PAUSE_DIR_FILE).write_text(str(external) + "\n")
    return layout, svc, [layout.watchdog_dir / su.PAUSE_FLAG_NAME, external / su.PAUSE_FLAG_NAME]


def test_the_pause_flag_is_up_while_caddy_is_stopped_and_gone_after_with_caddy_left_down(flag_dirs, monkeypatch):
    layout, svc, flags = flag_dirs
    svc.caddy = True
    svc.linked = True
    seen = []
    real_stop = svc.stop

    def stop(name, run, sleep=None):
        seen.append((name, [f.exists() for f in flags]))
        return real_stop(name, run, sleep)
    monkeypatch.setattr(su, "stop_service", stop)
    _queue_file(layout)
    _install(layout, svc, FakeRun(OK_RESULT))
    assert ("BaiheCaddy", [True, True]) in seen
    assert not any(f.exists() for f in flags) and svc.caddy is False


def test_the_pause_flag_is_removed_when_the_app_will_not_stop_after_caddy_did(flag_dirs, monkeypatch):
    layout, svc, flags = flag_dirs
    svc.caddy = True
    svc.linked = True
    real_stop = svc.stop

    def stuck(name, run, sleep=None):
        if name == service_layout.APP_SERVICE and svc.caddy is False:
            raise service_layout.ServiceError("Stopping the BaiheStudio service failed (exit code 5).")
        real_stop(name, run, sleep)
    monkeypatch.setattr(su, "stop_service", stuck)
    _queue_file(layout)
    with pytest.raises(service_layout.ServiceError, match="nothing was installed"):
        _install(layout, svc, FakeRun(OK_RESULT))
    assert not any(f.exists() for f in flags) and svc.caddy is False


def test_the_pause_flag_comes_down_when_the_stop_is_interrupted(flag_dirs, monkeypatch):
    layout, svc, flags = flag_dirs
    svc.caddy = True
    svc.linked = True
    real_stop = svc.stop

    def stop(name, run, sleep=None):
        if name == service_layout.CADDY_SERVICE:
            raise KeyboardInterrupt
        real_stop(name, run, sleep)
    monkeypatch.setattr(su, "stop_service", stop)
    with pytest.raises(KeyboardInterrupt):
        su._stop_app_with_caddy(Log(), lambda s: None, layout)
    assert not any(f.exists() for f in flags)


def test_no_pause_flag_when_caddy_keeps_serving(flag_dirs):
    layout, svc, flags = flag_dirs
    svc.caddy = True
    _queue_file(layout)
    _install(layout, svc, FakeRun(OK_RESULT))
    assert not any(f.exists() for f in flags)


def test_the_pause_flag_is_removed_when_the_update_fails_and_caddy_stays_down(flag_dirs, key, monkeypatch):
    layout, svc, flags = flag_dirs
    svc.caddy = True
    svc.linked = True
    _release(layout, key)
    monkeypatch.setattr(su.app_swap, "apply", lambda root, launcher, *a, **k: (launcher.stop(), "broken")[1])
    with pytest.raises(service_layout.ServiceError):
        _apply(layout, svc)
    assert svc.caddy is False and not any(f.exists() for f in flags)


def test_a_missing_external_watchdog_folder_is_not_created(flag_dirs, monkeypatch, tmp_path):
    layout, svc, flags = flag_dirs
    missing = tmp_path / "no-such-watchdog"
    (layout.admin / su.EXTERNAL_PAUSE_DIR_FILE).write_text(str(missing))
    svc.caddy = True
    svc.linked = True
    _queue_file(layout)
    _install(layout, svc, FakeRun(OK_RESULT))
    assert not missing.exists()


def test_an_external_folder_gets_the_flag_whoever_owns_it(flag_dirs, monkeypatch):
    layout, svc, flags = flag_dirs
    monkeypatch.setattr(su, "owner_sid", lambda path: "S-1-5-21-1-2-3-1001")
    su._set_pause_flag(layout, FakeRun(OK_RESULT), True)
    assert all(f.read_text() == "" for f in flags)
    su._set_pause_flag(layout, FakeRun(OK_RESULT), False)
    assert not any(f.exists() for f in flags)


def test_removing_the_external_dir_file_disables_the_external_write(flag_dirs):
    layout, svc, flags = flag_dirs
    (layout.admin / su.EXTERNAL_PAUSE_DIR_FILE).unlink()
    su._set_pause_flag(layout, FakeRun(OK_RESULT), True)
    assert flags[0].exists() and not flags[1].exists()


def test_an_external_folder_behind_a_link_gets_no_flag(flag_dirs, monkeypatch):
    layout, svc, flags = flag_dirs
    monkeypatch.setattr(su, "_external_dir_problem", lambda folder: f"{folder} is a link")
    lines = []
    su._set_pause_flag(layout, type("Log", (), {"log": lambda self, text: lines.append(text)})(), True)
    assert flags[0].exists() and not flags[1].exists()
    assert any("is a link" in line for line in lines)


def test_a_link_planted_as_the_external_flag_is_replaced_not_followed(flag_dirs, tmp_path):
    layout, svc, flags = flag_dirs
    victim = tmp_path / "victim.txt"
    victim.write_text("keep")
    try:
        flags[1].symlink_to(victim)
    except OSError:
        return
    su._set_pause_flag(layout, FakeRun(OK_RESULT), True)
    assert victim.read_text() == "keep" and not flags[1].is_symlink() and flags[1].exists()


def test_a_linked_external_folder_is_refused(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError:
        return
    assert "is a link" in su._external_dir_problem(link)
