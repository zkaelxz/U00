"""
tests/test_settings_env_file.py -- the .env key loader and writer in
services/settings_service.py (resolve_key, set_engine_key).

Moved from tests/test_settings_tab.py (Streamlit retirement), where the same
cases ran against the Settings tab's _load_env_defaults/save_key_to_env and
asserted st.session_state. They now assert the service's return values.

Regression coverage for a real reported bug: adding a key to .env while the
app was already running never took effect until a full restart. The service
re-reads .env on every call.
"""
import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import env_reader
from lib import file_lock
from lib.errors import ConflictError
from services import settings_service


@pytest.fixture(autouse=True)
def _no_real_env_keys(monkeypatch):
    """resolve_key falls back to real environment variables after .env, so
    a key set on the machine running the tests must not leak in."""
    for names in settings_service.ENV_NAMES.values():
        for name in names:
            monkeypatch.delenv(name, raising=False)


def _write_env(path, content: str):
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    return str(path)


class TestLoadsFromEnvFile:
    def test_strips_quotes_and_whitespace(self, tmp_path):
        env_path = _write_env(tmp_path / ".env", '  BAIHE_HF_TOKEN = "hf_abc123"  \n')
        assert settings_service.resolve_key("hf_token", env_path) == "hf_abc123"

    def test_ignores_comments_and_blank_lines(self, tmp_path):
        env_path = _write_env(tmp_path / ".env",
                               "# a comment\n\nBAIHE_HF_TOKEN=hf_abc123\n# BAIHE_GROQ_KEY=unused\n")
        assert settings_service.resolve_key("hf_token", env_path) == "hf_abc123"
        assert not settings_service.resolve_key("groq", env_path)

    def test_malformed_file_does_not_crash(self, tmp_path):
        env_path = _write_env(tmp_path / ".env", "this is not a valid env line at all")
        assert not settings_service.resolve_key("hf_token", env_path)  # must not raise

    def test_bytes_that_are_not_utf8_do_not_hide_the_other_keys(self, tmp_path):
        env_path = tmp_path / ".env"
        env_path.write_bytes(b"# \xb1\xb2 GBK comment\nBAIHE_HF_TOKEN=hf_abc123\nBAIHE_GROQ_KEY=gsk_x\n")
        assert settings_service.resolve_key("hf_token", str(env_path)) == "hf_abc123"
        assert settings_service.resolve_key("groq", str(env_path)) == "gsk_x"

    @pytest.mark.parametrize("encoding", ["utf-16", "utf-16-be"])
    def test_a_utf16_file_is_read_and_a_save_keeps_its_keys(self, tmp_path, encoding):
        # Notepad's "Unicode" and PowerShell 5's `>` write UTF-16 with a BOM.
        env_path = tmp_path / ".env"
        bom = "\ufeff" if encoding == "utf-16-be" else ""
        env_path.write_bytes((bom + "BAIHE_HF_TOKEN=hf_abc123\r\n# note 注释\r\n").encode(encoding))
        assert settings_service.resolve_key("hf_token", str(env_path)) == "hf_abc123"
        settings_service.write_env_var("BAIHE_GROQ_KEY", "gsk_x", env_path=str(env_path))
        assert env_reader.read_env_file(str(env_path)) == {
            "BAIHE_HF_TOKEN": "hf_abc123", "BAIHE_GROQ_KEY": "gsk_x"}
        assert "# note 注释" in env_path.read_text(encoding="utf-8")

    def test_a_utf32_file_is_not_read_as_utf16_and_a_save_keeps_its_bytes(self, tmp_path):
        # FF FE 00 00 (PowerShell -Encoding UTF32) also starts like UTF-16-LE.
        env_path = tmp_path / ".env"
        original = "BAIHE_HF_TOKEN=hf_abc123\n".encode("utf-32")
        env_path.write_bytes(original)
        settings_service.write_env_var("BAIHE_GROQ_KEY", "gsk_x", env_path=str(env_path))
        saved = env_path.read_bytes()
        assert saved.startswith(original)
        assert saved.endswith(b"BAIHE_GROQ_KEY=gsk_x\n")

    def test_loads_gemini_key(self, tmp_path):
        env_path = _write_env(tmp_path / ".env", "GEMINI_API_KEY=g_abc123\n")
        assert settings_service.resolve_key("gemini", env_path) == "g_abc123"

    def test_gemini_does_not_fall_back_to_google_api_key(self, tmp_path):
        # A key under GOOGLE_API_KEY isn't guaranteed to also work as a
        # Gemini key, so gemini must not silently pick it up.
        env_path = _write_env(tmp_path / ".env", "GOOGLE_API_KEY=other_google_key\n")
        assert not settings_service.resolve_key("gemini", env_path)


class TestSaveKeyToEnv:
    """Step 16 item 6: saving a typed key writes/updates the matching
    BAIHE_<NAME>_KEY line in place, so it survives a restart without the
    user hand-editing .env."""

    def test_saving_a_key_keeps_bytes_that_are_not_utf8_untouched(self, tmp_path):
        env_path = tmp_path / ".env"
        env_path.write_bytes(b"# \xb1\xb2 GBK comment\nBAIHE_GROQ_KEY=gsk_x\n")
        settings_service.set_engine_key("hf_token", "hf_new_value", str(env_path))
        assert env_path.read_bytes() == (
            b"# \xb1\xb2 GBK comment\nBAIHE_GROQ_KEY=gsk_x\nBAIHE_HF_TOKEN=hf_new_value\n")

    def test_creates_the_file_when_it_does_not_exist_yet(self, tmp_path):
        env_path = str(tmp_path / ".env")
        result = settings_service.set_engine_key("hf_token", "hf_new_value", env_path)
        assert result == {"engine": "hf_token", "configured": True}
        with open(env_path, encoding="utf-8") as f:
            content = f.read()
        assert content == "BAIHE_HF_TOKEN=hf_new_value\n"

    def test_appends_a_new_line_when_the_file_exists_but_lacks_that_key(self, tmp_path):
        env_path = _write_env(tmp_path / ".env", "BAIHE_CLAUDE_KEY=sk-ant-x\n")
        settings_service.set_engine_key("hf_token", "hf_new_value", env_path)
        with open(env_path, encoding="utf-8") as f:
            lines = f.readlines()
        assert lines == ["BAIHE_CLAUDE_KEY=sk-ant-x\n", "BAIHE_HF_TOKEN=hf_new_value\n"]

    def test_updates_an_existing_line_in_place_rather_than_appending_a_duplicate(self, tmp_path):
        env_path = _write_env(
            tmp_path / ".env",
            "BAIHE_CLAUDE_KEY=sk-ant-old\nBAIHE_HF_TOKEN=hf_old\n")
        settings_service.set_engine_key("claude", "sk-ant-new", env_path)
        with open(env_path, encoding="utf-8") as f:
            lines = f.readlines()
        assert lines == ["BAIHE_CLAUDE_KEY=sk-ant-new\n", "BAIHE_HF_TOKEN=hf_old\n"]
        assert lines.count("BAIHE_CLAUDE_KEY=sk-ant-new\n") == 1

    def test_preserves_comments_and_other_lines(self, tmp_path):
        env_path = _write_env(
            tmp_path / ".env",
            "# a comment\nBAIHE_CLAUDE_KEY=sk-ant-old\n\nBAIHE_HF_TOKEN=hf_old\n")
        settings_service.set_engine_key("claude", "sk-ant-new", env_path)
        with open(env_path, encoding="utf-8") as f:
            lines = f.readlines()
        assert lines == [
            "# a comment\n", "BAIHE_CLAUDE_KEY=sk-ant-new\n", "\n", "BAIHE_HF_TOKEN=hf_old\n"]

    def test_round_trips_through_resolve_key(self, tmp_path):
        env_path = str(tmp_path / ".env")
        settings_service.set_engine_key("groq", "gq-abc123", env_path)
        assert settings_service.resolve_key("groq", env_path) == "gq-abc123"


class TestSavesThatMeetOrAreCutOff:
    def test_two_processes_saving_at_once_lose_nothing(self, tmp_path):
        env, go = tmp_path / ".env", tmp_path / "go"
        code = ("import os, sys, time\nfrom services import settings_service as s\n"
                "print('ready', flush=True)\n"
                "while not os.path.exists(sys.argv[3]): time.sleep(0.002)\n"
                "for i in range(25): s.write_env_var(f'NAME_{sys.argv[2]}_{i}', 'x', sys.argv[1])")
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        savers = [subprocess.Popen([sys.executable, "-c", code, str(env), who, str(go)], cwd=root,
                                   stdout=subprocess.PIPE, text=True) for who in ("A", "B")]
        try:
            assert [p.stdout.readline().strip() for p in savers] == ["ready", "ready"]
            go.touch()
            assert [p.wait(timeout=60) for p in savers] == [0, 0]
        finally:
            for p in savers:
                p.kill()
                p.stdout.close()
        assert len(set(env.read_text().splitlines())) == 50

    def test_a_save_that_cannot_get_its_turn_says_so_and_changes_nothing(self, tmp_path, monkeypatch):
        env = _write_env(tmp_path / ".env", "A=1\n")
        monkeypatch.setattr(env_reader, "SAVE_LOCK_SECONDS", 0.1)
        (tmp_path / "launcher").mkdir()
        with file_lock.hold(str(tmp_path / "launcher" / "env.lock")):
            with pytest.raises(ConflictError) as refused:
                settings_service.set_engine_key("groq", "gsk_not_in_the_message", env)
        assert "gsk_" not in refused.value.message
        assert (tmp_path / ".env").read_text() == "A=1\n"

    def test_a_folder_without_room_for_the_lock_still_saves(self, tmp_path):
        env = _write_env(tmp_path / ".env", "A=1\n")
        (tmp_path / "launcher").write_text("a file where the folder belongs")
        settings_service.write_env_var("B", "2", env)
        assert (tmp_path / ".env").read_text() == "A=1\nB=2\n"

    def test_a_data_folder_that_is_gone_is_not_made_again(self, tmp_path):
        with pytest.raises(OSError):
            settings_service.write_env_var("B", "2", str(tmp_path / "unplugged" / ".env"))
        assert list(tmp_path.iterdir()) == []

    def test_only_copies_left_by_a_save_that_was_cut_off_are_removed(self, tmp_path):
        env = _write_env(tmp_path / ".env", "A=1\n")
        left = tmp_path / ".env.ab12cd_9.tmp"
        left.write_text("BAIHE_CLAUDE_KEY=k\n")
        theirs = [tmp_path / name for name in (".env.backup.tmp", ".env.tmp", ".env.ab12cd_.tmp", "x.env.ab12cd_9.tmp")]
        for path in theirs:
            path.touch()
        env_reader.remove_cut_off_saves(env)
        assert not left.exists() and all(p.exists() for p in theirs)
        assert (tmp_path / ".env").read_text() == "A=1\n"


class TestRepeatedCallsPickUpLateEdits:
    """The actual bug fix: editing .env while the app is running (no
    restart) must take effect on the next call."""

    def test_a_key_added_to_env_after_the_first_call_is_picked_up_on_the_second(self, tmp_path):
        env_path = _write_env(tmp_path / ".env", "BAIHE_CLAUDE_KEY=sk-ant-x\n")
        assert not settings_service.resolve_key("hf_token", env_path)  # not in .env yet
        _write_env(tmp_path / ".env", "BAIHE_CLAUDE_KEY=sk-ant-x\nBAIHE_HF_TOKEN=hf_added_later\n")
        assert settings_service.resolve_key("hf_token", env_path) == "hf_added_later"


@pytest.mark.skipif(os.name == "nt", reason="Windows has no POSIX mode bits")
def test_saving_a_key_makes_a_world_readable_env_private(tmp_path):
    env = tmp_path / ".env"
    env.write_text("BAIHE_CLAUDE_KEY=old\n")
    env.chmod(0o644)
    settings_service._rewrite_env_locked(str(env), lambda lines: lines + ["BAIHE_OPENAI_KEY=new\n"])
    assert env.stat().st_mode & 0o777 == 0o600
